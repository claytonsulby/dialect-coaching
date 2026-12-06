---
name: accent-visuals
description: Make or reuse the dialect coach's visual pieces (vowel move chart, accent report viewer, accent report page) instead of hand-drawing a new chart or page. Use when a coach wants a vowel chart of accent moves, wants to open a report_data.json, or wants any accent visual for an actor, a slide or a handout.
---

# Accent visuals

Three reusable pages share one look (cobalt = accent A, vermilion = accent B,
Gentium Book Plus for IPA, Inter Tight for labels, light and dark themes,
390px phone layout). They live in `src/dialect_coaching/templates/` of the
dialect-coaching repo. Reuse them; do not draw a new chart or page by hand.

| Piece | File | What it is for |
|---|---|---|
| Vowel move chart | `vowel_chart.html` | Standalone editor: type lexical sets with A and B IPA, the IPA vowel quadrilateral draws an arrow per move. Presets for RP to Philadelphian and RP to General American (textbook values, marked as such). Copies the chart as SVG for slides and handouts, and the moves as JSON. Saves in the viewer's browser. |
| Accent report viewer | `accent_report.html` with no data (`report.render_viewer(path)`) | Empty report: drop, choose or paste any `report_data.json` and it renders the full report. Audio plays only when the JSON carries the `audio` list. |
| Accent report | `accent_report.html` filled by `report.render(data, path)` | The full report with embedded audio. See the accent-report skill. |

## Published copies

Both reusable pages are already published as private artifacts owned by the
coach's account holder; reuse them rather than publishing duplicates:
- Vowel move chart: https://claude.ai/artifact/SBWT8bfuapq9Zh2eN6WrD5
- Accent report viewer: https://claude.ai/artifact/6ZEKeHWNpXyespuynKh4L4
- RP to Philadelphian trial report: https://claude.ai/artifact/XeS94d55tZYgJnnWkWhEt9

After changing a template, republish the same artifact (get_artifact for the
live version, then publish with that slug) instead of creating a new one.

## Making a chart for a coach

1. If there is comparison data, take the rows where `differs` is true and the
   confidence is high or medium: `[label, a.dominant, b.dominant]`.
2. If there is no data, use the coach's own map, or a preset, and say it is a
   textbook map, not measured.
3. Open the Vowel move chart and pick or type the moves, or, for a one-off
   image, fill `vowel_chart.html`'s PRESETS with the moves and publish a copy.
4. The chart places a vowel by its first IPA symbol and draws a dashed tail to
   the last one, so write diphthongs in full (ɛʊ, not ɛ). Consonant habits
   (R after a vowel, flapped T) and ∅ are not drawn; list them in words.

## Keeping the pieces in step

The vowel chart code (POS table and `draw`) is the same in both templates.
When you change it in one, change it in the other. Check with
`python tests/test_offline_pipeline.py` (builds `data/offline_test/report.html`)
and by opening both pages in a browser: no console errors, the chart draws,
and the viewer opens a pasted `report_data.json`.
