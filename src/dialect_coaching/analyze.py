"""Clip analysis: audio -> words with timings, reference IPA and heard IPA.

Whisper gives the words and their timings. wav2vec2 (espeak phoneme model)
gives the phones actually heard, with frame timings, which are assigned to
words by time. Each word is then aligned to its espeak reference so every
stressed vowel can be filed under a Wells lexical set, and a few consonant
features (R after a vowel, T between vowels, -ING, dark L, TH) are recorded.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from dialect_coaching import phones as P

os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

PHONE_MODEL = "facebook/wav2vec2-lv-60-espeak-cv-ft"
SR = 16000
FRAME = 0.02  # wav2vec2 frame stride in seconds


@dataclass
class Slot:
    kind: str          # "vowel" or "feature"
    key: str           # lexical set (e.g. GOAT) or feature name (e.g. RHOTIC)
    ref: str           # reference unit (en-us espeak)
    actual: str        # what the model heard ("∅" = dropped)


@dataclass
class Word:
    word: str
    start: float
    end: float
    prob: float
    ref_us: str
    ref_gb: str
    actual: str
    slots: list[Slot] = field(default_factory=list)
    speaker: str | None = None   # "S1", "S2", ... once speakers.label_speakers has run
    display: str | None = None   # the word as Whisper wrote it, with casing and punctuation ("Well,")
    sentence: int | None = None  # sentence number within the clip (0, 1, ...), from punctuation
    # sub-word timing (forced alignment): one [start, end] per letter of `word`,
    # and the phones heard as [ipa, start, end]
    letters: list | None = None
    phones: list | None = None


@dataclass
class ClipAnalysis:
    clip_id: str
    audio_path: str
    label: str
    duration: float
    text: str
    words: list[Word] = field(default_factory=list)
    source: dict = field(default_factory=dict)
    speakers: list[dict] = field(default_factory=list)  # see speakers.label_speakers
    speaker_turns: list[list] = field(default_factory=list)  # [[start, end, "S1"], ...] at word precision
    diarizer: str | None = None  # "pyannote" or "ecapa"
    searched_as: str | None = None  # the accent the sample was searched for; speakers carry their own accent
    language: str | None = None     # spoken language Whisper detected for the clip ("en", "es", ...)
    language_prob: float | None = None
    timing: str | None = None       # "ctc" once word times come from forced alignment

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=1)

    @classmethod
    def load(cls, path: str | Path) -> "ClipAnalysis":
        d = json.loads(Path(path).read_text())
        words = [Word(**{**w, "slots": [Slot(**s) for s in w["slots"]]}) for w in d.pop("words")]
        return cls(**d, words=words)


# ---------------------------------------------------------------- audio

def load_audio(path: str | Path, start: float | None = None, end: float | None = None) -> np.ndarray:
    cmd = ["ffmpeg", "-nostdin", "-v", "error"]
    if start is not None:
        cmd += ["-ss", f"{start:.3f}"]
    if end is not None:
        cmd += ["-to", f"{end:.3f}"]
    cmd += ["-i", str(path), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()


# ---------------------------------------------------------------- models

_whisper = None
_w2v = None


def _get_whisper(size: str):
    global _whisper
    if _whisper is None or _whisper[0] != size:
        from faster_whisper import WhisperModel
        _whisper = (size, WhisperModel(size, compute_type="int8"))
    return _whisper[1]


def _get_w2v():
    global _w2v
    if _w2v is None:
        import torch
        # faster-whisper (ctranslate2) and torch each bundle their own Intel OpenMP
        # runtime on x86 Macs; with both multi-threaded in one process, torch's
        # conv kernels deadlock in a kmp barrier. One torch thread avoids that.
        torch.set_num_threads(1)
        from transformers import Wav2Vec2ForCTC, Wav2Vec2Processor
        proc = Wav2Vec2Processor.from_pretrained(PHONE_MODEL)
        # main has only pytorch_model.bin, which transformers will not torch.load with
        # torch < 2.6 (the newest for Intel Macs is 2.2). refs/pr/4 is the hub's
        # safetensors conversion; naming it avoids a background conversion lookup
        # that can hang.
        model = Wav2Vec2ForCTC.from_pretrained(PHONE_MODEL, revision="refs/pr/4", use_safetensors=True)
        model.eval()
        _w2v = (proc, model)
    return _w2v


def detect_language(audio: np.ndarray, whisper_size: str = "small", windows: int = 3) -> tuple[str, float]:
    """Whisper's language ID, averaged over up to `windows` 30 s windows spread
    across the clip. One window is not enough: on British speech Whisper small
    often says Welsh (Hut 33's first 30 s: cy 0.78, en 0.14; its last: en 0.98)."""
    from collections import defaultdict
    model = _get_whisper(whisper_size)
    win = 30 * SR
    n = max(1, min(windows, int(np.ceil(len(audio) / win))))
    starts = [0] if n == 1 else [int(i * (len(audio) - win) / (n - 1)) for i in range(n)]
    probs: dict[str, float] = defaultdict(float)
    used = 0
    for a in starts:
        seg = audio[max(0, a):max(0, a) + win]
        if len(seg) < SR:
            continue
        _, info = model.transcribe(seg, language=None, vad_filter=True)  # lazy: no decoding happens
        for lang, p in (info.all_language_probs or [(info.language, info.language_probability)]):
            probs[lang] += p
        used += 1
    if not used:
        return "en", 0.0
    probs = {k: v / used for k, v in probs.items()}
    lang = max(probs, key=probs.get)
    # Welsh vs English is Whisper's best-known confusion on British voices: with
    # real English evidence in the mix, call it English
    if lang == "cy" and probs.get("en", 0) >= 0.2:
        lang = "en"
    return lang, float(probs[lang])


def transcribe_words(path: Path, whisper_size: str = "small", language: str | None = None) -> tuple[list[dict], float]:
    """language None = detect it. Never force English onto other languages:
    Whisper then produces an English-looking pseudo-translation."""
    model = _get_whisper(whisper_size)
    segs, info = model.transcribe(str(path), word_timestamps=True, language=language, vad_filter=True)
    transcribe_words.last_language = (info.language, float(info.language_probability))
    words = []
    for s in segs:
        for w in s.words or []:
            words.append({"word": w.word.strip(), "start": float(w.start), "end": float(w.end),
                          "prob": float(w.probability), "seg_start": float(s.start), "seg_end": float(s.end)})
    return words, float(info.duration)


def phone_frames(audio: np.ndarray, offset: float = 0.0, chunk_s: float = 20.0) -> list[tuple[float, str]]:
    """CTC greedy decode with timestamps: [(time, unit), ...]."""
    import torch
    proc, model = _get_w2v()
    out: list[tuple[float, str]] = []
    step = int(chunk_s * SR)
    for c0 in range(0, len(audio), step):
        chunk = audio[c0:c0 + step]
        if len(chunk) < 800:
            continue
        inputs = proc(chunk, sampling_rate=SR, return_tensors="pt")
        with torch.no_grad():
            logits = model(inputs.input_values).logits[0]
        ids = torch.argmax(logits, dim=-1).tolist()
        prev = -1
        for fi, pid in enumerate(ids):
            if pid != prev and pid != proc.tokenizer.pad_token_id:
                tok = proc.tokenizer.convert_ids_to_tokens(pid)
                if tok and tok not in ("|", "<s>", "</s>", "<unk>", "<pad>"):
                    out.append((offset + c0 / SR + fi * FRAME, tok))
            prev = pid
    return out


# ---------------------------------------------------------------- per-word slots

def _clean(w: str, lang: str = "en") -> str:
    if lang != "en":  # keep accented letters (á, ñ, ç) in other languages
        return re.sub(r"[^\w']", "", w.lower()).strip("'_")
    return re.sub(r"[^a-z']", "", w.lower()).strip("'")


def word_slots(ref_us: str, ref_gb: str, actual_units: list[str], word: str) -> list[Slot]:
    us = P.tokenize(ref_us)
    gb = P.tokenize(ref_gb)
    us_u = [u for u, _ in us]
    gb_u = [u for u, _ in gb]
    act = actual_units
    slots: list[Slot] = []
    if not us_u or not act:
        return slots

    us_gb = dict((i, j) for i, j in P.align(us_u, gb_u) if i is not None)
    pairs = P.align(us_u, act)
    ref_to_act: dict[int, str] = {}
    for k, (i, j) in enumerate(pairs):
        if i is None:
            continue
        if j is None:
            ref_to_act[i] = "∅"
            continue
        s = act[j]
        if P.is_vowel(s) and P.is_vowel(us_u[i]):
            # glue inserted vowels on either side (a diphthong heard as two units, e.g. ɛ + ɔ)
            b = k - 1
            while b >= 0 and pairs[b][0] is None and pairs[b][1] is not None and P.is_vowel(act[pairs[b][1]]):
                s = act[pairs[b][1]] + s
                b -= 1
            f = k + 1
            while f < len(pairs) and pairs[f][0] is None and pairs[f][1] is not None and P.is_vowel(act[pairs[f][1]]):
                s += act[pairs[f][1]]
                f += 1
        ref_to_act[i] = s

    for i, (u, stress) in enumerate(us):
        nxt = us_u[i + 1] if i + 1 < len(us_u) else None
        if P.is_vowel(u) and stress:
            gj = us_gb.get(i)
            ls = P.lexical_set(u, gb_u[gj] if gj is not None else None, nxt)
            if ls:
                slots.append(Slot("vowel", ls, u, ref_to_act.get(i, "∅")))
        # consonant features
        coda = nxt is None or not P.is_vowel(nxt)
        if u == "ɹ" and coda and i > 0 and P.is_vowel(us_u[i - 1]):
            a = ref_to_act.get(i, "∅")
            prev_a = ref_to_act.get(i - 1, "")
            heard = "ɹ" if (a in ("ɹ", "ɚ", "ɝ", "r") or "ɚ" in prev_a or "ɹ" in prev_a) else "∅"
            slots.append(Slot("feature", "R_AFTER_VOWEL", "ɹ", heard))
        if u == "ɚ":
            a = ref_to_act.get(i, "∅")
            slots.append(Slot("feature", "R_AFTER_VOWEL", "ɚ", "ɹ" if ("ɚ" in a or "ɹ" in a or "ɝ" in a) else "∅"))
        if u == "ɾ":
            slots.append(Slot("feature", "T_BETWEEN_VOWELS", "ɾ", ref_to_act.get(i, "∅")))
        if u == "ŋ" and i == len(us_u) - 1 and word.endswith("ing"):
            slots.append(Slot("feature", "ING", "ŋ", ref_to_act.get(i, "∅")))
        if u == "l" and coda and i > 0:
            slots.append(Slot("feature", "L_AFTER_VOWEL", "l", ref_to_act.get(i, "∅")))
        if u in ("θ", "ð"):
            slots.append(Slot("feature", "TH", u, ref_to_act.get(i, "∅")))
        if u == "t" and i == len(us_u) - 1 and i > 0 and P.is_vowel(us_u[i - 1]):
            slots.append(Slot("feature", "FINAL_T", "t", ref_to_act.get(i, "∅")))
    return slots


def analyze_clip(path: str | Path, clip_id: str, label: str, whisper_size: str = "small",
                 source: dict | None = None, min_prob: float = 0.5) -> ClipAnalysis:
    path = Path(path)
    audio = load_audio(path)
    lang, lang_p = detect_language(audio, whisper_size)
    english = lang == "en" or lang_p < 0.5
    words, duration = transcribe_words(path, whisper_size, "en" if english else lang)
    if not english:
        # transcribe in its own language, but no accent analysis: our references are English
        out = [Word(word=_clean(w["word"], lang), start=round(w["start"], 3), end=round(w["end"], 3),
                    prob=round(w["prob"], 3), ref_us="", ref_gb="", actual="", slots=[])
               for w in words if _clean(w["word"], lang)]
        return punctuate(ClipAnalysis(clip_id=clip_id, audio_path=str(path), label=label, duration=duration,
                                      text=" ".join(w["word"] for w in words), words=out, source=source or {},
                                      language=lang, language_prob=round(lang_p, 3)))

    # exact word boundaries: force-align Whisper's words to the audio
    timing = None
    if os.environ.get("DIALECT_ALIGN", "1") != "0":
        try:
            from dialect_coaching.align import align_words
            new = align_words(audio, [_clean(w["word"]) for w in words], [(w["start"], w["end"]) for w in words])
            for w, t in zip(words, new):
                if t:
                    w["start"], w["end"], w["letters"] = t["start"], t["end"], t["letters"]
            timing = "ctc"
        except Exception as e:  # noqa: BLE001
            print(f"[align] forced alignment unavailable ({e}); using Whisper timings")

    # phone frames per whisper segment (keeps chunks aligned to speech)
    frames: list[tuple[float, str]] = []
    seen = set()
    for w in words:
        key = (w["seg_start"], w["seg_end"])
        if key in seen:
            continue
        seen.add(key)
        a, b = int(key[0] * SR), int(key[1] * SR)
        frames += phone_frames(audio[a:b], offset=key[0])
    frames.sort()

    clean = [_clean(w["word"]) for w in words]
    ref_us = P.reference_ipa([c for c in clean if c], "en-us")
    ref_gb = P.reference_ipa([c for c in clean if c], "en-gb-x-rp")

    out: list[Word] = []
    for w, c in zip(words, clean):
        if not c:
            continue
        units = [u for t, u in frames if w["start"] - 0.02 <= t < w["end"] + 0.02]
        rus, rgb = ref_us.get(c, ""), ref_gb.get(c, "")
        slots = word_slots(rus, rgb, units, c) if w["prob"] >= min_prob else []
        out.append(Word(word=c, start=round(w["start"], 3), end=round(w["end"], 3), prob=round(w["prob"], 3),
                        ref_us=rus, ref_gb=rgb, actual="".join(units), slots=slots,
                        letters=w.get("letters"), phones=word_phones(frames, w["start"], w["end"])))

    clip = punctuate(ClipAnalysis(clip_id=clip_id, audio_path=str(path), label=label, duration=duration,
                                  text=" ".join(w["word"] for w in words), words=out, source=source or {},
                                  language="en", language_prob=round(lang_p, 3), timing=timing))
    return snap_letters(clip) if timing else clip


def word_phones(frames: list[tuple[float, str]], start: float, end: float) -> list:
    """Phones heard inside a word as [ipa, start, end]: each phone runs from
    its CTC spike to the next one (the first from the word start, the last to
    the word end)."""
    inside = [(t, u) for t, u in frames if start - 0.02 <= t < end + 0.02]
    out = []
    for i, (t, u) in enumerate(inside):
        a = start if i == 0 else max(start, t)
        b = inside[i + 1][0] if i + 1 < len(inside) else end
        out.append([u, round(a, 3), round(max(b, a + 0.02), 3)])
    return out


def snap_letters(clip: ClipAnalysis, tol: float = 0.08) -> ClipAnalysis:
    """Line letter boundaries up with phone boundaries. The letter aligner
    marks each letter by a short spike, so a letter's start can trail its
    sound (the "o" of "going" began 70 ms into the vowel); the phone model's
    boundaries are closer to where sounds change. Each inner letter boundary
    moves to the nearest phone boundary within `tol` seconds."""
    for w in clip.words:
        if not w.letters or not w.phones or len(w.letters) < 2:
            continue
        bounds = sorted({round(p[1], 3) for p in w.phones[1:]})
        if not bounds:
            continue
        for j in range(1, len(w.letters)):
            t = w.letters[j][0]
            near = min(bounds, key=lambda b: abs(b - t))
            if abs(near - t) <= tol and w.letters[j - 1][0] < near < w.letters[j][1]:
                w.letters[j][0] = near
                w.letters[j - 1][1] = near
    clip.timing = "ctc+snap"
    return clip


def realign(clip: ClipAnalysis, min_prob: float = 0.5, log=print) -> ClipAnalysis:
    """Re-time an existing analysis with forced alignment and re-read each
    word's sounds inside its new boundaries. Speaker labels per word stay;
    speaker durations are updated."""
    from dialect_coaching.align import align_words
    audio = load_audio(clip.audio_path)
    lang = clip.language or "en"
    if lang != "en" or not clip.words:
        return clip
    new = align_words(audio, [w.word for w in clip.words], [(w.start, w.end) for w in clip.words], log=log)
    moved = 0
    for w, t in zip(clip.words, new):
        if t:
            moved += abs(w.start - t["start"]) > 0.05 or abs(w.end - t["end"]) > 0.05
            w.start, w.end, w.letters = t["start"], t["end"], t["letters"]
    frames: list[tuple[float, str]] = []
    a = None
    for i, w in enumerate(clip.words):  # phone frames over stretches of speech
        if a is None:
            a = w.start
        nxt = clip.words[i + 1].start if i + 1 < len(clip.words) else None
        if nxt is None or nxt - w.end > 1.0 or w.end - a > 20:
            s0, s1 = max(0.0, a - 0.1), w.end + 0.1
            frames += phone_frames(audio[int(s0 * SR):int(s1 * SR)], offset=s0)
            a = None
    frames.sort()
    for w in clip.words:
        units = [u for t, u in frames if w.start - 0.02 <= t < w.end + 0.02]
        w.actual = "".join(units)
        w.phones = word_phones(frames, w.start, w.end)
        w.slots = word_slots(w.ref_us, w.ref_gb, units, w.word) if w.prob >= min_prob and w.ref_us else []
    for sp in clip.speakers or []:
        idx = [w for w in clip.words if w.speaker == sp["id"]]
        if idx:
            sp.update(seconds=round(sum(w.end - w.start for w in idx), 1), start=idx[0].start, end=idx[-1].end)
    snap_letters(clip)
    log(f"[align] {clip.clip_id}: {moved} of {len(clip.words)} words re-timed by more than 0.05 s")
    return clip


def punctuate(clip: ClipAnalysis) -> ClipAnalysis:
    """Give each word its punctuated form and a sentence number.

    Whisper's own text (clip.text) keeps casing and punctuation; the words we
    analyse were stripped of both. Walk the two together, so cached analyses
    can be backfilled too. A sentence ends at . ? ! (or … ), and also at a
    change of speaker or a pause over 1.5 s."""
    lang = clip.language or "en"
    toks = [t for t in clip.text.split() if _clean(t, lang)]
    ti = 0
    for w in clip.words:
        while ti < len(toks) and _clean(toks[ti], lang) != w.word:
            ti += 1
        if ti < len(toks):
            w.display = toks[ti]
            ti += 1
        else:
            w.display = w.word
            ti = len(toks)
    sent, prev = 0, None
    for w in clip.words:
        if prev is not None:
            ended = prev.display and prev.display.rstrip('"\'”’)').endswith((".", "?", "!", "…"))
            if ended or (w.speaker and prev.speaker and w.speaker != prev.speaker) or w.start - prev.end > 1.5:
                sent += 1
        w.sentence = sent
        prev = w
    return clip
