---
name: clip-library
description: Build or refresh a dialect coach's accent clip library page (lyrics-style transcripts, click a word to hear it, highlight to save clips, accent match per clip) from found and analysed clips.
---

# Accent library (goal 1)

The place a coach listens to freshly found and classified clips. One page per
clip set: a list of clips with accent, match score and source; the chosen
clip's transcript set large, lit word by word as it plays (like a lyrics
screen); a word click plays that word, a line's time plays the line; a
highlighter-style selection becomes a named, coloured saved clip.

Repo: claytonsulby/dialect-coaching. Builder `src/dialect_coaching/library.py`,
page `src/dialect_coaching/templates/clip_library.html`, CLI `dialect-coaching library`.

## Published copy

RP and Philadelphian trial: https://claude.ai/artifact/Euui8jyGrexfWJHCvD2TLd
(private, owner only; slug 70a9f639-a456-4eb7-8f92-66ae8975fae2). Declared
capabilities: `{db:{}, user:{}, downloads:true}`. Republish to the same slug
for the same clip set; a different accent pair gets its own artifact.

## Build it

1. Clips must already be analysed (accent-comparison skill or
   `dialect-coaching trial <config>`): the work dir holds `analysis/*.json`
   and `audio/*.wav`. Real runs happen on the user's Mac, in the trial
   checkout (`~/Documents/Code Local/dialect-coaching-trial`, work dir
   `data/trial`), because the cloud sandbox cannot reach the models or the
   audio hosts.
2. On the Mac (folder access or Remote Control, with ffmpeg):
   `python -m dialect_coaching library data/trial -o data/trial/library -c trials/<config>.json --title "<A> and <B> clips"`
   It writes `index.html`, `library.json`, `audio/<clip_id>.mp3`
   (40 kbps mono, about 450 KB per 90 s clip) and, when `data/trial/report.html`
   exists, `report.html`: that report re-rendered with the current template
   and shown as the app's Report page (`library.build(..., report=path)`).
   Only the report's embedded data is needed, so a staged report.html plus the
   committed analyses is enough to rebuild in the cloud.
3. Stage the folder into the cloud session, copy it under /home/user (the
   publish tool refuses /tmp), and publish with `publish_files`:
   `index.html`, `library.json`, `report.html` and every `audio/*.mp3` at the
   same paths. New artifact: then `declare_capabilities` with db, user,
   downloads.
4. Never commit the library folder or its MP3s: they are BBC and podcast
   audio and the repo is public (`*.mp3` and `data/` are git-ignored).

## The app

One page app in the style of the user's other artifacts (shadcn zinc, Geist,
shared `templates/ui.css`, also used by the accent report). Words: a
**sample** is a found recording; a **clip** is a stretch the coach saved.
Top nav: Accents, Samples, Clips, Report, Sources, Settings; breadcrumbs on
every page; no sidebar. Hash routes: `#accents`, `#accent-<slug>`,
`#samples`, `#sample-<id>`, `#sample-<id>-analysis`, `#clips`, `#clip-<id>`
(old `#saved-<id>` still opens), `#sources`, `#source-<n>`, `#report`,
`#settings`.

- Accents: every speaker classified per accent. Classification comes from
  the pipeline's `speakers[].accent` ({label|name, score, confidence,
  method, baseline, runner_up}, null = too short) plus `accent_scores` and
  `accent_evidence`; without it the library falls back to the textbook
  checklist (marked Rough). Config labels replace matching profile names.
  An accent page reads like a sample page, Group by Sample by default
  (also Speakers, Sentences, Sounds, None); clicking or selecting words
  switches the player to that sample.

- Samples: search, filter (searched as, speaker accent, status, in report, hidden), sort, Edit mode
  (rename inline, ⋯ menus) and right-click menus.
- Clip page, Transcript tab: the whole transcript as punctuated paragraphs;
  click a word to play it (keeps playing by default; Settings), select
  words to save a highlighted clip, right-click a word for more. Group by
  paragraphs, sentences, speakers or sounds; filter by sound and speaker;
  IPA switch shows the sounds heard under each word.
- Clip page, Analysis tab: match score, closest accents, one card per
  speaker with its own status, and the sounds heard table.
- Player: waveform, skip back/forward, loop, Clip button for a dragged
  stretch, speed menu with presets and fine tune.
- Sources: numbered like footnotes; every clip shows its number.
- Words for the coach: "Match to <accent>" is a ranking from
  `accent_profiles.json`, not a finding (American accents score low until the
  GOAT/MOUTH formant check lands). "Status" (Not reviewed, Right accent, Not
  sure, Wrong accent) is her own call and the real classification: add
  wrong clips to the config's `exclude` before the next report.

## Reading what the coach saved

These live in the page's database (shared docs, readable by Claude):
- collection `saved`: `{clip, s, e, text, name, color (0-4), note, at}`;
  `clip` is the clip id in `library.json`, `s`/`e` seconds into its MP3.
- collection `status`: doc id = sample id or `<sample_id>:<speaker>`,
  `{v: right|unsure|wrong, accent: <label judged>, at}` (legacy; the app no
  longer shows status). Never turn the coach's statuses or tags into classifier
  baselines: what she picks is her label, not training data (user, 2026-12-06).
- collection `edits`: doc id = sample id, `{title, note, names, stage
  (inbox|reviewing|keep|archived; legacy hidden = archived), deleted,
  accent (manual sample tag; null = no accent; absent = searched label),
  speaker_of_word {word index: speaker id} (overrides the diarizer),
  speaker_accent {speaker id: accent label} (her label, shown instead of the
  computer's guess; never fed back to the classifier)}`.
- collection `accents`: doc id = slug, `{label, name, note, custom, deleted}`
  (renames and deletions of accents, plus accents the coach added).
- collection `queue`: doc id = `q<time>`, `{url, title, accent, note,
  source_id, state: queued|processing|done|failed, message, at}`: samples the
  coach asked for by URL. They wait for the Mac pipeline.
- collection `sources`: `u<time>` = source the coach added, `n<k>` = edit of
  built-in source k: `{title, url, note, accents, deleted}`.
- doc `settings/app`: `{keep, skip, speed, ipa, group}`.

### Compare page and the computer voice

`#compare` replaces the Report tab (the written report stays at `#report`).
Columns are accents (each can be narrowed to one speaker), each followed by a
computer-voice column; rows are sounds, words or sentences, worked out in the
browser from each word's `v` ([set, heard] pairs). Deep link:
`#compare?a=Label1|Label2&sp=Label=<sample>:<speaker>&rows=words&q=water`.
Every build writes `WORKDIR/synth_requests.json`; on the Mac run
`dialect-coaching synth -w WORKDIR` (MCP `synth_accents`), then rebuild:
the clips are packed into a few sprite files (`synth/s<n>.mp3`, 60 clips each, 0.3 s apart; needs ffmpeg) and each cell plays its own range. An artifact holds at most 512 files, so never publish one file per clip.

### Sending corrections to the pipeline

`db_list` each collection and write `WORKDIR/corrections.json` as
`{"samples": {<edits docs by id>}, "accents": {<accents docs>},
"queue": [{id, url, title, accent, ...queue docs}]}`. Then on the Mac run
`dialect-coaching process-queue -w WORKDIR` (or MCP `process_queue`) and the
trial run. Copy `state` and `message` from `WORKDIR/queue_results.json`
back into the `queue` docs with `db_write`, then rebuild and republish.
Without the database (signed out) the page keeps them in that browser only.
When the page is shared with the coach, she needs Contributor access or
above to save there.

## Check

`python tests/test_library.py` (offline, uses the committed trial analyses).

## Compares (built by hand or by Claude)

Compare is a list of saved tables in the db collection `compares`:
`{id, name, cols: [{t, v}], rows: [{t, v}], at}`. Columns: `accent` (label; its
speakers, or samples tagged with it when none), `voice` (computer voice of an accent
label), `speaker` (`<sample_id>:<speaker id>`), `sample` (sample id). Rows: `word`
(lower-case word), `sound` (lexical-set key, e.g. `BATH`), `text` (a phrase, matched
word for word in the column's transcripts), `clip` (saved clip id). Nothing is
generated programmatically: the coach (or Claude, with db_write) picks every row and
column. Computer-voice cells play the Mac-rendered clip when there is one, else the
device's own voice (speechSynthesis, en-GB or en-US) right away. To render the rest,
export the collection to `WORKDIR/compares.json` (clip rows: add `text`) before the
build; `synth_requests` adds every voice column x word/phrase/clip row.

