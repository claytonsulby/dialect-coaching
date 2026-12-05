"""Audio snippets and IPA playback, both returned as data: URIs so a report
is one self-contained HTML file."""
from __future__ import annotations

import base64
import subprocess
import tempfile
from pathlib import Path

from dialect_coaching import phones as P


def _mp3_data_uri(cmd_input: list[str]) -> str:
    cmd = ["ffmpeg", "-nostdin", "-v", "error", *cmd_input,
           "-ac", "1", "-ar", "22050", "-codec:a", "libmp3lame", "-b:a", "48k", "-f", "mp3", "-"]
    data = subprocess.run(cmd, capture_output=True, check=True).stdout
    return "data:audio/mpeg;base64," + base64.b64encode(data).decode()


def snippet(path: str | Path, start: float, end: float, pad: float = 0.12) -> str:
    """Cut [start-pad, end+pad] from a clip and return an mp3 data URI."""
    s = max(0.0, start - pad)
    return _mp3_data_uri(["-ss", f"{s:.3f}", "-to", f"{end + pad:.3f}", "-i", str(path),
                          "-af", "afade=t=in:d=0.03,areverse,afade=t=in:d=0.03,areverse"])


def speak_ipa(ipa: str, voice: str = "en-us", speed: int = 120) -> tuple[str, str]:
    """Synthesise IPA with espeak-ng. Returns (data URI, espeak mnemonics used)."""
    mnem = P.ipa_to_espeak(ipa)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        wav = f.name
    subprocess.run(["espeak-ng", "-v", voice, "-s", str(speed), "-w", wav, f"[[{mnem}]]"],
                   check=True, capture_output=True)
    try:
        return _mp3_data_uri(["-i", wav]), mnem
    finally:
        Path(wav).unlink(missing_ok=True)


def substitute(ref_ipa: str, target: str, replacement: str) -> str:
    """Swap the (stressed, if any) `target` unit in ref_ipa for `replacement`.
    '∅' deletes it. Stress marks are kept so playback stays natural."""
    toks = P.tokenize(ref_ipa)
    idx = [i for i, (u, s) in enumerate(toks) if u == target]
    if not idx:
        return ref_ipa
    stressed = [i for i in idx if toks[i][1]]
    k = (stressed or idx)[0]
    out = []
    for i, (u, s) in enumerate(toks):
        mark = "ˈ" if s == 1 else "ˌ" if s == 2 else ""
        if i == k:
            if replacement in ("∅", ""):
                nxt = toks[i + 1][0] if i + 1 < len(toks) else None
                if P.is_vowel(u) or (nxt and P.is_vowel(nxt)):
                    out.append(mark + u)
                continue
            rep = replacement
            if rep.endswith("ɹ") and i + 1 < len(toks) and toks[i + 1][0] == "ɹ":
                rep = rep[:-1]  # the reference already has the r: don't double it (kjˈɔːɹɹ)
            out.append(mark + rep)
        else:
            out.append(mark + u)
    return "".join(out)


def accent_word(word: str, target: str, replacement: str, accent: str) -> str:
    """The whole dictionary word in the given accent ('gb' = RP, 'us' = General
    American), with only the sound under study swapped for `replacement`.

    This is what the computer voice should say: the full word, spoken through,
    with the one changed sound, not the raw phones the model heard (which are
    often a fragment of the word)."""
    us = P.reference_ipa([word], "en-us").get(word, "")
    if accent != "gb":
        return substitute(us, target, replacement)
    gb = P.reference_ipa([word], "en-gb-x-rp").get(word, "")
    ut, gt = P.tokenize(us), P.tokenize(gb)
    idx = [i for i, (u, _) in enumerate(ut) if u == target]
    if not idx or not gt:
        return gb or substitute(us, target, replacement)
    k = ([i for i in idx if ut[i][1]] or idx)[0]
    pair = dict((i, j) for i, j in P.align([u for u, _ in ut], [u for u, _ in gt]) if i is not None)
    j = pair.get(k)
    if j is None:  # the sound does not exist in RP (e.g. the R in "car"): RP word as is
        return gb
    out = []
    for i, (u, st) in enumerate(gt):
        mark = "ˈ" if st == 1 else "ˌ" if st == 2 else ""
        if i == j:
            if replacement in ("∅", ""):
                # Never drop a vowel (a missed recognition, not a real deletion), and
                # keep an R before a vowel: RP drops only the R after a vowel.
                nxt = gt[i + 1][0] if i + 1 < len(gt) else None
                if P.is_vowel(u) or (nxt and P.is_vowel(nxt)):
                    out.append(mark + u)
                continue
            rep = replacement
            if rep.endswith("ɹ") and i + 1 < len(gt) and gt[i + 1][0] == "ɹ":
                rep = rep[:-1]
            out.append(mark + rep)
        else:
            out.append(mark + u)
    return "".join(out)
