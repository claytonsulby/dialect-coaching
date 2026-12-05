"""Build the self-contained HTML accent report (goal 3) with embedded audio
snippets from the clips and natural-voice IPA playback of each change (goal 4).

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
    "Words and timings come from Whisper speech recognition. The IPA is what the computer's listening model "
    "(wav2vec2, facebook/wav2vec2-lv-60-espeak-cv-ft) heard in the audio, not dictionary pronunciation, so it captures the accent but also "
    "makes mistakes, especially on fast or noisy speech and on vowels it was never trained to tell apart (it hears Philadelphia's fronted "
    "GOAT and MOUTH vowels as American ones).",
    "Words are sorted into groups that share a vowel, each named after one of its words (Wells lexical sets: BATH, GOAT, and so on), by "
    "comparing American and British dictionary pronunciations. Only stressed vowels count. Each side shows the sound heard most often; "
    "the bar shows how consistent it was.",
    "How sure: Solid means at least 6 examples on each side with one sound heard most of the time on both; Fair means at least 2; "
    "Thin means fewer, so listen before trusting it.",
    "Synthetic playback speaks IPA with Kokoro, a free natural-sounding neural voice (British voice for a British accent, American "
    "otherwise), falling back to espeak-ng if Kokoro is not installed. It says the keyword with only the one sound swapped, the same "
    "word in a short phrase, and each example word as the phoneme model heard it. Kokoro only knows standard English sounds, so a "
    "vowel outside them (for example Philadelphia [ɛʊ]) is spelled as a glide between its parts.",
    "Rows with low confidence get no change card or synthetic audio: the model may have misheard them. They are listed as sounds to listen for.",
]


def render(data: dict, out: str | Path) -> Path:
    from dialect_coaching.library import inline_ui
    html = inline_ui(TEMPLATE.read_text())
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = html.replace("__TITLE__", data["title"].replace("<", "")).replace("__DATA__", blob)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html)
    return out


def sentence_bounds(clip: ClipAnalysis, start: float, end: float, max_gap: float = 0.6,
                    max_len: float = 10.0) -> tuple[float, float, str]:
    """The stretch of speech around a word: extend left and right while the
    pause between words is under max_gap, up to max_len seconds."""
    ws = clip.words
    k0 = next((k for k, w in enumerate(ws) if w.start <= start + 0.01 and w.end >= end - 0.01), None)
    if k0 is not None and ws[k0].sentence is not None:
        same = [w for w in ws if w.sentence == ws[k0].sentence]
        if same and same[-1].end - same[0].start <= max_len * 1.5:
            return same[0].start, same[-1].end, " ".join((w.display or w.word) for w in same)
    i = next((k for k, w in enumerate(ws) if w.start <= start + 0.01 and w.end >= end - 0.01),
             min(range(len(ws)), key=lambda k: abs(ws[k].start - start)) if ws else 0)
    lo = hi = i
    while lo > 0 and ws[lo].start - ws[lo - 1].end < max_gap and ws[hi].end - ws[lo - 1].start < max_len:
        lo -= 1
    while hi + 1 < len(ws) and ws[hi + 1].start - ws[hi].end < max_gap and ws[hi + 1].end - ws[lo].start < max_len:
        hi += 1
    return ws[lo].start, ws[hi].end, " ".join((w.display or w.word) for w in ws[lo:hi + 1])


def build_report_data(comp: Comparison, clips: dict[str, ClipAnalysis], title: str | None = None,
                      subtitle: str = "", match_scores: dict[str, float] | None = None,
                      notes: list[str] | None = None, word_pad: float = 0.5) -> dict:
    from dialect_coaching import tts
    from dialect_coaching.phones import reference_ipa

    audio: list[str] = []
    seen: dict[tuple, int] = {}
    engines_used: set[str] = set()
    accent = {"a": tts.accent_of(comp.label_a), "b": tts.accent_of(comp.label_b)}

    def add(key: tuple, make) -> int | None:
        if key in seen:
            return seen[key]
        try:
            uri = make()
        except Exception as e:  # a missing engine or bad cut should not sink the report
            print(f"[report] audio skipped {key}: {e}")
            return None
        audio.append(uri)
        seen[key] = len(audio) - 1
        return seen[key]

    def voice(ipa: str, side: str) -> int | None:
        def make():
            uri, engine, _ = tts.speak(ipa, accent[side])
            engines_used.add(engine)
            return uri
        return add(("tts", ipa, accent[side]), make)

    def side_dict(s, side: str, full: bool, target: str = ""):
        if s is None:
            return None
        exs = []
        for ex in s.examples[: (3 if full else 1)]:
            clip = clips[ex.clip_id]
            e = {"word": ex.word, "heard": ex.heard, "word_ipa": ex.word_ipa, "clip_id": ex.clip_id,
                 "start": ex.start, "end": ex.end,
                 "audio": add(("cut", ex.clip_id, ex.start, ex.end),
                              lambda: AU.snippet(clip.audio_path, ex.start, ex.end, pad=word_pad))}
            # every example, table rows included, gets the whole sentence too
            s0, s1, text = sentence_bounds(clip, ex.start, ex.end)
            e["sentence"] = text
            e["sentence_audio"] = add(("cut", ex.clip_id, s0, s1),
                                      lambda: AU.snippet(clip.audio_path, s0, s1, pad=0.25))
            if full:
                # say the full word in this accent with the heard sound, never the raw (often partial) phones
                v_ipa = AU.accent_word(ex.word, target, ex.heard, accent[side])
                e["voice_ipa"] = v_ipa
                e["voice_audio"] = voice(v_ipa, side) if v_ipa else None
            exs.append(e)
        return {"dominant": s.dominant, "share": s.share, "n": s.n, "variants": s.variants, "examples": exs}

    rows = []
    for r in comp.rows:
        strong = r.differs and r.confidence != "low"
        row = {"kind": r.kind, "key": r.key, "label": r.label, "keywords": r.keywords,
               "reference": r.reference, "differs": r.differs, "confidence": r.confidence,
               "a": side_dict(r.a, "a", strong, r.reference), "b": side_dict(r.b, "b", strong, r.reference),
               "synth": None}
        if strong:
            word = r.keywords.split(",")[0].strip()
            a_ipa = AU.accent_word(word, r.reference, r.a.dominant, accent["a"])
            b_ipa = AU.accent_word(word, r.reference, r.b.dominant, accent["b"])
            row["synth"] = {"word": word, "a_ipa": a_ipa, "b_ipa": b_ipa,
                            "a_audio": voice(a_ipa, "a"), "b_audio": voice(b_ipa, "b"),
                            "a_phrase": voice(tts.in_phrase(a_ipa, accent["a"]), "a"),
                            "b_phrase": voice(tts.in_phrase(b_ipa, accent["b"]), "b")}
        rows.append(row)

    clip_meta = []
    for side, metas in (("a", comp.clips_a), ("b", comp.clips_b)):
        for m in metas:
            src = m.get("source") or {}
            clip_meta.append({"id": m["clip_id"], "side": side, "label": m["label"], "title": src.get("title"),
                              "url": src.get("url"), "license": src.get("license"), "why": src.get("why"),
                              "speaker": src.get("speaker_note"),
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
        "voice_engine": ", ".join(sorted(engines_used)) or None,
    }


def render_viewer(out: str | Path, title: str = "Accent report viewer") -> Path:
    """The template with no data: an empty viewer that opens any report_data.json
    dropped or pasted into it. Publish it once and reuse it for every report."""
    from dialect_coaching.library import inline_ui
    html = inline_ui(TEMPLATE.read_text()).replace("__TITLE__", title)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html)
    return out
