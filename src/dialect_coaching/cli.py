from collections import Counter
from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

from dialect_coaching.transcriber import transcribe_aligned, format_aligned

app = typer.Typer(
    name="dialect-coaching",
    help="Accent-aware phonetic transcription from audio.",
)
console = Console()


@app.command()
def transcribe(
    audio_file: Annotated[Path, typer.Argument(help="Path to audio file (wav, mp3, flac)")],
    whisper_model: Annotated[str, typer.Option("--model", "-m", help="Whisper model size: tiny, base, small, medium, large")] = "base",
    output: Annotated[Optional[Path], typer.Option("--output", "-o", help="Write output to file")] = None,
):
    """Transcribe audio to text + standard IPA + actual IPA with accent mapping."""
    if not audio_file.exists():
        console.print(f"[red]Error:[/red] File not found: {audio_file}")
        raise typer.Exit(1)

    console.print(f"[dim]Processing:[/dim] {audio_file.name}")

    def status(msg):
        console.print(f"[dim]{msg}[/dim]")

    segments = transcribe_aligned(audio_file, whisper_size=whisper_model, on_status=status)
    text_output = format_aligned(segments)

    console.print()
    for seg in segments:
        console.print(f"[bold]{seg.text}[/bold]")
        console.print(f"[blue]  Standard: /{seg.expected_phonemes}/[/blue]")
        console.print(f"[green]  Heard:    /{seg.actual_phonemes}/[/green]")
        if seg.accent_map:
            for m in seg.accent_map:
                changes = ", ".join(f"{c.expected}→{c.actual}" for c in m.changes)
                console.print(f"[yellow]    {m.word}: /{m.expected}/ → /{m.actual}/  [{changes}][/yellow]")
        console.print()

    phone_counts: Counter[tuple[str, str]] = Counter()
    for seg in segments:
        for m in seg.accent_map:
            for c in m.changes:
                phone_counts[(c.expected, c.actual)] += 1

    if phone_counts:
        console.print("[bold]" + "=" * 40 + "[/bold]")
        console.print("[bold]ACCENT SUMMARY[/bold]")
        console.print("[bold]" + "=" * 40 + "[/bold]")
        for (exp, act), count in phone_counts.most_common():
            if count >= 2:
                console.print(f"  [yellow]/{exp}/ → /{act}/[/yellow]  ({count}×)")
        console.print()

    if output:
        output.write_text(text_output)
        console.print(f"[dim]Written to:[/dim] {output}")


@app.command("find-clips")
def find_clips_cmd(
    place: Annotated[str, typer.Argument(help="Place to search for, e.g. 'South Philadelphia'")],
    out: Annotated[Path, typer.Option("--out", "-o")] = Path("candidates.json"),
    terms: Annotated[Optional[list[str]], typer.Option("--term", "-t", help="Extra search phrases")] = None,
):
    """Goal 1: search oral history, radio and podcast sources for speakers from a place."""
    from dialect_coaching.clips import find_candidates, save_candidates
    cands = find_candidates(place, extra_terms=terms)
    save_candidates(cands, out)
    for c in cands:
        console.print(f"[bold]{c.source}[/bold] {c.title[:80]}  [dim]{c.url}[/dim]")
    console.print(f"[dim]{len(cands)} candidates written to {out}[/dim]")


@app.command()
def analyze(
    audio_file: Annotated[Path, typer.Argument()],
    label: Annotated[str, typer.Option("--label", "-l")] = "clip",
    out: Annotated[Optional[Path], typer.Option("--out", "-o")] = None,
    whisper_model: Annotated[str, typer.Option("--model", "-m")] = "small",
):
    """Analyse one clip: words, timings, reference IPA, heard IPA, lexical-set slots."""
    from dialect_coaching.analyze import analyze_clip
    a = analyze_clip(audio_file, audio_file.stem, label, whisper_size=whisper_model)
    (out or audio_file.with_suffix(".analysis.json")).write_text(a.to_json())
    console.print(f"{len(a.words)} words analysed")


@app.command("compare")
def compare_cmd(
    a: Annotated[list[Path], typer.Option("--a", help="Analysis JSON(s) for accent A")],
    b: Annotated[list[Path], typer.Option("--b", help="Analysis JSON(s) for accent B")],
    label_a: Annotated[str, typer.Option()] = "Accent A",
    label_b: Annotated[str, typer.Option()] = "Accent B",
    report: Annotated[Path, typer.Option("--report", "-r")] = Path("report.html"),
):
    """Goals 2-4: IPA translation map between two accents or two clips, plus the HTML report."""
    from dialect_coaching.analyze import ClipAnalysis
    from dialect_coaching.compare import compare
    from dialect_coaching.report import build_report_data, render
    ca = [ClipAnalysis.load(p) for p in a]
    cb = [ClipAnalysis.load(p) for p in b]
    comp = compare(ca, cb, label_a, label_b)
    for r in comp.rows:
        if r.differs:
            console.print(f"  {r.label:<22} [{r.a.dominant}] -> [{r.b.dominant}]  ({r.confidence})")
    data = build_report_data(comp, {c.clip_id: c for c in ca + cb})
    console.print(f"Report: {render(data, report)}")


@app.command()
def trial(
    config: Annotated[Path, typer.Argument(help="Trial config JSON, e.g. trials/rp_to_philadelphia.json")],
    work: Annotated[Path, typer.Option("--work", "-w")] = Path("data/trial"),
    whisper_model: Annotated[str, typer.Option("--model", "-m")] = "small",
    cached: Annotated[bool, typer.Option("--cached", help="Reuse the last search and analyses; no new search")] = False,
):
    """Run all four goals end to end from a config file."""
    import json as _json
    from dialect_coaching.pipeline import run
    out = run(_json.loads(config.read_text()), work, whisper=whisper_model, cached=cached, log=lambda m: console.print(f"[dim]{m}[/dim]"))
    console.print(f"[bold green]Report written:[/bold green] {out}")


@app.command()
def library(
    work: Annotated[Path, typer.Argument(help="Work directory of a trial run (has analysis/ and audio/)")],
    out: Annotated[Path, typer.Option("--out", "-o", help="Folder to write the clip library page into")] = Path("data/library"),
    config: Annotated[Optional[Path], typer.Option("--config", "-c", help="The trial config, for accent profiles and the hand-drop list")] = None,
    title: Annotated[Optional[str], typer.Option("--title")] = None,
):
    """Goal 1: build the clip library page (index.html + library.json + audio/) from analysed clips."""
    import json as _json
    from dialect_coaching.library import build
    cfg = _json.loads(config.read_text()) if config else None
    out = build(work, out, cfg, title=title)
    console.print(f"[bold green]Clip library written:[/bold green] {out} (keep it out of git: the audio is third-party)")


@app.command()
def baseline(
    name: Annotated[str, typer.Option("--name", help="Accent name, ideally a seed profile name, e.g. 'Received Pronunciation'")],
    work: Annotated[Path, typer.Option("--work", "-w")] = Path("data/trial"),
    saa_birthplace: Annotated[Optional[str], typer.Option("--saa-birthplace", help="Regex on Speech Accent Archive birthplace")] = None,
    tags: Annotated[Optional[Path], typer.Option("--tags", help="JSON [{sample_id, speaker, accent}] of confirmed speakers")] = None,
    limit: Annotated[int, typer.Option()] = 8,
):
    """Build a measured accent baseline from trusted, tagged speech and add it to work/baselines.json."""
    import json as _json
    from dialect_coaching.accents import (baseline_from_speech_accent_archive, baselines_from_tags,
                                          load_baselines, save_baselines)
    from dialect_coaching.analyze import ClipAnalysis
    path = work / "baselines.json"
    have = {b.name: b for b in load_baselines(path)}
    new = []
    if saa_birthplace:
        new.append(baseline_from_speech_accent_archive(name, saa_birthplace, work, limit,
                                                       log=lambda m: console.print(f"[dim]{m}[/dim]")))
    if tags:
        an = {p.stem: ClipAnalysis.load(p) for p in (work / "analysis").glob("*.json")}
        t = [x for x in _json.loads(tags.read_text()) if x.get("accent") == name or not name]
        new += baselines_from_tags(t, an, f"tagged by the coach ({tags.name})")
    for b in new:
        have[b.name] = b
        console.print(f"{b.name}: {b.speakers} speakers, {b.tokens} sounds ({b.source})")
    save_baselines(list(have.values()), path)


@app.command()
def classify(
    work: Annotated[Path, typer.Option("--work", "-w")] = Path("data/trial"),
):
    """Label every speaker in work/analysis with their own accent; writes work/accents.json."""
    from dialect_coaching.analyze import ClipAnalysis
    from dialect_coaching.pipeline import classify_all
    from dialect_coaching.pipeline import all_samples
    samples = all_samples(work)
    classify_all(samples, work, log=lambda m: console.print(f"[dim]{m}[/dim]"))


@app.command("process-queue")
def process_queue_cmd(
    work: Annotated[Path, typer.Option("--work", "-w")] = Path("data/trial"),
    whisper: Annotated[str, typer.Option("--whisper")] = "small",
):
    """Fetch and analyse the samples the coach added in the clip library
    (corrections.json "queue"); writes work/queue_results.json."""
    from dialect_coaching.pipeline import process_queue
    res = process_queue(work, whisper, log=lambda m: console.print(f"[dim]{m}[/dim]"))
    for r in res:
        console.print(f"{r['state']:7} {r['id']}  {r['message']}")


@app.command()
def synth(
    work: Annotated[Path, typer.Option("--work", "-w")] = Path("data/trial"),
    accent: Annotated[list[str], typer.Option("--accent", "-a", help="Ad hoc: accent label; repeat for each")] = [],
    word: Annotated[list[str], typer.Option("--word", help="Ad hoc: only these words")] = [],
    sentences: Annotated[bool, typer.Option("--sentences")] = False,
    limit: Annotated[int, typer.Option("--limit")] = 0,
):
    """Say each requested word or sentence in its accent with the computer voice.
    Reads work/synth_requests.json (from the library build), or builds requests
    from --accent; writes work/synth/<key>.mp3 and work/synth/index.json."""
    from dialect_coaching.synth import build, make_requests
    reqs = make_requests(work, accent, word or None, sentences, limit) if accent else None
    build(work, reqs, log=lambda m: console.print(f"[dim]{m}[/dim]"))


@app.command()
def realign(
    work: Annotated[Path, typer.Option("--work", "-w")] = Path("data/trial"),
    force: Annotated[bool, typer.Option("--force")] = False,
):
    """Give every analysis in work/analysis exact word boundaries (forced
    alignment) and re-read each word's sounds. Re-label speakers afterwards
    (trial --cached does both)."""
    from dialect_coaching.analyze import ClipAnalysis
    from dialect_coaching.analyze import realign as _realign
    for p in sorted((work / "analysis").glob("*.json")):
        if ":" in p.stem:
            continue
        a = ClipAnalysis.load(p)
        if a.timing == "ctc" and not force:
            from dialect_coaching.analyze import snap_letters
            p.write_text(snap_letters(a).to_json())  # cheap: letters onto phone boundaries
            continue
        if a.timing == "ctc+snap" and not force:
            continue
        a = _realign(a, log=lambda m: console.print(f"[dim]{m}[/dim]"))
        p.write_text(a.to_json())


@app.command()
def references(
    work: Annotated[Path, typer.Option("--work", "-w")] = Path("data/trial"),
    sets: Annotated[Path, typer.Option("--sets")] = Path("trials/references.json"),
    whisper: Annotated[str, typer.Option("--whisper")] = "small",
):
    """Add labelled reference recordings from accent sites (Speech Accent
    Archive) as samples, then reclassify and write work/eval/reference_check.json:
    how often the classifier puts each reference speaker back in its own accent."""
    import json as _json
    from dialect_coaching.analyze import ClipAnalysis
    from dialect_coaching.pipeline import classify_all
    from dialect_coaching.references import fetch_references
    log = lambda m: console.print(f"[dim]{m}[/dim]")  # noqa: E731
    fetch_references(work, _json.loads(sets.read_text()), whisper, log)
    from dialect_coaching.pipeline import all_samples
    samples = [(a, p) for a, p in all_samples(work) if ":" not in p.stem]
    classify_all(samples, work, log)
    chk = work / "eval" / "reference_check.json"
    if chk.exists():
        d = _json.loads(chk.read_text())
        for k, v in d["accents"].items():
            console.print(f"{k}: {v['correct']}/{v['n']} right, {v['unclassified']} unclassified, confused with {v['confused_with']}")


if __name__ == "__main__":
    app()
