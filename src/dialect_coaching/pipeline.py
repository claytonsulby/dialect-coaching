"""End-to-end run: find clips -> analyse -> score -> compare -> report.

Everything is cached under a work directory so a run can be resumed and
each stage inspected:

  work/candidates_<side>.json     search hits
  work/audio/<clip_id>.wav        downloaded windows
  work/analysis/<clip_id>.json    per-clip analysis
  work/comparison.json            the IPA translation map
  work/report.html                the report
"""
from __future__ import annotations

import hashlib
from collections import Counter
import json
from dataclasses import asdict
from pathlib import Path

from dialect_coaching.analyze import ClipAnalysis, analyze_clip
from dialect_coaching.clips import Candidate, fetch_window, find_candidates, save_candidates
from dialect_coaching.compare import accent_match, compare
from dialect_coaching.report import build_report_data, render

PROFILES = Path(__file__).resolve().parents[2] / "web" / "seed_data" / "accent_profiles.json"


def load_profile(name_part: str | None) -> dict | None:
    if not name_part or not PROFILES.exists():
        return None
    for p in json.loads(PROFILES.read_text()):
        if name_part.lower() in p["name"].lower():
            return p
    return None


def clip_id_for(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()[:10]


def gather_side(side: str, cfg: dict, work: Path, whisper: str, log=lambda *a: print(*a, flush=True),
                samples: list | None = None) -> tuple[list[ClipAnalysis], dict]:
    """cfg keys: label, place, extra_terms, sources, profile, clips (manual list of
    {audio_url|path, title, url, license, start, duration}), max_candidates, keep."""
    work.mkdir(parents=True, exist_ok=True)
    cands: list[Candidate] = [Candidate(c.get("source", "Manual"), c.get("title", ""), c.get("url", ""),
                                        c.get("audio_url") or c["path"], c.get("license", ""), "",
                                        c.get("why", "chosen by hand"), {"start": c.get("start", 0), "duration": c.get("duration", 90)})
                              for c in cfg.get("clips", [])]
    cached = work / f"candidates_{side}.json"
    if cfg.get("_cached") and cached.exists():
        # reuse the last search: no network search, no new downloads beyond what is cached
        cands = [Candidate(**d) for d in json.loads(cached.read_text())]
        log(f"[{side}] reusing {len(cands)} cached candidates")
    elif cfg.get("place") or cfg.get("extra_terms"):
        found = find_candidates(cfg.get("place", ""), cfg.get("sources"), cfg.get("extra_terms"))
        log(f"[{side}] {len(found)} search hits")
        cands += found[: cfg.get("max_candidates", 12)]
    # Hand-curated drop list: search hits whose speaker turned out not to have the
    # target accent (e.g. an Australian guest on a British show). Matched on title or URL.
    exclude = [x.lower() for x in cfg.get("exclude", [])]
    cands = [c for c in cands if not any(x in c.title.lower() or x in c.url.lower() for x in exclude)]
    save_candidates(cands, work / f"candidates_{side}.json")

    profile = load_profile(cfg.get("profile"))
    deleted = deleted_samples(load_corrections(work))
    analyses, scores = [], {}
    for c in cands:
        cid = clip_id_for(c.audio_url)
        if cid in deleted:
            log(f"[{side}] skip {c.title[:60]}: deleted by the coach")
            continue
        wav = work / "audio" / f"{cid}.wav"
        aj = work / "analysis" / f"{cid}.json"
        try:
            if not wav.exists():
                start = c.extra.get("start", cfg.get("start", 60))
                dur = c.extra.get("duration", cfg.get("duration", 90))
                if Path(c.audio_url).exists():
                    fetch_window(str(Path(c.audio_url).resolve()), wav, start, dur)
                else:
                    fetch_window(c.audio_url, wav, start, dur)
            if aj.exists():
                a = ClipAnalysis.load(aj)
                if a.words and a.words[0].display is None:
                    from dialect_coaching.analyze import punctuate
                    a = punctuate(a)
                    aj.write_text(a.to_json())
            else:
                a = analyze_clip(wav, cid, cfg["label"], whisper_size=whisper,
                                 source={"title": c.title, "url": c.url, "license": c.license,
                                         "why": f"{c.source}: found by '{c.why}'", "audio_url": c.audio_url})
                aj.parent.mkdir(parents=True, exist_ok=True)
                aj.write_text(a.to_json())
        except Exception as e:
            log(f"[{side}] skip {c.title[:60]}: {e}")
            continue
        if a.language is None:  # analysed before language ID existed
            a = ensure_language(a, whisper, log)
            aj.write_text(a.to_json())
        if a.language and a.language != "en":
            if samples is not None:
                a.searched_as = a.searched_as or cfg["label"]
                samples.append((a, aj))
            log(f"[{side}] skip {c.title[:60]}: not English ({a.language}); no accent analysis")
            continue
        if len(a.words) < 40:
            log(f"[{side}] skip {c.title[:60]}: only {len(a.words)} words of speech")
            continue
        retimed = False
        if a.timing == "ctc":  # aligned before letters were snapped to phones
            from dialect_coaching.analyze import snap_letters
            a = snap_letters(a)
            aj.write_text(a.to_json())
        if not (a.timing or "").startswith("ctc") and cfg.get("align", True):
            # analysed before forced alignment: exact word boundaries, then
            # re-label speakers word by word with the new times
            try:
                from dialect_coaching.analyze import realign
                a = realign(a, log=log)
                aj.write_text(a.to_json())
                retimed = True
            except Exception as e:  # noqa: BLE001
                log(f"[{side}] forced alignment unavailable ({e}); keeping Whisper timings")
        # one clip often holds several voices (interviewer, host, caller, ads):
        # label speakers, then judge and compare each speaker on their own
        from dialect_coaching.speakers import hf_token
        stale = (retimed or not a.speakers or a.diarizer is None or any("language" not in sp for sp in a.speakers)
                 or (a.diarizer == "ecapa" and hf_token() and cfg.get("diarizer", "auto") != "ecapa"))
        if cfg.get("diarize", True) and stale:
            try:
                from dialect_coaching.speakers import label_speakers
                a = label_speakers(a, profile=profile, backend=cfg.get("diarizer", "auto"))
                from dialect_coaching.analyze import punctuate
                a = punctuate(a)  # sentences also break at a change of speaker
                aj.write_text(a.to_json())
            except ImportError as e:
                log(f"[{side}] speaker separation unavailable ({e}); judging whole clip")
        if samples is not None:
            a.searched_as = a.searched_as or cfg["label"]
            samples.append((a, aj))
        from dialect_coaching.speakers import split_by_speaker
        parts = split_by_speaker(a, cfg.get("min_speaker_words", 30)) if a.speakers else [a]
        if a.speakers:
            log(f"[{side}] {c.title[:60]}: {len(a.speakers)} speaker(s): " +
                ", ".join(f"{sp['id']} {sp['seconds']:.0f}s" for sp in a.speakers))
        # A speaker only competes on accent match if they say enough to judge
        # (min_speaker_seconds or min_speaker_words_strong); otherwise the
        # recording's main speaker stands. 10-25 s of an interviewer or a comic
        # character should never outrank the interviewee.
        min_s, min_w = cfg.get("min_speaker_seconds", 30), cfg.get("min_speaker_words_strong", 100)
        secs = {sp["id"]: sp["seconds"] for sp in a.speakers}
        def spk_secs(p):
            return secs.get(p.clip_id.split(":")[-1], a.duration) if ":" in p.clip_id else a.duration
        solid = [p for p in parts if spk_secs(p) >= min_s or len(p.words) >= min_w]
        if a.speakers and not solid and parts:
            solid = [max(parts, key=spk_secs)]
            log(f"[{side}]   no speaker with {min_s}s / {min_w} words; using main speaker {solid[0].clip_id}")
        for part in solid:
            m = accent_match(part, profile) if profile else {"score": None}
            scores[part.clip_id] = m["score"]
            log(f"[{side}]   {part.clip_id} {spk_secs(part):.0f}s words={len(part.words)} match={m['score']}")
            analyses.append(part)

    keep = cfg.get("keep", 3)
    per_clip = cfg.get("speakers_per_clip", 1)  # one voice per recording unless told otherwise
    if profile:
        analyses.sort(key=lambda a: -(scores.get(a.clip_id) or 0))
        min_score = cfg.get("min_match", 0)
        analyses = [a for a in analyses if (scores.get(a.clip_id) or 0) >= min_score] or analyses
    chosen, used = [], Counter()
    for a in analyses:
        base = a.clip_id.split(":")[0]
        if used[base] < per_clip:
            chosen.append(a)
            used[base] += 1
    return chosen[:keep], scores


def run(config: dict, work: str | Path, whisper: str = "small", log=lambda *a: print(*a, flush=True),
        cached: bool = False) -> Path:
    """cached=True skips searching and reuses work/candidates_<side>.json and cached analyses."""
    work = Path(work)
    if cached:
        config = {**config, "a": {**config["a"], "_cached": True}, "b": {**config["b"], "_cached": True}}
    samples: list = []
    a, sa = gather_side("a", config["a"], work, whisper, log, samples)
    b, sb = gather_side("b", config["b"], work, whisper, log, samples)
    # samples the coach added in the library are classified alongside
    have = {x.clip_id for x, _ in samples}
    from dialect_coaching.references import reference_paths
    for aj in reference_paths(work):
        if aj.stem not in have:
            samples.append((ClipAnalysis.load(aj), aj))
    for qid in queued_sample_ids(work):
        aj = work / "analysis" / f"{qid}.json"
        if qid not in have and aj.exists():
            samples.append((ClipAnalysis.load(aj), aj))
    classify_all(samples, work, log)
    if not a or not b:
        raise RuntimeError("Not enough usable clips on one side; see the log above.")
    comp = compare(a, b, config["a"]["label"], config["b"]["label"])
    (work / "comparison.json").write_text(json.dumps(comp.to_dict(), ensure_ascii=False, indent=1))
    clips = {c.clip_id: c for c in a + b}
    data = build_report_data(comp, clips, title=config.get("title"), subtitle=config.get("subtitle", ""),
                             match_scores={**sa, **sb})
    (work / "report_data.json").write_text(json.dumps({**data, "audio": f"<{len(data['audio'])} clips>"}, ensure_ascii=False, indent=1))
    return render(data, work / "report.html")


def classify_all(samples: list, work: Path, log=print) -> dict:
    """Give every speaker in every sample their own accent label (see accents.py)
    and write work/accents.json for the library's Accents page."""
    from dialect_coaching.accents import (Classifier, accent_renames, accents_index, classify_sample, load_baselines,
                                          merge, rename_baselines, textbook_baselines)
    corrections = load_corrections(work)
    gone = deleted_samples(corrections)
    if gone:
        n0 = len(samples)
        samples[:] = [(a, aj) for a, aj in samples if a.clip_id.split(":")[0] not in gone]
        log(f"[accent] {n0 - len(samples)} sample(s) deleted by the coach left out")
    renames = accent_renames(corrections)
    for i, (a, aj) in enumerate(samples):
        if a.language is None:
            a = ensure_language(a, log=log)
            aj.write_text(a.to_json())
            samples[i] = (a, aj)
        if a.language == "en" and a.speakers and any("language" not in sp for sp in a.speakers):
            from dialect_coaching.speakers import speaker_languages
            langs = speaker_languages(a)
            for sp in a.speakers:
                sp["language"] = langs.get(sp["id"])
    stored = load_baselines(work / "baselines.json")
    # the coach's own corrections and "right" verdicts are the most trusted tags
    from dialect_coaching.accents import add_into, apply_corrections, baselines_from_tags, rename_accent
    from dialect_coaching.references import is_reference, reference_accent
    tags = []
    if corrections:
        tags += apply_corrections([a for a, _ in samples], corrections)
    if (work / "tags.json").exists():
        tags += json.loads((work / "tags.json").read_text())
    # reference samples (labelled by an accent site) are tagged speakers too
    refs = [a for a, _ in samples if is_reference(a)]
    for r in refs:
        tags.append({"sample_id": r.clip_id, "speaker": None, "accent": reference_accent(r), "reference": True})
    seen, uniq = set(), []
    for t in tags:
        t = {**t, "accent": rename_accent(t["accent"], renames)}
        key = (t["sample_id"], t.get("speaker"), t["accent"])
        if t["accent"] and key not in seen:
            seen.add(key)
            uniq.append(t)
    ref_names = {t["accent"] for t in uniq if t.get("reference")}
    # an older baseline built from the same site would leak into the check
    # (and once references exist, older site-built baselines are superseded:
    # "Received Pronunciation" next to "Received Pronunciation (RP)" split RP's score)
    stored = [b for b in stored if not ((ref_names and b.source.startswith("Speech Accent Archive"))
                                        or b.name in ref_names and b.source.startswith("Speech Accent Archive"))]
    by_id = {a.clip_id: a for a, _ in samples}
    if uniq:
        log(f"[accent] {sum(not t.get('reference') for t in uniq)} coach-tagged and "
            f"{sum(bool(t.get('reference')) for t in uniq)} reference speakers in baselines")

    def build(leave_out: str | None = None):
        import copy
        by_name = {b.name: b for b in copy.deepcopy(stored)}
        use = [t for t in uniq if t["sample_id"] != leave_out]
        for src, ts in (("tagged by the coach", [t for t in use if not t.get("reference")]),
                        ("reference recordings from accent sites", [t for t in use if t.get("reference")])):
            for tb in baselines_from_tags(ts, by_id, src):
                by_name[tb.name] = add_into(by_name[tb.name], tb) if tb.name in by_name else tb
        measured = rename_baselines(list(by_name.values()), renames)
        return measured, merge(measured, rename_baselines(textbook_baselines(), renames))

    measured, bls = build()
    pool = [a for a, _ in samples]
    clf = Classifier(bls, pool)
    for a, aj in samples:
        if is_reference(a):
            # judged against baselines without this speaker: an honest check
            _, loo = build(leave_out=a.clip_id)
            classify_sample(a, Classifier(loo, pool), min_seconds=15, min_words=40)
        else:
            classify_sample(a, clf)
        aj.write_text(a.to_json())
        for sp in a.speakers:
            acc = sp.get("accent")
            log(f"[accent] {a.clip_id}:{sp['id']} searched as {a.searched_as} -> "
                f"{acc['label'] + ' ' + str(acc['score']) + ' ' + acc['confidence'] if acc else 'too short'}")
    if refs:
        from dialect_coaching.references import check_summary
        chk = check_summary(refs)
        (work / "eval").mkdir(parents=True, exist_ok=True)
        (work / "eval" / "reference_check.json").write_text(json.dumps(chk, ensure_ascii=False, indent=1))
        log(f"[reference] check: {chk['overall']['correct']}/{chk['overall']['n']} reference speakers put back "
            "in their own accent; " + ", ".join(f"{k} {v['correct']}/{v['n']}" for k, v in chk["accents"].items()))
    # the library gets real samples only; references stay in work/eval
    idx = accents_index([a for a, _ in samples if not is_reference(a)], bls)
    (work / "accents.json").write_text(json.dumps(idx, ensure_ascii=False, indent=1))
    log(f"[accent] baselines: {len(measured)} measured, {len(bls) - len(measured)} textbook")
    return idx


def ensure_language(a: ClipAnalysis, whisper: str = "small", log=print) -> ClipAnalysis:
    """For analyses made before language ID: detect the language, and if it is
    not English re-transcribe in that language (the old forced-English
    transcript is a pseudo-translation) with no accent analysis."""
    from dialect_coaching.analyze import detect_language, load_audio
    code, prob = detect_language(load_audio(a.audio_path), whisper)
    if code != "en" and prob >= 0.5:
        log(f"[language] {a.clip_id}: {code} ({prob:.2f}); re-transcribing in {code}")
        b = analyze_clip(a.audio_path, a.clip_id, a.label, whisper_size=whisper, source=a.source)
        b.searched_as = a.searched_as
        return b
    a.language, a.language_prob = "en", round(prob, 3)
    return a


# ------------------------------------------------------------ library sync

def load_corrections(work: Path) -> dict:
    """work/corrections.json, written from the clip library:
    {"samples": {id: {...edits, deleted}}, "accents": {slug: {label, name, note,
    custom, deleted}}, "queue": [{id, url, title, accent, start, duration, state}]}."""
    p = Path(work) / "corrections.json"
    return json.loads(p.read_text()) if p.exists() else {}


def deleted_samples(corrections: dict) -> set[str]:
    from dialect_coaching.accents import deleted_samples as _d
    return _d(corrections)


def queued_sample_ids(work: Path) -> list[str]:
    p = Path(work) / "queue_results.json"
    if not p.exists():
        return []
    return [r["id"] for r in json.loads(p.read_text()) if r.get("state") == "done"]


BLOCKED_HOSTS = ("youtube.com", "youtu.be", "tiktok.com", "instagram.com", "spotify.com")


def resolve_audio_url(url: str) -> tuple[str, str]:
    """Turn what the coach pasted into a direct audio URL. Accepts a direct
    audio/video file, a web page with an <audio>/<source> or og:audio tag or a
    linked .mp3/.m4a, or a podcast RSS feed (first episode). Returns
    (audio_url, page_title)."""
    import re
    from urllib.parse import urljoin, urlparse
    import requests
    from dialect_coaching.clips import UA
    if Path(url).exists():
        return str(Path(url).resolve()), Path(url).stem
    host = urlparse(url).netloc.lower()
    if any(host == h or host.endswith("." + h) for h in BLOCKED_HOSTS):
        raise ValueError(f"{host} audio can't be downloaded (its terms forbid it); "
                         "paste a podcast, archive.org or other direct audio link instead")
    r = requests.get(url, headers=UA, timeout=30, stream=True)
    r.raise_for_status()
    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype.startswith(("audio/", "video/")) or ctype == "application/octet-stream":
        r.close()
        return r.url, Path(urlparse(r.url).path).stem
    text = r.text[:2_000_000]
    title = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
    title = re.sub(r"\s+", " ", title.group(1)).strip() if title else url
    if "xml" in ctype or text.lstrip().startswith("<?xml") or "<rss" in text[:500]:
        m = re.search(r"<enclosure[^>]+url=[\"']([^\"']+)", text)
        ep = re.search(r"<item>.*?<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", text, re.S)
        if m:
            return m.group(1).replace("&amp;", "&"), (ep.group(1).strip() if ep else title)
    for pat in (r'<meta[^>]+property=["\']og:audio(?::url)?["\'][^>]+content=["\']([^"\']+)',
                r'<(?:audio|source)[^>]+src=["\']([^"\']+)',
                r'href=["\']([^"\']+\.(?:mp3|m4a|ogg|wav|flac|opus)(?:\?[^"\']*)?)["\']'):
        m = re.search(pat, text, re.I)
        if m:
            return urljoin(r.url, m.group(1).replace("&amp;", "&")), title
    raise ValueError("no audio found on that page; paste the direct audio or podcast link")


def process_queue(work: str | Path, whisper: str = "small", log=lambda *a: print(*a, flush=True),
                  classify: bool = True) -> list[dict]:
    """Process samples the coach added in the library (corrections["queue"]):
    fetch each URL, transcribe, find its language, label speakers, punctuate,
    and save work/analysis/<id>.json; then classify every speaker. Writes
    work/queue_results.json: [{id, state: done|failed, message, sample_id,
    title, url}] for the library to copy back into its queue collection.
    Items already done (in that file or with state done) are skipped."""
    from dialect_coaching.analyze import punctuate
    work = Path(work)
    corrections = load_corrections(work)
    rp = work / "queue_results.json"
    results = {r["id"]: r for r in (json.loads(rp.read_text()) if rp.exists() else [])}
    for item in corrections.get("queue") or []:
        qid = item.get("id") or clip_id_for(item.get("url", ""))
        if item.get("state") == "done" or results.get(qid, {}).get("state") == "done":
            continue
        url = item.get("url") or item.get("audio_url")
        res = {"id": qid, "url": url, "sample_id": qid, "title": item.get("title") or ""}
        try:
            if not url:
                raise ValueError("no link given")
            audio, title = resolve_audio_url(item.get("audio_url") or url)
            res["title"] = res["title"] or title
            wav = work / "audio" / f"{qid}.wav"
            fetch_window(audio, wav, float(item.get("start", 0)), float(item.get("duration", 180)))
            label = item.get("accent") or "Unsorted"
            a = analyze_clip(wav, qid, label, whisper_size=whisper,
                             source={"title": res["title"], "url": url, "license": item.get("license", ""),
                                     "why": "added by the coach", "audio_url": audio})
            a.searched_as = item.get("accent") or None
            if not a.words:
                raise ValueError("no speech found in that stretch; try another start time")
            if a.language == "en" and len(a.words) >= 20:
                try:
                    from dialect_coaching.speakers import label_speakers
                    a = label_speakers(a)
                except ImportError as e:
                    log(f"[queue] {qid}: speaker separation unavailable ({e})")
            a = punctuate(a)
            aj = work / "analysis" / f"{qid}.json"
            aj.parent.mkdir(parents=True, exist_ok=True)
            aj.write_text(a.to_json())
            res.update(state="done", message=(f"{len(a.words)} words, {len(a.speakers)} speaker(s)"
                                              + ("" if a.language == "en" else f", in {a.language}: accent not classified")))
        except Exception as e:  # report every failure back to the library
            res.update(state="failed", message=str(e)[:300])
        log(f"[queue] {qid}: {res['state']} {res['message']}")
        results[qid] = res
        rp.write_text(json.dumps(list(results.values()), ensure_ascii=False, indent=1))
    if classify:
        samples = all_samples(work)
        classify_all(samples, work, log)
    rp.write_text(json.dumps(list(results.values()), ensure_ascii=False, indent=1))
    return list(results.values())


def all_samples(work: Path) -> list[tuple[ClipAnalysis, Path]]:
    """Library samples (work/analysis) plus reference recordings (work/eval/references)."""
    from dialect_coaching.references import reference_paths
    work = Path(work)
    refs = reference_paths(work)
    return [(ClipAnalysis.load(p), p) for p in sorted((work / "analysis").glob("*.json")) + refs]
