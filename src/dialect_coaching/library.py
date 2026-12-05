"""Clip library (goal 1): every clip a search found and analysed, ready to
listen to in a lyrics-style transcript.

Reads a work directory left by `pipeline.run` (analysis/*.json, audio/*.wav,
comparison.json) and writes:

  <out>/library.json        one record per clip: source, accent scores,
                            transcript split into lines with word timings
  <out>/audio/<clip_id>.mp3 the clip, small mono MP3 (needs ffmpeg)
  <out>/index.html          templates/clip_library.html (loads library.json)

The HTML is a published artifact page: it fetches library.json and the MP3s
by relative path. The audio is often BBC or podcast audio, so the output
folder must stay out of the public repo (see skills/clip-library).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from dialect_coaching import phones as P

TEMPLATE = Path(__file__).parent / "templates" / "clip_library.html"
PROFILES = Path(__file__).resolve().parents[2] / "web" / "seed_data" / "accent_profiles.json"

FEATURE_NAMES = {
    "R_AFTER_VOWEL": "R after a vowel",
    "T_BETWEEN_VOWELS": "T between vowels",
    "FINAL_T": "T at the end of a word",
    "ING": "-ING endings",
    "L_AFTER_VOWEL": "L after a vowel",
    "TH": "TH sounds",
}


def _norm(s: str) -> str:
    return re.sub(r"[^\w']", "", s.lower()).replace("’", "'")


def score_profile(words: list[dict], profile: dict) -> float:
    """Same scoring as compare.accent_match, on plain analysis JSON."""
    heard: dict[str, Counter] = defaultdict(Counter)
    for w in words:
        for s in w["slots"]:
            heard[s["ref"].replace("ː", "")][s["actual"].replace("ː", "")] += 1
    obs = []
    for pat in profile.get("patterns", []):
        exp = pat["expected_phone"].replace("ː", "")
        act = pat["actual_phone"].replace("ː", "").replace("Ø", "∅")
        c = heard.get(exp)
        if c:
            obs.append(c[act] / sum(c.values()))
    return round(sum(obs) / len(obs), 2) if obs else 0.0


def lines_from(text: str, words: list[dict], max_words: int = 12) -> list[dict]:
    """Split the transcript into short lines (sentence ends, long pauses, or a
    comma once a line is long) keeping Whisper's punctuation and capitals."""
    toks = text.split()
    out, line = [], []
    ti = 0
    for wi, w in enumerate(words):
        shown = w["word"]
        # walk the punctuated text in step with the timed words
        for k in range(ti, min(ti + 4, len(toks))):
            if _norm(toks[k]) == _norm(w["word"]):
                shown, ti = toks[k], k + 1
                break
        sets = [s["key"] for s in w["slots"]]
        line.append({"w": shown, "s": round(w["start"], 2), "e": round(w["end"], 2),
                     "ipa": w.get("actual", ""), "ref": w.get("ref_gb") or w.get("ref_us", ""), "sets": sets,
                     "sp": w.get("speaker")})
        gap = (words[wi + 1]["start"] - w["end"]) if wi + 1 < len(words) else 9.0
        n = len(line)
        turn = wi + 1 < len(words) and words[wi + 1].get("speaker") != w.get("speaker")
        end = turn or (shown.endswith((".", "?", "!")) and n >= 3) or gap > 1.0 or (gap > 0.6 and n >= 5) or (
            n >= max_words and (gap > 0.25 or shown.endswith((",", ";", ":")))) or n >= max_words + 4
        if end:
            out.append(line)
            line = []
    if line:
        out.append(line)
    return [{"s": l[0]["s"], "e": l[-1]["e"], "sp": l[0]["sp"], "words": l} for l in out]


def speakers_of(a: dict, profiles: list[dict], want: str | None) -> list[dict]:
    """Per-speaker share and accent scores. Uses the words' "speaker" labels
    (speakers.label_speakers); a clip without them is one unnamed speaker."""
    info = {s["id"]: s for s in a.get("speakers") or [] if isinstance(s, dict) and s.get("id")}
    groups: dict[str, list[dict]] = defaultdict(list)
    for w in a["words"]:
        if w.get("speaker"):
            groups[w["speaker"]].append(w)
    out = []
    for sid, ws in groups.items():
        scores = sorted(({"name": p["name"], "score": score_profile(ws, p)} for p in profiles), key=lambda x: -x["score"])
        target = next((x for x in scores if want and want.lower() in x["name"].lower()), None)
        meta = info.get(sid, {})
        out.append({"id": sid, "name": meta.get("name") or "", "words": len(ws),
                    "seconds": round(meta.get("seconds") or sum(w["end"] - w["start"] for w in ws), 1),
                    "sample": meta.get("sample"), "target": target, "ranking": scores[:4]})
    out.sort(key=lambda x: -x["words"])
    return out


def to_mp3(src: Path, dst: Path, kbps: int = 40) -> bool:
    if not shutil.which("ffmpeg") or not src.exists() or src.stat().st_size < 1000:
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src), "-ac", "1",
                        "-ar", "16000", "-b:a", f"{kbps}k", str(dst)], check=True)
    return True


def build(work: str | Path, out: str | Path, config: dict | None = None, title: str | None = None) -> Path:
    work, out = Path(work), Path(out)
    profiles = json.loads(PROFILES.read_text()) if PROFILES.exists() else []
    config = config or {}
    searched_profile = {}
    exclude = {}
    for side in ("a", "b"):
        c = config.get(side) or {}
        if c.get("label"):
            searched_profile[c["label"]] = c.get("profile")
            exclude[c["label"]] = [x.lower() for x in c.get("exclude", [])]
    used = set()
    comp = work / "comparison.json"
    if comp.exists():
        cd = json.loads(comp.read_text())
        used = {c["clip_id"] for c in cd.get("clips_a", []) + cd.get("clips_b", [])}

    clips = []
    for aj in sorted((work / "analysis").glob("*.json")):
        a = json.loads(aj.read_text())
        if not a.get("words"):
            continue
        cid = a["clip_id"]
        if not to_mp3(work / "audio" / f"{cid}.wav", out / "audio" / f"{cid}.mp3") and not (out / "audio" / f"{cid}.mp3").exists():
            continue
        scores = sorted(({"name": p["name"], "score": score_profile(a["words"], p)} for p in profiles),
                        key=lambda x: -x["score"])
        want = searched_profile.get(a["label"])
        target = next((s for s in scores if want and want.lower() in s["name"].lower()), None)
        src = a.get("source", {})
        hay = (src.get("title", "") + " " + src.get("url", "")).lower()
        if cid in used:
            status = "used"
        elif any(x in hay for x in exclude.get(a["label"], [])):
            status = "dropped"
        else:
            status = "extra"
        sets = Counter(k for w in a["words"] for s in w["slots"] for k in [s["key"]])
        clips.append({
            "id": cid, "label": a["label"], "audio": f"audio/{cid}.mp3", "duration": a["duration"],
            "source": {k: src.get(k, "") for k in ("title", "url", "license", "why")},
            "status": status,
            "target": target, "ranking": scores[:4],
            "sets": dict(sets.most_common()),
            "speakers": speakers_of(a, profiles, want),
            "lines": lines_from(a["text"], a["words"]),
        })
    clips.sort(key=lambda c: (c["label"], -(c["target"] or {}).get("score", 0)))
    data = {
        "title": title or config.get("title") or "Clip library",
        "generated": dt.date.today().isoformat(),
        "accents": [l for l in searched_profile if any(c["label"] == l for c in clips)]
                   + sorted({c["label"] for c in clips} - set(searched_profile)),
        "set_names": {**{k: f"{k} ({v})" for k, v in P.LEXICAL_SET_KEYWORDS.items()}, **FEATURE_NAMES},
        "clips": clips,
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "library.json").write_text(json.dumps(data, ensure_ascii=False))
    shutil.copy(TEMPLATE, out / "index.html")
    return out
