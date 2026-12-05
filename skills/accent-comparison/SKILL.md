---
name: accent-comparison
description: Compare two accents or two clips for a dialect coach: find real speech from unlabelled sources, map the IPA sound changes, and deliver an accent report with audio.
---

# Accent comparison for a dialect coach

Use the dialect-coaching MCP server (`dialect-coaching-mcp`, repo
claytonsulby/dialect-coaching). It runs on a machine with internet access and
the speech models (Whisper + facebook/wav2vec2-lv-60-espeak-cv-ft) cached.

## 1. Find clips (goal 1)

Accent corpora are small and read aloud. Look for conversational audio filed
by place or topic instead:
- `find_clips(place="South Philadelphia")` searches Internet Archive, Library of
  Congress, podcasts and Wikimedia Commons with oral-history, neighbourhood,
  local-radio and podcast phrasings.
- For accents that are social rather than local (RP, Mid-Atlantic), pass
  `extra_terms` naming institutions and settings where speakers have it:
  "Oxford college oral history", "House of Lords", "Royal Institution lecture".
- Prefer oral histories: one local speaker, long turns, rights stated.
  Avoid YouTube downloads (terms of service).
- `fetch_clip(audio_url, start=60, duration=90)` skips intros and music.
- `analyze_clip(path, label, profile=...)` returns an `accent_match` score
  against the seed profile (web/seed_data/accent_profiles.json). Keep the top
  2 to 4 clips per accent with at least about 40 words, and listen-check any
  clip where the interviewer may have a different accent.

## 2. Map the sounds (goal 2)

`compare_accents(analyses_a, analyses_b, label_a, label_b)` returns the map:
per Wells lexical set and consonant habit, the realisation heard most in
each accent, its share and token count. Single clips work too, for
"compare these two clips".

Read it like a coach: lead with high-confidence changes, call low-confidence
rows leads to listen for, and flag model artefacts (e.g. a vowel the model
hears as length-only change).

## 3. Report (goal 3) and playback (goal 4)

`compare_accents` also writes the HTML report; publish it with the
accent-report skill. `speak_ipa(ipa)` says any IPA string with espeak-ng
(free, robotic). For natural voices, Azure or Google TTS accept IPA via SSML
`<phoneme alphabet="ipa">`, but they cost money: ask first.

## Full run in one call

`run_trial("trials/rp_to_philadelphia.json")` does all of it from a config
(see that file for the shape). Report what worked and what did not, honestly.
