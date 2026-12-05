"""Synthetic "how it would sound" audio for the library's Compare page.

For every compared accent, each word (and optionally each sentence) is said
with the natural computer voice (Kokoro, see tts.py) in that accent:

* British-type accents (tts.accent_of == "gb") are voiced from the RP
  dictionary pronunciation with the British voice.
* Other accents start from the General American dictionary pronunciation
  and take on the sound changes measured from the real speakers classified
  as that accent (stressed vowels by lexical set, R after a vowel, T between
  vowels), when the change is clear (enough examples, a clear majority).

Input WORK/synth_requests.json (from the library build):
  [{key, accent, text, kind: "word"|"sentence"}], key = sha1(accent|text.lower().strip())[:12]
Output, in WORK/synth/:
  <key>.mp3   one file per request; existing keys are skipped
  index.json  {key: {accent, text, kind, ipa, engine},
               "_accents": {label: {voice, method, changes}}}
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from dialect_coaching import phones as P
from dialect_coaching import tts
from dialect_coaching.analyze import ClipAnalysis

MIN_N, MIN_SHARE = 4, 0.5
FEATURES = ("R_AFTER_VOWEL", "T_BETWEEN_VOWELS")


def _norm(h: str) -> str:
    return h.replace("ː", "")


def speakers_of(samples: list[ClipAnalysis], accent: str):
    """(clip, speaker id) for every speaker classified as `accent`; when none
    are classified yet, whole samples searched as that accent."""
    out = []
    for c in samples:
        for sp in c.speakers or []:
            a = sp.get("accent") or {}
            if a.get("label") == accent:
                out.append((c, sp["id"]))
    if not out:
        out = [(c, None) for c in samples if (getattr(c, "searched_as", None) or c.label) == accent]
    return out


def measured_changes(members) -> dict[tuple[str, str], dict]:
    """Clear sound changes against the US dictionary form: (set, ref) -> {sound, n, share}."""
    cnt: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for c, spk in members:
        for w in c.words:
            if spk is not None and w.speaker != spk:
                continue
            for s in w.slots:
                if s.kind == "vowel" or s.key in FEATURES:
                    cnt[(s.key, s.ref)][s.actual] += 1
    out = {}
    for k, cn in cnt.items():
        n = sum(cn.values())
        if n < MIN_N:
            continue
        dom, nd = Counter({h: v for h, v in cn.items()}).most_common(1)[0]
        share = nd / n
        if share < MIN_SHARE or _norm(dom) == _norm(k[1]):
            continue
        if k[0] not in FEATURES and dom == "∅":  # a missed vowel, not a real change
            continue
        out[k] = {"set": k[0], "ref": k[1], "sound": dom, "n": n, "share": round(share, 2)}
    return out


def word_in_accent(word: str, changes: dict, voice: str) -> str:
    """The dictionary word with the accent's clear sound changes applied."""
    w = word.lower()
    if voice == "gb":
        return P.reference_ipa([w], "en-gb-x-rp").get(w, "")
    us = P.reference_ipa([w], "en-us").get(w, "")
    if not changes:
        return us
    gb = P.reference_ipa([w], "en-gb-x-rp").get(w, "")
    toks, gb_u = P.tokenize(us), [u for u, _ in P.tokenize(gb)]
    us_u = [u for u, _ in toks]
    us_gb = dict((i, j) for i, j in P.align(us_u, gb_u) if i is not None)
    out = []
    for i, (u, st) in enumerate(toks):
        mark = "ˈ" if st == 1 else "ˌ" if st == 2 else ""
        nxt = us_u[i + 1] if i + 1 < len(us_u) else None
        rep = u
        if P.is_vowel(u) and st:
            gj = us_gb.get(i)
            ls = P.lexical_set(u, gb_u[gj] if gj is not None else None, nxt)
            ch = changes.get((ls, u))
            if ch:
                rep = ch["sound"]
                if rep.endswith("ɹ") and nxt == "ɹ":
                    rep = rep[:-1]
        elif u == "ɹ" and (nxt is None or not P.is_vowel(nxt)) and i > 0 and P.is_vowel(us_u[i - 1]):
            ch = changes.get(("R_AFTER_VOWEL", "ɹ"))
            if ch and ch["sound"] == "∅":
                rep = ""
        elif u == "ɚ":
            ch = changes.get(("R_AFTER_VOWEL", "ɚ"))
            if ch and ch["sound"] == "∅":
                rep = "ə"
        elif u == "ɾ":
            ch = changes.get(("T_BETWEEN_VOWELS", "ɾ"))
            if ch and ch["sound"] != "∅":
                rep = ch["sound"]
        out.append(mark + rep if rep else "")
    return "".join(out)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z]+(?:'[a-z]+)?", text.lower())


def request_key(accent: str, text: str) -> str:
    return hashlib.sha1(f"{accent}|{text.lower().strip()}".encode()).hexdigest()[:12]


def make_requests(work: Path, accents: list[str], words: list[str] | None = None,
                  sentences: bool = False, limit: int = 0) -> list[dict]:
    """Requests for ad-hoc use (the library writes its own synth_requests.json):
    every studied word (or `words`), and optionally every English sentence."""
    samples = load_samples(work)
    if words is None:
        seen = Counter(w.word.lower() for c in samples for w in c.words if w.slots)
        words = [w for w, _ in seen.most_common()]
    words = [w for w in dict.fromkeys(x.lower() for x in words) if re.fullmatch(r"[a-z']+", w)]
    if limit:
        words = words[:limit]
    texts = [("word", w) for w in words]
    if sentences:
        for c in samples:
            if c.language and c.language != "en" or not c.words:
                continue
            if c.words[0].sentence is None:
                from dialect_coaching.analyze import punctuate
                c = punctuate(c)
            groups = defaultdict(list)
            for w in c.words:
                if w.sentence is not None:
                    groups[w.sentence].append(w)
            texts += [("sentence", " ".join((w.display or w.word) for w in ws)) for ws in groups.values()]
    return [{"key": request_key(a, t), "accent": a, "text": t, "kind": k} for a in accents for k, t in texts]


def load_samples(work: Path) -> list[ClipAnalysis]:
    from dialect_coaching.pipeline import all_samples  # references help voice their accents
    return [a for a, p in all_samples(Path(work)) if ":" not in p.stem]


def build(work: str | Path, requests: list[dict] | None = None, speed: float = 0.9, log=print) -> dict:
    """Render each request {key, accent, text, kind} to WORK/synth/<key>.mp3 and
    record {key: {accent, text, kind, ipa, engine}} in WORK/synth/index.json,
    plus "_accents": {label: {voice, method, changes}}. Requests default to
    WORK/synth_requests.json (written by the library build). Rendered keys are
    skipped."""
    work = Path(work)
    if requests is None:
        rq = work / "synth_requests.json"
        requests = json.loads(rq.read_text()) if rq.exists() else []
    out = work / "synth"
    out.mkdir(parents=True, exist_ok=True)
    ip = out / "index.json"
    index = json.loads(ip.read_text()) if ip.exists() else {}
    samples = load_samples(work)
    specs, accents = {}, index.setdefault("_accents", {})
    for acc in dict.fromkeys(r["accent"] for r in requests):
        voice = tts.accent_of(acc)
        ch = {} if voice == "gb" else measured_changes(speakers_of(samples, acc))
        specs[acc] = (voice, ch)
        accents[acc] = {"voice": voice, "changes": list(ch.values()),
                        "method": ("RP dictionary pronunciation, British voice" if voice == "gb" else
                                   f"American dictionary pronunciation with {len(ch)} measured sound change(s)")}
        log(f"[synth] {acc}: {accents[acc]['method']}")
    done = 0
    for n, r in enumerate(requests, 1):
        key = r.get("key") or request_key(r["accent"], r["text"])
        f = out / f"{key}.mp3"
        if key in index and f.exists():
            continue
        voice, ch = specs[r["accent"]]
        ipa = " ".join(filter(None, (word_in_accent(x, ch, voice) for x in _words(r["text"]))))
        if not ipa:
            continue
        try:
            uri, eng, _ = tts.speak(ipa, voice, speed)
        except Exception as e:
            log(f"[synth] {r['text'][:40]!r} in {r['accent']}: {e}")
            continue
        f.write_bytes(base64.b64decode(uri.split(",", 1)[1]))
        index[key] = {"accent": r["accent"], "text": r["text"], "kind": r.get("kind", "word"),
                      "ipa": ipa, "engine": eng}
        done += 1
        if done % 50 == 0:
            log(f"[synth] {n}/{len(requests)}")
            ip.write_text(json.dumps(index, ensure_ascii=False, indent=1))
    ip.write_text(json.dumps(index, ensure_ascii=False, indent=1))
    log(f"[synth] rendered {done} new, {len(index) - 1} in {ip}")
    return index
