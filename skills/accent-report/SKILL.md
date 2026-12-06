---
name: accent-report
description: Build or update a dialect coach's accent report page (vowel-chart arrows, IPA translation map, change cards with audio) from comparison data, and publish it as an artifact.
---

# Accent report

The report is one self-contained HTML page: a vowel chart with an arrow per
changed lexical set, an IPA translation map table, a card per change with real
audio snippets and espeak-ng playback, and a sources section. The template is
`src/dialect_coaching/templates/accent_report.html` in the dialect-coaching
repo. Do not hand-write a new page: fill the template.

## Making one

1. Get comparison data. Prefer the dialect-coaching MCP server's
   `compare_accents` tool (it writes the report and returns `report_path`), or
   run `dialect-coaching compare --a A.json --b B.json --label-a ... --label-b ... -r report.html`,
   or `dialect-coaching trial trials/<name>.json` for a full run.
2. If you only have a hand-made map (no audio), build the JSON below yourself
   and call `dialect_coaching.report.render(data, out_path)`. Leave `audio` empty
   and `examples[].audio` null; buttons hide themselves.
3. Publish the HTML file as an artifact (publish from file; title such as
   "RP to Philadelphian", icon "chart"). It is private until the person shares it.
4. Before handing it to the coach, read the table: say which rows are low
   confidence and which IPA looks implausible, in one or two lines.

## Data schema (the JSON inside `<script id="report-data">`)

```
title, subtitle, label_a, label_b, generated (YYYY-MM-DD)
summary: {sets_compared, sets_changed, features_compared, features_changed, minutes_a, minutes_b}
clips: [{side: "a"|"b", label, title, url, license, why, duration, words, match (0..1|null)}]
rows: [{kind: "vowel"|"feature", key, label, keywords, reference, differs, confidence: "high"|"medium"|"low",
        a|b: {dominant, share (0..1), n, variants: [[ipa, count]],
              examples: [{word, heard, word_ipa, audio (padded word), clip_id, start, end,
                          sentence, sentence_audio, voice_audio (computer voice of the heard word)}]},
        synth: {word, a_ipa, b_ipa, a_audio, b_audio, a_phrase, b_phrase} | null}]   // all *_audio are indexes into audio, or null
voice_engine: "kokoro" | "azure" | "espeak"
audio: ["data:audio/mpeg;base64,...", ...]   // shared by index
notes: ["method and caveat paragraphs"]
```

Vowel rows use Wells lexical set names (FLEECE ... CURE) as `key` and `label`.
Feature keys: R_AFTER_VOWEL, T_BETWEEN_VOWELS, FINAL_T, ING, L_AFTER_VOWEL, TH.
`∅` means the sound was dropped.

## Voices and wording

- Computer voice: Kokoro (free, local, `pip install -e ".[voice]"`), British
  voice for British accents and American otherwise; espeak-ng fallback; Azure
  only if AZURE_SPEECH_KEY/REGION are set (ask before creating an account).
- Low-confidence rows get no card, chart arrow or computer voice; they are
  listed under "Listen for".
- Labels are plain language for a coach: "Times heard", "How sure"
  (Solid / Fair / Thin: listen before trusting), "changes to" / "same in both",
  "Words in this group: ...". Keep that wording.

## Limits to respect

- Keep under about 200 audio clips per page (artifact review limit on data: URIs):
  two or three examples per side per row is plenty.
- MP3 only for embedded audio. The page stays well under 16 MiB at 48 kbps.
- The vowel chart places a vowel by its first IPA symbol; anything not on the
  chart (consonants, ∅) is left off the chart but stays in the table.

## Reusing instead of republishing

To show a report without publishing a new page, open the published Accent
report viewer (see the accent-visuals skill) and drop the run's
`report_data.json` into it. That file has no audio; only a published report
page plays clips. For a vowel chart on its own, use the Vowel move chart.

## Changing the look

Edit the template, not generated pages, then regenerate. Keep: Gentium Book
Plus for IPA (it has every IPA glyph), cobalt for accent A and vermilion for
accent B everywhere, light and dark themes, and the 390px phone layout.
Check a change with `python tests/test_offline_pipeline.py`, which builds a
synthetic report at `data/offline_test/report.html` without any models.
