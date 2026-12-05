"""IPA helpers: tokenising espeak-style IPA, phonetic distance, lexical sets,
and IPA -> espeak-ng phoneme mnemonics for playback.

Everything here is pure Python and works offline.
"""
from __future__ import annotations

import re
import subprocess
from functools import lru_cache

# Multi-character units, longest first. Matches the units the
# wav2vec2-lv-60-espeak model emits and what espeak-ng --ipa prints.
MULTI_UNITS = sorted(
    [
        "aɪə", "aʊə",
        "aɪ", "aʊ", "ɔɪ", "eɪ", "oʊ", "əʊ", "ɛʊ", "eʊ", "ɪə", "iə", "uə", "eə", "ʊə", "ɛə", "ɔə", "æə",
        "iː", "uː", "ɑː", "ɔː", "ɜː", "oː", "ɛː", "ʊː", "aː", "eː", "ɒː", "əː",
        "tʃ", "dʒ", "ts", "dz",
    ],
    key=len,
    reverse=True,
)
STRESS = {"ˈ": 1, "ˌ": 2}
IGNORE = set(" .‿-'")

VOWEL_CHARS = set("aeiouæɑɒɔəɚɝɛɜɞɪʊʌɐᵻʉɨøœyɤɯɵ")


def is_vowel(unit: str) -> bool:
    return bool(unit) and unit[0] in VOWEL_CHARS


def tokenize(ipa: str, vocab: set[str] | None = None) -> list[tuple[str, int]]:
    """Split an IPA string into (unit, stress) tuples.

    stress is 1 (primary), 2 (secondary) or 0, attached to the first vowel
    that follows the stress mark (espeak puts the mark before the onset).
    """
    units = MULTI_UNITS if vocab is None else sorted(
        [v for v in vocab if len(v) > 1], key=len, reverse=True)
    out: list[tuple[str, int]] = []
    pending = 0
    i = 0
    while i < len(ipa):
        ch = ipa[i]
        if ch in STRESS:
            pending = STRESS[ch]
            i += 1
            continue
        if ch in IGNORE:
            i += 1
            continue
        for u in units:
            if ipa.startswith(u, i):
                tok = u
                break
        else:
            tok = ch
            # length / diacritic marks that are not part of a known unit attach to the previous unit
            if ch in "ːˑ̩̯̃ʰʲʷ̥̬̚" and out:
                prev, s = out[-1]
                out[-1] = (prev + ch, s)
                i += 1
                continue
        stress = 0
        if is_vowel(tok) and pending:
            stress, pending = pending, 0
        out.append((tok, stress))
        i += len(tok)
    return out


# ---------------------------------------------------------------- distance

_FRONT = set("iɪeɛæyøœ")
_CENTRAL = set("əɐɜɚɝᵻɨʉɵɞ")
_BACK = set("uʊoɔɑɒʌɤɯ")
_HIGH = set("iɪuʊyʉɨᵻɯ")
_LOW = set("aæɑɒɐ")


def _vowel_class(u: str) -> tuple[str, str]:
    c = u[0]
    row = "f" if c in _FRONT else "c" if c in _CENTRAL else "b"
    height = "h" if c in _HIGH else "l" if c in _LOW else "m"
    return row, height


_CONS_GROUPS = [
    set("pbm"), set("tdnɾʔ") | {"ts", "dz"}, set("kgɡŋx"), set("fv"), set("θð"),
    set("sz"), set("ʃʒ") | {"tʃ", "dʒ"}, set("lɫ"), set("ɹrɻ"), set("wʍ"), set("jç"), set("h"),
]


def phone_cost(a: str, b: str) -> float:
    """Substitution cost between two units (0 = identical, 1 = unrelated)."""
    if a == b:
        return 0.0
    va, vb = is_vowel(a), is_vowel(b)
    if va and vb:
        ra, ha = _vowel_class(a)
        rb, hb = _vowel_class(b)
        return 0.25 + 0.2 * (ra != rb) + 0.2 * (ha != hb)
    if va != vb:
        # r-coloured / vocalised consonants are close to vowels
        pair = {a, b}
        if pair & {"ɹ", "l", "w", "j", "ɚ"}:
            return 0.7
        return 1.0
    for g in _CONS_GROUPS:
        if a in g and b in g:
            return 0.3
    return 0.8


GAP = 0.6


def align(ref: list[str], act: list[str]) -> list[tuple[int | None, int | None]]:
    """Weighted Needleman-Wunsch. Returns index pairs (ref_i, act_j); None = gap."""
    m, n = len(ref), len(act)
    dp = [[0.0] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        dp[i][0] = i * GAP
    for j in range(1, n + 1):
        dp[0][j] = j * GAP
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            dp[i][j] = min(
                dp[i - 1][j - 1] + phone_cost(ref[i - 1], act[j - 1]),
                dp[i - 1][j] + GAP,
                dp[i][j - 1] + GAP,
            )
    pairs: list[tuple[int | None, int | None]] = []
    i, j = m, n
    while i > 0 or j > 0:
        if i > 0 and j > 0 and abs(dp[i][j] - (dp[i - 1][j - 1] + phone_cost(ref[i - 1], act[j - 1]))) < 1e-9:
            pairs.append((i - 1, j - 1)); i -= 1; j -= 1
        elif i > 0 and abs(dp[i][j] - (dp[i - 1][j] + GAP)) < 1e-9:
            pairs.append((i - 1, None)); i -= 1
        else:
            pairs.append((None, j - 1)); j -= 1
    pairs.reverse()
    return pairs


# ---------------------------------------------------------------- references

@lru_cache(maxsize=None)
def _espeak_ipa_batch(words: tuple[str, ...], voice: str) -> tuple[str, ...]:
    if not words:
        return ()
    text = "\n".join(words)
    res = subprocess.run(
        ["espeak-ng", "-v", voice, "-q", "--ipa"],
        input=text, capture_output=True, text=True, check=True,
    )
    lines = [ln.strip() for ln in res.stdout.splitlines()]
    lines = [ln for ln in lines if ln]
    if len(lines) != len(words):  # fall back to one call per word
        lines = [
            subprocess.run(["espeak-ng", "-v", voice, "-q", "--ipa", w],
                           capture_output=True, text=True).stdout.strip()
            for w in words
        ]
    return tuple(lines)


def reference_ipa(words: list[str], voice: str) -> dict[str, str]:
    uniq = tuple(sorted(set(words)))
    return dict(zip(uniq, _espeak_ipa_batch(uniq, voice)))


# ---------------------------------------------------------------- lexical sets

LEXICAL_SET_ORDER = [
    "FLEECE", "KIT", "FACE", "DRESS", "TRAP", "BATH", "LOT", "CLOTH", "PALM", "THOUGHT",
    "STRUT", "FOOT", "GOOSE", "GOAT", "PRICE", "CHOICE", "MOUTH", "NURSE",
    "START", "NORTH", "FORCE", "NEAR", "SQUARE", "CURE",
]

LEXICAL_SET_KEYWORDS = {
    "FLEECE": "fleece, see, me", "KIT": "kit, bit, sit", "FACE": "face, day, make",
    "DRESS": "dress, bed, said", "TRAP": "trap, cat, man", "BATH": "bath, ask, dance",
    "LOT": "lot, stop, job", "CLOTH": "cloth, off, cough", "PALM": "palm, father, calm",
    "THOUGHT": "thought, talk, water", "STRUT": "strut, cup, love", "FOOT": "foot, good, put",
    "GOOSE": "goose, too, school", "GOAT": "goat, go, home", "PRICE": "price, time, right",
    "CHOICE": "choice, boy, noise", "MOUTH": "mouth, now, down", "NURSE": "nurse, work, bird",
    "START": "start, car, heart", "NORTH": "north, for, war", "FORCE": "force, more, door",
    "NEAR": "near, here, year", "SQUARE": "square, there, care", "CURE": "cure, poor, tour",
}


def lexical_set(us_vowel: str, gb_vowel: str | None, us_next: str | None) -> str | None:
    """Classify a stressed vowel into a Wells lexical set from its en-us and
    en-gb-x-rp espeak realisations (us_next = the en-us unit after the vowel)."""
    r = us_next in ("ɹ", "ɚ")
    v, g = us_vowel, gb_vowel or ""
    if v == "iː":
        return "NEAR" if r else "FLEECE"
    if v == "ɪ":
        return "NEAR" if r else "KIT"
    if v == "eɪ":
        return "FACE"
    if v == "ɛ":
        return "SQUARE" if r else "DRESS"
    if v == "æ":
        return "BATH" if g.startswith("ɑ") else "TRAP"
    if v in ("ɑː", "ɑ"):
        if g.startswith("ɒ"):
            return "LOT"
        return "START" if r else "PALM"
    if v in ("ɔː", "ɔ"):
        if g.startswith("ɒ"):
            return "CLOTH"
        return "NORTH" if r else "THOUGHT"
    if v in ("oː", "oʊ"):
        return "FORCE" if r else "GOAT"
    if v == "ʊ":
        return "CURE" if r else "FOOT"
    if v == "uː":
        return "CURE" if r else "GOOSE"
    if v == "aɪ":
        return "PRICE"
    if v == "aʊ":
        return "MOUTH"
    if v == "ɔɪ":
        return "CHOICE"
    if v in ("ɜː", "ɝ"):
        return "NURSE"
    if v == "ʌ":
        return "STRUT"
    return None


# ---------------------------------------------------------------- playback

# IPA unit -> espeak-ng phoneme mnemonic (English phoneme table)
IPA_TO_ESPEAK = {
    # vowels
    "iː": "i:", "i": "i", "ɪ": "I", "eɪ": "eI", "e": "e", "ɛ": "E", "æ": "a", "a": "a",
    "ɑː": "A:", "ɑ": "A:", "ɒ": "0", "ɔː": "O:", "ɔ": "O", "oː": "o:", "oʊ": "oU", "o": "o",
    "əʊ": "@U", "ʊ": "U", "uː": "u:", "u": "u:", "ʌ": "V", "ə": "@", "ɐ": "a#", "ɚ": "3",
    "ɜː": "3:", "ɜ": "3:", "ɝ": "3", "aɪ": "aI", "aʊ": "aU", "ɔɪ": "OI", "ɪə": "i@", "eə": "e@",
    "ʊə": "U@", "ᵻ": "I2", "ɨ": "I2", "ʉ": "u:", "y": "y", "ø": "Y", "ɵ": "@",
    "ɛː": "E:", "aː": "a:", "eː": "e:", "ʊː": "U:", "əː": "3:", "ɒː": "0",
    # consonants
    "p": "p", "b": "b", "t": "t", "d": "d", "k": "k", "ɡ": "g", "g": "g", "f": "f", "v": "v",
    "θ": "T", "ð": "D", "s": "s", "z": "z", "ʃ": "S", "ʒ": "Z", "h": "h", "m": "m", "n": "n",
    "ŋ": "N", "l": "l", "ɫ": "l", "ɹ": "r", "r": "r", "w": "w", "j": "j", "tʃ": "tS", "dʒ": "dZ",
    "ɾ": "t#", "ʔ": "?", "x": "x", "ç": "C", "ʍ": "w",
}


def ipa_to_espeak(ipa: str) -> str:
    """Convert an IPA string to espeak-ng [[...]] phoneme input.

    Diphthongs espeak does not know (e.g. Philly GOAT [ɛʊ]) are spelled as
    their parts, which espeak glides between. Unknown symbols are dropped.
    """
    out = []
    stress_next = ""
    for unit, stress in tokenize(ipa):
        if stress == 1:
            stress_next = "'"
        elif stress == 2:
            stress_next = ","
        base = unit.rstrip("ˑ̩̯̃ʰʲʷ̥̬̚")
        m = IPA_TO_ESPEAK.get(base)
        if m is None and len(base) > 1:
            parts = [IPA_TO_ESPEAK.get(c) for c in base if c != "ː"]
            m = "".join(p for p in parts if p) or None
            if m and base.endswith("ː"):
                m += ":"
        if m is None:
            continue
        if is_vowel(base) and stress_next:
            out.append(stress_next)
            stress_next = ""
        out.append(m)
    return "".join(out)


def strip_marks(ipa: str) -> str:
    return re.sub(r"[ˈˌ]", "", ipa)
