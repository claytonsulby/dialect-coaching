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
import hashlib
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


PARA_PAUSE = 1.5  # seconds of silence that start a new paragraph
SENT_END = (".", "?", "!", "…")


def transcript(text: str, words: list[dict]) -> tuple[list[dict], list[dict], list[int]]:
    """Words with readable punctuation, sentences and paragraphs.

    Uses the analysis's own `display`/`sentence` fields when present (from
    analyze.punctuate); otherwise aligns Whisper's punctuated text to the
    timed words. Where Whisper left a stretch unpunctuated, a pause over
    0.6 s ends a sentence. Fragments such as "-dog?" join the word before
    ("pig-dog?"), a lone "i" becomes "I", and sentences start with a capital.
    Paragraphs break at a speaker change, a pause over 1.5 s, or after six
    sentences. Returns (words, sentences, paragraph start sentence indexes).
    """
    toks = text.split()
    ti = 0
    out: list[dict] = []
    for w in words:
        shown = w.get("display")
        if not shown:
            shown = w["word"]
            for k in range(ti, min(ti + 4, len(toks))):
                if _norm(toks[k]) == _norm(w["word"]):
                    shown, ti = toks[k], k + 1
                    break
        out.append({"w": shown, "s": round(w["start"], 2), "e": round(w["end"], 2),
                    "ipa": "".join(x[0] for x in w["phones"]) if w.get("phones") else w.get("actual", ""), "sets": [x["key"] for x in w["slots"]],
                    "sp": w.get("speaker"), "_sn": w.get("sentence"),
                    **({"v": [[x["key"], x["actual"]] for x in w["slots"]]} if w["slots"] else {}),
                    # sub-word timing: each sound heard with its times, and which sound each letter spells
                    **({"ph": [[x[0], round(x[1], 3), round(x[2], 3)] for x in w["phones"]]} if w.get("phones") else {}),
                    **({"lt": [[round(a, 3), round(b, 3)] for a, b in w["letters"]]} if w.get("letters") else {})})
    has_given = any(x["_sn"] is not None for x in out)
    punct = sum(x["w"].endswith(SENT_END) for x in out)
    sparse = punct < len(out) / 30
    sents, cur, start = [], 0, 0
    for i, x in enumerate(out):
        if x["w"].startswith("-") and i > 0:
            x["w"], x["j"] = x["w"][1:] or "-", 1
        if x["w"] == "i" or x["w"].startswith(("i'", "i’")):
            x["w"] = "I" + x["w"][1:]
        if i == start and x["w"][:1].islower():
            x["w"] = x["w"][0].upper() + x["w"][1:]
        nxt = out[i + 1] if i + 1 < len(out) else None
        gap = (nxt["s"] - x["e"]) if nxt else 9.0
        if has_given:
            end = nxt is None or nxt["_sn"] != x["_sn"] or nxt["sp"] != x["sp"]
        else:
            end = (nxt is None or x["w"].endswith(SENT_END) or (nxt["sp"] != x["sp"])
                   or (sparse and gap > 0.6 and i - start >= 2) or gap > 1.5 or i - start >= 40)
        if end:
            if not x["w"].rstrip('"\'”’)').endswith(SENT_END):
                x["w"] = x["w"].rstrip(",;:") + "."
            sents.append({"a": start, "b": i, "s": out[start]["s"], "e": x["e"], "sp": out[start]["sp"]})
            start = i + 1
    for x in out:
        x.pop("_sn", None)
        if x.get("sp") is None:
            x.pop("sp", None)
    # paragraphs: only where a long pause falls at the end of a sentence, as a
    # writer would break; speaker changes stay inline (the page colours them)
    paras = [0] + [k for k in range(1, len(sents)) if sents[k]["s"] - sents[k - 1]["e"] > PARA_PAUSE]
    return out, sents, paras


CONF = {"high": "solid", "medium": "fair", "low": "thin", "solid": "solid", "fair": "fair", "thin": "thin"}
MIN_WORDS, MIN_SECONDS = 100, 30.0


def speaker_accent(meta: dict, scores: list[dict], words: int, seconds: float) -> dict | None:
    """The accent a speaker is classified as. The pipeline's per-speaker call
    (speakers[].accent, compared with trusted baselines) wins; without it, the
    top of the textbook checklist ranking, always marked thin. None when there
    is too little speech to judge."""
    acc = meta.get("accent")
    if isinstance(acc, dict) and (acc.get("label") or acc.get("name")):
        label = acc.get("label") or acc.get("name")
        if label.lower() == "unclassified":
            return None  # a weak call: the speaker's "unsure" note carries the best guess
        ru = acc.get("runner_up") or {}
        return {"label": label, "score": acc.get("score"), "confidence": CONF.get(acc.get("confidence"), "thin"),
                "method": acc.get("method") or "baseline", "baseline": acc.get("baseline") or "",
                "runner_up": (ru.get("label") or ru.get("name")) if ru else None}
    if "accent" in meta:  # the pipeline looked and said too short
        return None
    if words < MIN_WORDS and seconds < MIN_SECONDS or not scores:
        return None
    return {"label": scores[0]["name"], "score": scores[0]["score"], "confidence": "thin",
            "method": "checklist", "baseline": "textbook checklist (accent_profiles.json)",
            "runner_up": scores[1]["name"] if len(scores) > 1 else None}


def _guess(acc) -> str | None:
    """For an Unclassified speaker, the accent the computer leaned towards."""
    if isinstance(acc, dict) and str(acc.get("label") or acc.get("name") or "").lower() == "unclassified":
        g = acc.get("best_guess") or {}
        return (g.get("label") or g.get("name")) if isinstance(g, dict) else g
    return None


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
                    "sample": meta.get("sample"), "target": target, "ranking": scores[:4],
                    "accent": speaker_accent(meta, scores, len(ws), meta.get("seconds") or sum(w["end"] - w["start"] for w in ws)),
                    "accent_scores": [{"label": x.get("label") or x.get("name"), "score": x.get("score")}
                                      for x in (meta.get("accent_scores") or meta.get("accents") or [])][:6],
                    "evidence": meta.get("accent_evidence") or [],
                    "language": (meta.get("language") or {}).get("code") if isinstance(meta.get("language"), dict) else meta.get("language"),
                    "excluded": meta.get("excluded") or None,
                    "best_guess": _guess(meta.get("accent"))})
    out.sort(key=lambda x: -x["words"])
    return out


UI_CSS = Path(__file__).parent / "templates" / "ui.css"


def inline_ui(html: str) -> str:
    """Put the shared design system (templates/ui.css) into a page."""
    return html.replace("/*__UI_CSS__*/", UI_CSS.read_text() if UI_CSS.exists() else "")


def to_mp3(src: Path, dst: Path, kbps: int = 40) -> bool:
    if not shutil.which("ffmpeg") or not src.exists() or src.stat().st_size < 1000:
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src), "-ac", "1",
                        "-ar", "16000", "-b:a", f"{kbps}k", str(dst)], check=True)
    return True


def embed_report(src: Path, out: Path, comparison: Path | None = None) -> bool:
    """Re-render a finished report.html (its data is embedded) with the
    current report template, as the app's Report page."""
    if not src.exists():
        return False
    m = re.search(r'<script type="application/json" id="report-data">(.*?)</script>', src.read_text(), re.S)
    if not m:
        return False
    from dialect_coaching.report import render
    data = json.loads(m.group(1).replace("<\\/", "</"))
    # older reports carry no clip ids; they follow comparison.json's clip order
    if comparison and comparison.exists() and any("id" not in c for c in data.get("clips", [])):
        cd = json.loads(comparison.read_text())
        metas = cd.get("clips_a", []) + cd.get("clips_b", [])
        if len(metas) == len(data["clips"]):
            for c, mt in zip(data["clips"], metas):
                c.setdefault("id", mt["clip_id"])
    render(data, out)
    return True


def synth_text(t: str) -> str:
    """The text a synthetic clip is keyed by: lower case, straight quotes, no outer punctuation."""
    t = t.lower().replace("\u2019", "'")
    return re.sub(r"\s+", " ", re.sub(r"^[^\w']+|[^\w']+$", "", t)).strip()


def synth_key(accent: str, text: str) -> str:
    return hashlib.sha1(f"{accent}|{synth_text(text)}".encode()).hexdigest()[:12]


SYNTH_SHARED_WORDS = 60
SYNTH_MAX_SENTENCE_WORDS = 30


def synth_requests(work: Path, data: dict, searched: dict) -> list[dict]:
    """What the Compare page may ask the synthetic voice to say, written to WORKDIR/synth_requests.json.

    Words: each sound's keywords, the commonest example word of each sound per accent, and the
    words most shared between accents, in every accent. Sentences: those from samples in the
    report, in the searched accents only, so the list stays a few thousand short renders at most.
    """
    accents = [a["label"] for a in data["accent_list"]]
    by_acc: dict[str, Counter] = defaultdict(Counter)
    per_set: dict[tuple, Counter] = defaultdict(Counter)
    for c in data["clips"]:
        lab = {sp["id"]: (sp.get("accent") or {}).get("label") for sp in c["speakers"]}
        for w in c["words"]:
            a, t = lab.get(w.get("sp")), synth_text(w["w"])
            if not a or len(t) < 2 or not re.match(r"^[a-z']+$", t):
                continue
            by_acc[a][t] += 1
            for k, _ in w.get("v", []):
                per_set[(a, k)][t] += 1
    words = {k.strip() for v in P.LEXICAL_SET_KEYWORDS.values() for k in v.split(",")}
    words |= {cnt.most_common(1)[0][0] for cnt in per_set.values() if cnt}
    shared = Counter({t: min(by_acc[a][t] for a in accents if by_acc[a][t]) for t in set().union(*by_acc.values())
                      if sum(1 for a in accents if by_acc[a][t]) >= 2}) if by_acc else Counter()
    words |= {t for t, _ in shared.most_common(SYNTH_SHARED_WORDS)}
    reqs = [{"key": synth_key(a, t), "accent": a, "text": t, "kind": "word"} for a in accents for t in sorted(words)]
    sents = []
    for c in data["clips"]:
        if c.get("status") != "used":
            continue
        for s in c["sentences"]:
            if s["b"] - s["a"] < SYNTH_MAX_SENTENCE_WORDS:
                sents.append(" ".join(w["w"] for w in c["words"][s["a"]:s["b"] + 1]))
    for a in [l for l in searched if l in accents]:
        reqs += [{"key": synth_key(a, t), "accent": a, "text": synth_text(t), "kind": "sentence"} for t in dict.fromkeys(sents)]
    # compares the coach built (the db collection `compares`, exported to WORKDIR/compares.json):
    # every computer-voice column says every word, phrase and clip row
    cf = work / "compares.json"
    if cf.exists():
        for x in json.loads(cf.read_text()):
            voices = [c["v"] for c in x.get("cols", []) if c.get("t") == "voice"]
            texts = [r.get("text") if r.get("t") == "clip" else r.get("v") for r in x.get("rows", []) if r.get("t") in ("word", "text", "clip")]
            reqs += [{"key": synth_key(a, t), "accent": a, "text": synth_text(t), "kind": "compare"}
                     for a in voices for t in texts if t and synth_text(t)]
    seen = set()
    reqs = [r for r in reqs if not (r["key"] in seen or seen.add(r["key"]))]
    work.mkdir(parents=True, exist_ok=True)
    (work / "synth_requests.json").write_text(json.dumps(reqs, ensure_ascii=False, indent=0))
    return reqs


SPRITE_GAP = 0.3   # seconds of silence between clips in a synth sprite
SPRITE_SIZE = 60   # clips per sprite file


def _pcm(src: Path, rate: int = 24000) -> bytes | None:
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-f", "s16le", "-ac", "1", "-ar", str(rate), "-"],
                           capture_output=True, check=True)
        return r.stdout
    except (OSError, subprocess.CalledProcessError):
        return None


def synth_files(work: Path, out: Path, reqs: list[dict] | None = None) -> dict:
    """Pack rendered synthetic clips (WORKDIR/synth/<key>.mp3 + index.json) next to the page.

    Clips are joined into a few "sprite" files (synth/s<n>.mp3, SPRITE_SIZE clips each, with
    SPRITE_GAP of silence between them) because an artifact holds at most 512 files.
    Returns {"<accent>|<text>": {"f": "synth/s0.mp3", "s": start, "e": end, "ipa": ...}}.
    Without ffmpeg it falls back to one file per clip ({"f": "synth/<key>.mp3"}).
    """
    idx_file = work / "synth" / "index.json"
    if not idx_file.exists():
        return {}
    idx = json.loads(idx_file.read_text())
    items = [(k, m) for k, m in sorted(idx.items(), key=lambda kv: (kv[1].get("accent", ""), kv[1].get("kind", ""), kv[0]))
             if not k.startswith("_") and (work / "synth" / f"{k}.mp3").exists()]
    if not items:
        return {}
    (out / "synth").mkdir(parents=True, exist_ok=True)
    res = {}
    rate = 24000
    have_ffmpeg = shutil.which("ffmpeg") is not None
    if not have_ffmpeg:
        for key, meta in items:
            shutil.copyfile(work / "synth" / f"{key}.mp3", out / "synth" / f"{key}.mp3")
            res[f"{meta['accent']}|{synth_text(meta['text'])}"] = {"f": f"synth/{key}.mp3", "ipa": meta.get("ipa", "")}
        return res
    gap = b"\0\0" * int(rate * SPRITE_GAP)
    n = 0
    for i in range(0, len(items), SPRITE_SIZE):
        buf, t, entries = bytearray(gap), SPRITE_GAP, []
        for key, meta in items[i:i + SPRITE_SIZE]:
            pcm = _pcm(work / "synth" / f"{key}.mp3", rate)
            if not pcm:
                continue
            d = len(pcm) / 2 / rate
            entries.append((meta, round(t, 3), round(t + d, 3)))
            buf += pcm + gap
            t += d + SPRITE_GAP
        if not entries:
            continue
        name = f"synth/s{n}.mp3"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", "-",
                        "-c:a", "libmp3lame", "-b:a", "64k", str(out / name)], input=bytes(buf), check=True)
        for meta, s0, e0 in entries:
            res[f"{meta['accent']}|{synth_text(meta['text'])}"] = {"f": name, "s": s0, "e": e0, "ipa": meta.get("ipa", "")}
        n += 1
    return res


def build(work: str | Path, out: str | Path, config: dict | None = None, title: str | None = None,
          report: str | Path | None = None, synth: bool = False) -> Path:
    """report: a finished report.html to include as the app's Report page
    (default: <work>/report.html when it exists)."""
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
    used, used_sp = set(), set()
    comp = work / "comparison.json"
    if comp.exists():
        cd = json.loads(comp.read_text())
        # Report clip ids may name one speaker: "<clip>:<speaker>".
        used_sp = {c["clip_id"] for c in cd.get("clips_a", []) + cd.get("clips_b", [])}
        used = {u.split(":")[0] for u in used_sp}

    clips = []
    for aj in sorted((work / "analysis").glob("*.json")):
        a = json.loads(aj.read_text())
        if not a.get("words"):
            continue
        cid = a["clip_id"]
        if not any(w.get("speaker") for w in a["words"]):
            # not told apart yet: treat the whole sample as one speaker
            for w in a["words"]:
                w["speaker"] = "S1"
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
        heard: dict[str, Counter] = defaultdict(Counter)
        expect: dict[str, Counter] = defaultdict(Counter)
        for w in a["words"]:
            for sl in w["slots"]:
                heard[sl["key"]][sl["actual"]] += 1
                expect[sl["key"]][sl["ref"]] += 1
        sets = {k: {"n": sum(c.values()), "heard": c.most_common(1)[0][0], "share": round(c.most_common(1)[0][1] / sum(c.values()), 2),
                    "dict": expect[k].most_common(1)[0][0]} for k, c in sorted(heard.items(), key=lambda kv: -sum(kv[1].values()))}
        clips.append({
            "id": cid, "label": a.get("searched_as") or a["label"], "language": a.get("language"), "audio": f"audio/{cid}.mp3", "duration": a["duration"],
            "source": {**{k: src.get(k, "") for k in ("title", "url", "license", "why")},
                       **({"reference": src["reference"]} if src.get("reference") else {})},
            **({"reference": src["reference"]} if src.get("reference") else {}),
            "status": status, "in_report": status == "used",
            "target": target, "ranking": scores[:4],
            "sets": sets,
            "speakers": [dict(sp, in_report=f"{cid}:{sp['id']}" in used_sp) for sp in speakers_of(a, profiles, want)],
        })
        clips[-1]["words"], clips[-1]["sentences"], clips[-1]["paras"] = transcript(a["text"], a["words"])
    clips.sort(key=lambda c: (c["label"], -(c["target"] or {}).get("score", 0)))
    # accent names: show a searched accent's profile under the coach's own label
    alias = {}
    for c in clips:
        for sp in c["speakers"]:
            acc = sp.get("accent")
            if not acc:
                continue
            for lab, prof in searched_profile.items():
                if prof and (prof.lower() in acc["label"].lower() or acc["label"].lower() in prof.lower()):
                    alias[acc["label"]] = lab
            acc["label"] = alias.get(acc["label"], acc["label"])
            if acc.get("runner_up"):
                acc["runner_up"] = alias.get(acc["runner_up"], acc["runner_up"])
            for x in sp["accent_scores"]:
                x["label"] = alias.get(x["label"], x["label"])
    def ali(label):
        """A textbook accent name under the coach's own label, when it is one she searched for."""
        if not label:
            return label
        if isinstance(label, dict):
            return {**label, "label": ali(label.get("label")), "name": ali(label.get("name") or label.get("label"))}
        for lab, prof in searched_profile.items():
            if prof and (prof.lower() in label.lower() or label.lower() in prof.lower()):
                return lab
        return alias.get(label, label)
    # labelled reference recordings only test the classifier; they stay out of the coach's app
    clips = [c for c in clips if not c.get("reference")]
    for c in clips:
        for sp in c["speakers"]:
            if sp.get("best_guess"):
                sp["best_guess"] = ali(sp["best_guess"])
        if c.get("reference"):   # labelled samples from accent sites (Speech Accent Archive)
            c["label"] = ali(c["label"])
            c["reference"] = {**c["reference"], "accent": ali(c["reference"].get("accent"))}
    found = Counter(sp["accent"]["label"] for c in clips for sp in c["speakers"] if sp.get("accent"))
    accent_list = [l for l in searched_profile if any(c["label"] == l for c in clips)] + [l for l, _ in found.most_common() if l not in searched_profile]
    baselines = []
    if (work / "accents.json").exists():
        baselines = json.loads((work / "accents.json").read_text()).get("baselines") or []
    # numbered sources, one per page/URL, cited as footnotes
    refs: dict[str, int] = {}
    sources = []
    for c in clips:
        key = c["source"]["url"] or c["source"]["title"]
        if key not in refs:
            refs[key] = len(sources) + 1
            sources.append({"n": refs[key], **c["source"], "clips": []})
        sources[refs[key] - 1]["clips"].append(c["id"])
        c["ref"] = refs[key]
    data = {
        "sources": sources,
        "title": title or "Accent library",
        "generated": dt.date.today().isoformat(),
        "accents": [l for l in searched_profile if any(c["label"] == l for c in clips)]
                   + sorted({c["label"] for c in clips} - set(searched_profile)),
        "accent_list": [{"label": l, "speakers": found[l], "samples": sum(any((sp.get("accent") or {}).get("label") == l for sp in c["speakers"]) for c in clips),
                         "searched": l in searched_profile} for l in accent_list],
        "baselines": baselines,
        "set_names": {**{k: f"{k} ({v})" for k, v in P.LEXICAL_SET_KEYWORDS.items()}, **FEATURE_NAMES},
        "clips": clips,
    }
    out.mkdir(parents=True, exist_ok=True)
    rep = Path(report) if report else work / "report.html"
    if embed_report(rep, out / "report.html", work / "comparison.json"):
        data["report"] = {"file": "report.html", "title": config.get("title") or "Accent report"}
    data.pop("baselines", None)
    # the computer voice is off in the app (the coach, 2026-12-06: not ready); synth_requests,
    # synth_files and `dialect-coaching synth` stay in the pipeline for later
    if synth:
        data["synth"] = synth_files(work, out, synth_requests(work, data, searched_profile))
        if data["synth"]:
            data["synth_accents"] = json.loads((work / "synth" / "index.json").read_text()).get("_accents") or {}
    (out / "library.json").write_text(json.dumps(data, ensure_ascii=False))
    (out / "index.html").write_text(inline_ui(TEMPLATE.read_text()))
    return out
