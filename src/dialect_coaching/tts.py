"""Speak IPA in a natural voice.

Backends, best first:
- kokoro: Kokoro-82M, a free open-weight neural TTS (Apache-2.0) that runs
  locally and takes phonemes directly. British (lang 'b') and American
  (lang 'a') voices. Weights download from Hugging Face on first use.
- azure:  Azure neural TTS via SSML <phoneme alphabet="ipa">. Used only when
  AZURE_SPEECH_KEY and AZURE_SPEECH_REGION are set (free tier 0.5M chars/month).
- espeak: espeak-ng, always available offline, robotic.

speak(ipa, accent="gb"|"us") returns (mp3 data URI, engine name, phonemes sent).
"""
from __future__ import annotations

import base64
import io
import os
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from dialect_coaching import phones as P

KOKORO_VOICES = {"gb": os.environ.get("KOKORO_VOICE_GB", "bf_emma"),
                 "us": os.environ.get("KOKORO_VOICE_US", "af_heart")}
AZURE_VOICES = {"gb": "en-GB-SoniaNeural", "us": "en-US-JennyNeural"}

# ---------------------------------------------------------------- IPA -> misaki (Kokoro's phoneme set)

_DIPH = {"eɪ": "A", "aɪ": "I", "aʊ": "W", "ɔɪ": "Y"}
_SIMPLE = {
    "i": "i", "u": "u", "ɑ": "ɑ", "ɔ": "ɔ", "ɛ": "ɛ", "ɜ": "ɜ", "ɪ": "ɪ", "ʊ": "ʊ", "ʌ": "ʌ", "ə": "ə",
    "e": "ɛ", "o": "ɔ", "ɐ": "ə", "ɵ": "ə", "ɘ": "ə", "ɞ": "ɜ", "ø": "ɜ", "œ": "ɛ", "y": "u", "ʉ": "u",
    "ɨ": "ɪ", "ɯ": "u", "ɤ": "ʌ",
    "b": "b", "d": "d", "f": "f", "h": "h", "j": "j", "k": "k", "l": "l", "ɫ": "l", "m": "m", "n": "n",
    "p": "p", "s": "s", "t": "t", "v": "v", "w": "w", "ʍ": "w", "z": "z", "ɡ": "ɡ", "g": "ɡ", "ŋ": "ŋ",
    "ɹ": "ɹ", "r": "ɹ", "ɻ": "ɹ", "ʃ": "ʃ", "ʒ": "ʒ", "ð": "ð", "θ": "θ", "x": "k", "ç": "h", "ʔ": "t",
    "tʃ": "ʧ", "dʒ": "ʤ",
}


def ipa_to_misaki(ipa: str, accent: str) -> str:
    if " " in ipa.strip():
        return " ".join(ipa_to_misaki(w, accent) for w in ipa.split())
    gb = accent == "gb"
    out: list[str] = []
    for unit, stress in P.tokenize(ipa):
        long = unit.endswith("ː")
        u = unit.rstrip("ːˑ̩̯̃ʰʲʷ̥̬̚")
        if u in _DIPH:
            m = _DIPH[u]
        elif u == "oʊ":
            m = "O"
        elif u == "əʊ":
            m = "Q" if gb else "O"
        elif u in ("æ", "a"):
            m = "a" if gb else "æ"
        elif u == "ɒ":
            m = "ɒ" if gb else "ɑ"
        elif u == "ɚ":
            m = "ə" if gb else "əɹ"
        elif u == "ɝ":
            m = "ɜ" if gb else "ɜɹ"
        elif u == "ᵻ":
            m = "ɪ" if gb else "ᵻ"
        elif u == "ɾ":
            m = "t" if gb else "ɾ"
        elif u in _SIMPLE:
            m = _SIMPLE[u]
        else:  # unknown diphthong (e.g. Philly ɛʊ, ɛɔ, eə): spell its parts
            m = "".join(_SIMPLE.get(c, "") for c in u)
        if not m:
            continue
        if long and gb and P.is_vowel(u) and len(m) == 1 and m.islower():
            m += "ː"
        mark = "ˈ" if stress == 1 else "ˌ" if stress == 2 else ""
        out.append(mark + m if P.is_vowel(u) else m)
    return "".join(out)


# ---------------------------------------------------------------- backends

def _mp3(wav_bytes: bytes) -> str:
    data = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", "-", "-ac", "1", "-ar", "24000",
                           "-codec:a", "libmp3lame", "-b:a", "48k", "-f", "mp3", "-"],
                          input=wav_bytes, capture_output=True, check=True).stdout
    return "data:audio/mpeg;base64," + base64.b64encode(data).decode()


@lru_cache(maxsize=2)
def _kokoro(lang: str):
    from kokoro import KPipeline  # pip install kokoro
    return KPipeline(lang_code=lang, repo_id="hexgrad/Kokoro-82M")


def _speak_kokoro(ipa: str, accent: str, speed: float) -> tuple[str, str]:
    import numpy as np
    import soundfile as sf
    ps = ipa_to_misaki(ipa, accent)
    pipe = _kokoro("b" if accent == "gb" else "a")
    chunks = [r.audio.numpy() if hasattr(r.audio, "numpy") else np.asarray(r.audio)
              for r in pipe.generate_from_tokens(tokens=ps, voice=KOKORO_VOICES[accent], speed=speed)]
    if not chunks:
        raise RuntimeError(f"kokoro produced no audio for {ps!r}")
    buf = io.BytesIO()
    sf.write(buf, np.concatenate(chunks), 24000, format="WAV")
    return _mp3(buf.getvalue()), ps


def _speak_azure(ipa: str, accent: str, speed: float) -> tuple[str, str]:
    import requests
    key, region = os.environ["AZURE_SPEECH_KEY"], os.environ["AZURE_SPEECH_REGION"]
    voice = AZURE_VOICES[accent]
    lang = "en-GB" if accent == "gb" else "en-US"
    ph = P.strip_marks(ipa).replace('"', "")
    ssml = (f'<speak version="1.0" xml:lang="{lang}"><voice name="{voice}"><prosody rate="{int((speed - 1) * 100)}%">'
            f'<phoneme alphabet="ipa" ph="{ph}">x</phoneme></prosody></voice></speak>')
    r = requests.post(f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1", data=ssml.encode(),
                      headers={"Ocp-Apim-Subscription-Key": key, "Content-Type": "application/ssml+xml",
                               "X-Microsoft-OutputFormat": "audio-24khz-48kbitrate-mono-mp3"}, timeout=30)
    r.raise_for_status()
    return "data:audio/mpeg;base64," + base64.b64encode(r.content).decode(), ph


def _speak_espeak(ipa: str, accent: str, speed: float) -> tuple[str, str]:
    # one [[...]] per word: a long run with no word breaks crashes espeak-ng
    mnem = " ".join(f"[[{P.ipa_to_espeak(w)}]]" for w in ipa.split())
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        wav = f.name
    try:
        subprocess.run(["espeak-ng", "-v", "en-gb-x-rp" if accent == "gb" else "en-us", "-s", str(int(150 * speed)),
                        "-w", wav, mnem], check=True, capture_output=True)
        return _mp3(Path(wav).read_bytes()), mnem
    finally:
        Path(wav).unlink(missing_ok=True)


def engines() -> list[str]:
    order = os.environ.get("DIALECT_TTS", "kokoro,azure,espeak").split(",")
    return [e.strip() for e in order if e.strip()]


_BACKENDS = {"kokoro": _speak_kokoro, "azure": _speak_azure, "espeak": _speak_espeak}
_failed: set[str] = set()


def speak(ipa: str, accent: str = "us", speed: float = 0.9) -> tuple[str, str, str]:
    """Speak IPA. Returns (mp3 data URI, engine, phonemes sent). Falls back down the engine list."""
    last = None
    for name in engines():
        if name in _failed or name not in _BACKENDS:
            continue
        if name == "azure" and not os.environ.get("AZURE_SPEECH_KEY"):
            continue
        try:
            uri, sent = _BACKENDS[name](ipa, accent, speed)
            return uri, name, sent
        except ImportError as e:
            _failed.add(name)
            last = e
        except Exception as e:
            last = e
    raise RuntimeError(f"No TTS engine could speak {ipa!r}: {last}")


def accent_of(label: str) -> str:
    """Guess which voice suits an accent label."""
    l = label.lower()
    return "gb" if any(k in l for k in ("rp", "british", "english", "london", "scot", "irish", "welsh", "uk",
                                         "cockney", "received", "estuary", "australia", "new zealand")) else "us"


CARRIER = {"gb": ("sˈeɪ", "əɡˈɛn"), "us": ("sˈeɪ", "əɡˈɛn")}


def in_phrase(word_ipa: str, accent: str) -> str:
    a, b = CARRIER[accent]
    return f"{a} {word_ipa} {b}"
