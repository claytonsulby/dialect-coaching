"""Build the self-contained HTML accent report (goal 3) with embedded audio
snippets from the clips and espeak-ng playback of each change (goal 4).

The page is templates/accent_report.html, filled with one JSON blob. Any
other tool (or Claude, via the accent-report skill) can fill the same
template with the schema documented in skills/accent-report/SKILL.md.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from dialect_coaching import audio as AU
from dialect_coaching.analyze import ClipAnalysis
from dialect_coaching.compare import Comparison

TEMPLATE = Path(__file__).parent / "templates" / "accent_report.html"

DEFAULT_NOTES = [
    "Words and timings come from Whisper speech recognition. The IPA is what the wav2vec2 phoneme model "
    "(facebook/wav2vec2-lv-60-espeak-cv-ft) heard in the audio, not dictionary pronunciation, so it captures the accent but also makes mistakes, "
    "especially on fast or noisy speech and on vowels it was never trained to distinguish.",
    "Words are filed into Wells lexical sets by comparing espeak-ng's General American and RP dictionary pronunciations. "
    "Only stressed vowels are counted. Each side's IPA is its most common realisation; the bar shows how consistent it was.",
    "Confidence: high means at least 6 tokens on each side and a majority realisation on both; medium means at least 2; low means fewer. "
    "Treat low rows as leads to listen for, not findings.",
    "Synthetic playback uses espeak-ng from IPA, with only the one sound swapped in the keyword. It is robotic by design and cannot "
    "render every accent vowel exactly; multi-part vowels are spelled as glides.",
]


def render(data: dict, out: str | Path) -> Path:
    html = TEMPLATE.read_text()
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = html.replace("__TITLE__", data["title"].replace("<", "")).replace("__DATA__", blob)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html)
    return out


def build_report_data(comp: Comparison, clips: dict[str, ClipAnalysis], title: str | None = None,
                      subtitle: str = "", match_scores: dict[str, float] | None = None,
                      synth_voice: str = "en-us", notes: list[str] | None = None) -> dict:
    audio: list[str] = []

    def add(uri: str) -> int:
        audio.append(uri)
        return len(audio) - 1

    def side_dict(side):
        if side is None:
            return None
        exs = []
        for ex in side.examples:
            clip = clips[ex.clip_id]
            idx = add(AU.snippet(clip.audio_path, ex.start, ex.end))
            exs.append({"word": ex.word, "heard": ex.heard, "word_ipa": ex.word_ipa, "audio": idx,
                        "clip_id": ex.clip_id, "start": ex.start, "end": ex.end})
        return {"dominant": side.dominant, "share": side.share, "n": side.n,
                "variants": side.variants, "examples": exs}

    rows = []
    for r in comp.rows:
        row = {"kind": r.kind, "key": r.key, "label": r.label, "keywords": r.keywords,
               "reference": r.reference, "differs": r.differs, "confidence": r.confidence,
               "a": side_dict(r.a), "b": side_dict(r.b), "synth": None}
        if r.differs:
            word = r.keywords.split(",")[0].strip()
            from dialect_coaching.phones import reference_ipa
            ref = reference_ipa([word], "en-us").get(word, "")
            a_ipa = AU.substitute(ref, r.reference, r.a.dominant)
            b_ipa = AU.substitute(ref, r.reference, r.b.dominant)
            try:
                a_uri, _ = AU.speak_ipa(a_ipa, synth_voice)
                b_uri, _ = AU.speak_ipa(b_ipa, synth_voice)
                row["synth"] = {"word": word, "a_ipa": a_ipa, "b_ipa": b_ipa,
                                "a_audio": add(a_uri), "b_audio": add(b_uri)}
            except Exception:  # espeak missing or bad input: report still renders
                pass
        rows.append(row)

    clip_meta = []
    for side, metas in (("a", comp.clips_a), ("b", comp.clips_b)):
        for m in metas:
            src = m.get("source") or {}
            clip_meta.append({"side": side, "label": m["label"], "title": src.get("title"),
                              "url": src.get("url"), "license": src.get("license"), "why": src.get("why"),
                              "duration": m["duration"], "words": m["words"],
                              "match": (match_scores or {}).get(m["clip_id"])})

    vowels = [r for r in rows if r["kind"] == "vowel" and r["a"] and r["b"]]
    feats = [r for r in rows if r["kind"] == "feature" and r["a"] and r["b"]]
    summary = {
        "sets_compared": len(vowels), "sets_changed": sum(r["differs"] for r in vowels),
        "features_compared": len(feats), "features_changed": sum(r["differs"] for r in feats),
        "minutes_a": sum(m["duration"] for m in comp.clips_a) / 60,
        "minutes_b": sum(m["duration"] for m in comp.clips_b) / 60,
    }
    return {
        "title": title or f"{comp.label_a} to {comp.label_b}",
        "subtitle": subtitle, "label_a": comp.label_a, "label_b": comp.label_b,
        "generated": dt.date.today().isoformat(), "summary": summary, "clips": clip_meta,
        "rows": rows, "audio": audio, "notes": notes or DEFAULT_NOTES,
    }


def render_viewer(out: str | Path, title: str = "Accent report viewer") -> Path:
    """The template with no data: an empty viewer that opens any report_data.json
    dropped or pasted into it. Publish it once and reuse it for every report."""
    html = TEMPLATE.read_text().replace("__TITLE__", title)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html)
    return out
