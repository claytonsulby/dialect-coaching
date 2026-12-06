"""Reference samples: recordings whose accent is labelled by a trusted
accent site, used as baselines and as a sanity check on the classifier.

Source so far: the Speech Accent Archive (accent.gmu.edu, George Mason
University): every speaker reads the same paragraph and the site records
where they were born and raised. The site is crawled politely: one page per
second, each speaker's detail page fetched once and cached, and audio
downloaded only for the few speakers a reference set needs.

A reference set is {"accent", "source": "saa", "birthplace": regex, "limit"}
(trials/references.json). Each chosen speaker becomes an analysis in work/eval/references/ (kept out
of work/analysis/, which feeds the library: references are only for
building baselines and checking the classifier), with source.reference =
{accent, site, url, birthplace}.

The check (reference_check in classify_all): each reference speaker is
classified against baselines built WITHOUT that speaker (leave one out), and
work/eval/reference_check.json records per accent how many were put back in the
right accent.
"""
from __future__ import annotations

import json
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

from dialect_coaching.analyze import ClipAnalysis, analyze_clip
from dialect_coaching.clips import fetch_window

SAA_SITE = "Speech Accent Archive"
SAA_LICENSE = "Speech Accent Archive (George Mason University), for research and teaching"
DELAY_S = 1.0


def ref_dir(work: Path) -> Path:
    return Path(work) / "eval" / "references"


def reference_paths(work: Path) -> list[Path]:
    """Reference analyses; older runs kept them in work/analysis, so move those."""
    work = Path(work)
    d = ref_dir(work)
    for old in sorted((work / "analysis").glob("ref_*.json")):
        d.mkdir(parents=True, exist_ok=True)
        old.rename(d / old.name)
    old_chk = work / "reference_check.json"
    if old_chk.exists():
        (work / "eval").mkdir(parents=True, exist_ok=True)
        old_chk.rename(work / "eval" / "reference_check.json")
    return sorted(d.glob("*.json")) if d.exists() else []


def is_reference(clip: ClipAnalysis) -> bool:
    return bool((clip.source or {}).get("reference"))


def reference_accent(clip: ClipAnalysis) -> str | None:
    return ((clip.source or {}).get("reference") or {}).get("accent")


def _saa_index(work: Path, log=print) -> list[dict]:
    """Every English speaker's detail (birthplace, audio url), fetched once at
    one page per second and cached in work/references/saa_index.json."""
    from web.services import speech_accent_archive as saa
    path = work / "references" / "saa_index.json"
    cache = json.loads(path.read_text()) if path.exists() else {}
    langs = [u for u, n in saa._get_language_list() if n.strip().lower() == "english"]
    if not langs:
        raise RuntimeError("Speech Accent Archive: no English language page found")
    time.sleep(DELAY_S)
    details = saa._get_speakers_for_language(langs[0])
    new = 0
    for d in details:
        if d in cache:
            continue
        time.sleep(DELAY_S)
        try:
            cache[d] = saa._get_speaker_detail(d)
        except Exception as e:  # noqa: BLE001
            log(f"[reference] skip {d}: {e}")
            continue
        new += 1
        if new % 50 == 0:
            log(f"[reference] Speech Accent Archive: {len(cache)}/{len(details)} speakers indexed")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cache, ensure_ascii=False, indent=1))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, ensure_ascii=False, indent=1))
    return [{**v, "detail": k} for k, v in cache.items()]


def fetch_references(work: str | Path, sets: list[dict], whisper: str = "small", log=print) -> list[Path]:
    """Analyse up to `limit` Speech Accent Archive speakers per reference set."""
    work = Path(work)
    index = None
    made = []
    for rs in sets:
        if rs.get("source", "saa") != "saa":
            log(f"[reference] {rs['accent']}: source {rs.get('source')} not supported yet")
            continue
        index = index if index is not None else _saa_index(work, log)
        pat = re.compile(rs["birthplace"], re.I)
        excl = re.compile(rs["exclude"], re.I) if rs.get("exclude") else None
        picks = [d for d in index if d.get("audio_url") and pat.search(d.get("birthplace", "") or "")
                 and not (excl and excl.search(d.get("birthplace", "") or ""))]
        picks.sort(key=lambda d: int(d["speaker_id"]) if str(d.get("speaker_id", "")).isdigit() else 0)
        n = 0
        for d in picks:
            if n >= rs.get("limit", 6):
                break
            sid = f"ref_saa{d['speaker_id']}"
            aj = ref_dir(work) / f"{sid}.json"
            if not aj.exists():
                try:
                    time.sleep(DELAY_S)
                    wav = fetch_window(d["audio_url"], work / "audio" / f"{sid}.wav", 0, 75)
                    url = f"https://accent.gmu.edu/{d['detail'].lstrip('/')}"
                    a = analyze_clip(wav, sid, rs["accent"], whisper_size=whisper, source={
                        "title": f"{SAA_SITE}: speaker {d['speaker_id']} ({d.get('birthplace', '').strip()})",
                        "url": url, "license": SAA_LICENSE, "audio_url": d["audio_url"],
                        "why": f"Reference: labelled by {SAA_SITE} (born {d.get('birthplace', '').strip()})",
                        "reference": {"accent": rs["accent"], "site": SAA_SITE, "url": url,
                                      "birthplace": d.get("birthplace", "").strip()}})
                    a.searched_as = rs["accent"]
                except Exception as e:  # noqa: BLE001
                    log(f"[reference] {sid}: {e}")
                    continue
                if a.language and a.language != "en" or len(a.words) < 30:
                    log(f"[reference] {sid}: unusable ({len(a.words)} words, {a.language})")
                    continue
                aj.parent.mkdir(parents=True, exist_ok=True)
                aj.write_text(a.to_json())
            log(f"[reference] {rs['accent']}: {sid} ({d.get('birthplace', '').strip()})")
            made.append(aj)
            n += 1
        if n < rs.get("limit", 6):
            log(f"[reference] {rs['accent']}: only {n} speakers match /{rs['birthplace']}/")
    return made


def check_summary(refs: list[ClipAnalysis]) -> dict:
    """Accuracy per accent from the (leave-one-out) labels already written
    into each reference sample's speakers."""
    rows, per = [], defaultdict(lambda: {"n": 0, "correct": 0, "unclassified": 0, "confused_with": Counter()})
    for c in refs:
        true = reference_accent(c)
        sp = (c.speakers or [{}])[0]
        acc = sp.get("accent") or {}
        pred = acc.get("label")
        rows.append({"sample_id": c.clip_id, "speaker": sp.get("id"), "true": true, "predicted": pred,
                     "best_guess": acc.get("best_guess"), "score": acc.get("score"),
                     "confidence": acc.get("confidence"), "birthplace": c.source["reference"].get("birthplace"),
                     "site": c.source["reference"].get("site")})
        p = per[true]
        p["n"] += 1
        if pred == true:
            p["correct"] += 1
        elif pred in (None, "Unclassified"):
            p["unclassified"] += 1
        else:
            p["confused_with"][pred] += 1
    accents = {k: {"n": v["n"], "correct": v["correct"], "unclassified": v["unclassified"],
                   "accuracy": round(v["correct"] / v["n"], 2) if v["n"] else None,
                   "confused_with": dict(v["confused_with"].most_common())} for k, v in per.items()}
    n = sum(v["n"] for v in accents.values())
    ok = sum(v["correct"] for v in accents.values())
    return {"method": "each reference speaker is classified against references built without them (leave one out)",
            "overall": {"n": n, "correct": ok, "accuracy": round(ok / n, 2) if n else None},
            "accents": accents, "speakers": rows}
