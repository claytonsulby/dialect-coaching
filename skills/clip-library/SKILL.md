---
name: clip-library
description: Build or refresh a dialect coach's accent clip library page (lyrics-style transcripts, click a word to hear it, highlight to save clips, accent match per clip) from found and analysed clips.
---

# Accent clip library (goal 1)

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
   It writes `index.html`, `library.json` and `audio/<clip_id>.mp3`
   (40 kbps mono, about 450 KB per 90 s clip).
3. Stage the folder into the cloud session, copy it under /home/user (the
   publish tool refuses /tmp), and publish with `publish_files`:
   `index.html`, `library.json` and every `audio/*.mp3` at the same paths.
   New artifact: then `declare_capabilities` with the three above.
4. Never commit the library folder or its MP3s: they are BBC and podcast
   audio and the repo is public (`*.mp3` and `data/` are git-ignored).

## What the page shows, and the words to use with the coach

- "Match to <accent>": how often the speaker's sounds follow that accent's
  checklist of habits in `web/seed_data/accent_profiles.json`
  (`compare.accent_match`). A ranking, not a verdict. American accents score
  low and the "closest accents" list is noisy for them until the GOAT/MOUTH
  formant check lands; say so rather than quoting the number as a finding.
- Status: used in the report / left out by hand (the config's `exclude`) /
  found, not used.
- "Your ear": the coach's own verdict per clip (Right accent, Not sure, Wrong
  accent). This is the real classification; feed it back by adding wrong
  clips to the config's `exclude` list before the next report.
- Speakers: when the analyses carry per-word `speaker` labels
  (`speakers.label_speakers`, from the report pipeline), lines split at
  speaker turns, each speaker is scored on their own words, and the coach can
  fade the others, hear one speaker, and give a verdict per speaker
  (verdict doc id `<clip_id>:<speaker>`). Without labels the page says the
  score mixes everyone who talks.
- Find a sound: underlines every word in one lexical set or consonant habit
  and plays them one after another.
- Show the sounds heard: the IPA the phoneme model heard under each word.

## Reading what the coach saved

Saved clips and verdicts live in the page's database (shared docs, readable
by Claude):
- `db_list` / `db_query` on collection `saved`: `{clip, s, e, text, name,
  color (0-4), note, at}`; `clip` is the clip id in `library.json`, `s`/`e`
  seconds into its MP3.
- collection `verdicts`: doc id = clip id, `{v: right|unsure|wrong, at}`.
Without the database (signed out) the page keeps them in that browser only.
When the page is shared with the coach, she needs Contributor access or
above to save clips there.

## Check

`python tests/test_library.py` (offline, uses the committed trial analyses).
