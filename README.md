# dialect-coaching

Accent-aware phonetic transcription from audio. Produces IPA output based on how speech **actually sounds** — not dictionary pronunciation.

"car keys" in British English → `k ɑː k iː` (non-rhotic, no R)  
"car keys" in American English → `k ɑː r k iː` (rhotic, with R)

Uses Facebook's wav2vec2 model fine-tuned for phoneme recognition directly from audio waveforms.

## Requirements

- Python 3.11–3.12
- espeak-ng (for the phonemizer tokenizer backend)

```bash
brew install espeak-ng  # macOS
# apt install espeak-ng  # Linux
```

## Install

```bash
uv venv --python 3.11
uv pip install -e "."
```

## Usage

```bash
# Transcribe one recording (standard vs heard IPA)
dialect-coaching transcribe recording.wav

# Goal 1: find speakers from a place in oral histories, radio and podcasts
dialect-coaching find-clips "South Philadelphia" -o candidates.json

# Analyse a clip, then compare two accents (or two clips)
dialect-coaching analyze clip_a.wav -l "RP"
dialect-coaching analyze clip_b.wav -l "Philadelphian"
dialect-coaching compare --a clip_a.analysis.json --b clip_b.analysis.json \
  --label-a "RP" --label-b "Philadelphian" -r report.html

# All four goals end to end from a config
dialect-coaching trial trials/rp_to_philadelphia.json -w data/trial
```

The report (goals 3 and 4) is one self-contained HTML page: a vowel chart with
an arrow per changed lexical set, the IPA translation map, a card per change
with real audio snippets, and espeak-ng playback of each sound swapped into a
keyword. Template: `src/dialect_coaching/templates/accent_report.html`.

## Claude integration

- MCP server: `dialect-coaching-mcp` (tools `find_clips`, `fetch_clip`,
  `analyze_clip`, `compare_accents`, `speak_ipa`, `run_trial`).
  Add it with `claude mcp add dialect-coaching -- dialect-coaching-mcp`.
- Skills: `skills/accent-comparison` (the coaching workflow) and
  `skills/accent-report` (the report page and its data schema).
- Offline check without models: `python tests/test_offline_pipeline.py`.

## How it works

The app uses `facebook/wav2vec2-lv-60-espeak-cv-ft`, a wav2vec2 model fine-tuned on phoneme recognition. Unlike text-to-IPA tools (which look up dictionary pronunciations), this model listens to the actual audio waveform and outputs the phones it detects — capturing accent, dialect, and speaker-specific pronunciation.
