"""MCP server: exposes the pipeline to Claude as tools.

Run:  dialect-coaching-mcp            (stdio)
Add to Claude Code:  claude mcp add dialect-coaching -- dialect-coaching-mcp

Tools mirror the four goals; files are kept under DIALECT_WORK (default
~/dialect-coaching-work) so Claude can pass paths between calls.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict
from pathlib import Path

try:
    from mcp.server.mcpserver import MCPServer as _Server  # mcp >= 2
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server

from dialect_coaching import audio as AU
from dialect_coaching.analyze import ClipAnalysis, analyze_clip as _analyze
from dialect_coaching.clips import fetch_window, find_candidates
from dialect_coaching.compare import accent_match, compare
from dialect_coaching.pipeline import clip_id_for, load_profile, run
from dialect_coaching.report import build_report_data, render

WORK = Path(os.environ.get("DIALECT_WORK", Path.home() / "dialect-coaching-work"))
mcp = _Server("dialect-coaching")


@mcp.tool()
def find_clips(place: str = "", extra_terms: list[str] | None = None,
               sources: list[str] | None = None, per_query: int = 5) -> list[dict]:
    """Search oral histories, radio, podcasts and Commons for speakers from a place.
    sources: any of archive, loc, podcast, commons. Returns candidates with audio_url."""
    return [asdict(c) for c in find_candidates(place, sources, extra_terms, per_query)]


@mcp.tool()
def fetch_clip(audio_url: str, start: float = 60, duration: float = 90) -> str:
    """Download a window of a remote (or local) audio file as 16 kHz WAV. Returns the path."""
    dest = WORK / "audio" / f"{clip_id_for(audio_url)}.wav"
    return str(fetch_window(audio_url, dest, start, duration))


@mcp.tool()
def analyze_clip(path: str, label: str, title: str = "", url: str = "", license: str = "",
                 profile: str = "") -> dict:
    """Transcribe a clip and record what was heard per word and lexical set.
    profile (e.g. 'Philadelphia', 'Received Pronunciation') adds an accent-match score."""
    cid = Path(path).stem
    a = _analyze(path, cid, label, source={"title": title, "url": url, "license": license})
    out = WORK / "analysis" / f"{cid}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(a.to_json())
    p = load_profile(profile) if profile else None
    return {"analysis_path": str(out), "words": len(a.words), "text": a.text[:600],
            "accent_match": accent_match(a, p) if p else None}


@mcp.tool()
def label_speakers(analysis_path: str, profile: str = "") -> dict:
    """Separate the speakers in an analysed clip (interviewer, host, guest...). Labels every word
    S1, S2... in place and returns each speaker's seconds, words, accent match and a sample span.
    Compare per speaker with split_speakers, not whole clips."""
    from dialect_coaching.speakers import label_speakers as _label
    a = _label(ClipAnalysis.load(analysis_path), profile=load_profile(profile) if profile else None)
    Path(analysis_path).write_text(a.to_json())
    return {"analysis_path": analysis_path, "speakers": a.speakers}


@mcp.tool()
def split_speakers(analysis_path: str, min_words: int = 30) -> list[str]:
    """Write one analysis per speaker (clip_id '<id>:S1') and return their paths, for compare_accents."""
    from dialect_coaching.speakers import split_by_speaker
    out = []
    for part in split_by_speaker(ClipAnalysis.load(analysis_path), min_words):
        p = WORK / "analysis" / f"{part.clip_id.replace(':', '_')}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(part.to_json())
        out.append(str(p))
    return out


@mcp.tool()
def compare_accents(analyses_a: list[str], analyses_b: list[str], label_a: str, label_b: str,
                    report_title: str = "", report_path: str = "") -> dict:
    """Build the IPA translation map between two sets of analysed clips (or two single clips),
    and write the HTML report with audio snippets and espeak playback."""
    ca = [ClipAnalysis.load(p) for p in analyses_a]
    cb = [ClipAnalysis.load(p) for p in analyses_b]
    comp = compare(ca, cb, label_a, label_b)
    data = build_report_data(comp, {c.clip_id: c for c in ca + cb}, title=report_title or None)
    out = render(data, report_path or WORK / "reports" / f"{label_a}_to_{label_b}.html".replace(" ", "_"))
    rows = [{"sound": r.label, "a": r.a.dominant if r.a else None, "b": r.b.dominant if r.b else None,
             "differs": r.differs, "confidence": r.confidence} for r in comp.rows]
    return {"report_path": str(out), "map": rows}


@mcp.tool()
def speak_ipa(ipa: str, voice: str = "en-us") -> dict:
    """Speak an IPA string with espeak-ng. Returns a WAV path and the espeak phonemes used."""
    uri, mnem = AU.speak_ipa(ipa, voice)
    import base64
    f = Path(tempfile.mkdtemp()) / "ipa.mp3"
    f.write_bytes(base64.b64decode(uri.split(",", 1)[1]))
    return {"path": str(f), "espeak_phonemes": mnem}


@mcp.tool()
def run_trial(config_path: str, work_dir: str = "") -> str:
    """Run find -> analyse -> compare -> report from a trial config JSON. Returns the report path."""
    cfg = json.loads(Path(config_path).read_text())
    return str(run(cfg, work_dir or WORK / Path(config_path).stem))


@mcp.tool()
def process_queue(work_dir: str, whisper: str = "small") -> list[dict]:
    """Fetch, transcribe, label speakers and classify the samples queued in
    work_dir/corrections.json (from the clip library). Returns per-item
    {id, state: done|failed, message}, also saved to work_dir/queue_results.json."""
    from dialect_coaching.pipeline import process_queue as _pq
    return _pq(work_dir, whisper, log=lambda *a: None)


@mcp.tool()
def synth_accents(work_dir: str, accents: list[str] | None = None, words: list[str] | None = None,
                  sentences: bool = False, limit: int = 0) -> dict:
    """Say words or sentences in each accent with the computer voice. With no
    accents, renders work_dir/synth_requests.json (from the library build).
    Writes work_dir/synth/<key>.mp3 and synth/index.json."""
    from pathlib import Path
    from dialect_coaching.synth import build, make_requests
    reqs = make_requests(Path(work_dir), accents, words, sentences, limit) if accents else None
    idx = build(work_dir, reqs, log=lambda *a: None)
    return {"accents": idx["_accents"], "rendered": len(idx) - 1}


def main():
    mcp.run()


if __name__ == "__main__":
    main()
