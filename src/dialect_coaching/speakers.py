"""Who is speaking when: speaker separation (diarization) for a clip.

Oral histories, radio and podcasts nearly always have more than one voice:
an interviewer, a host, a caller, an ad read. Judging the clip as a whole
mixes their accents. This module labels every word with a speaker, so the
pipeline can score and compare each speaker on their own.

Best: pyannote/speaker-diarization-3.1 (frame-level turns, catches one-word
interjections), used automatically when a Hugging Face token is present.
Fallback, no account or token needed:
1. Cut the speech into chunks of up to 3 s along word boundaries, breaking at
   pauses, so a chunk rarely spans a change of speaker.
2. Embed each chunk with SpeechBrain's ECAPA speaker model
   (speechbrain/spkrec-ecapa-voxceleb, Apache-2.0).
3. Cluster the embeddings (agglomerative, cosine distance, threshold) and
   give each word the speaker of its chunk. Very short clusters are merged
   into the nearest big one.
"""
from __future__ import annotations

import os
from collections import Counter
from dataclasses import replace

import numpy as np

from dialect_coaching.analyze import SR, ClipAnalysis, load_audio

ECAPA = "speechbrain/spkrec-ecapa-voxceleb"
_model = None


def _embedder():
    global _model
    if _model is None:
        import torch
        torch.set_num_threads(1)  # same Intel-Mac OpenMP caution as wav2vec2
        try:
            from speechbrain.inference.speaker import EncoderClassifier
        except ImportError:  # speechbrain < 1.0
            from speechbrain.pretrained import EncoderClassifier
        _model = EncoderClassifier.from_hparams(
            source=ECAPA, savedir=os.path.expanduser("~/.cache/dialect-coaching/ecapa"),
            run_opts={"device": "cpu"})
    return _model


def chunks(words, max_len: float = 3.0, gap: float = 0.4) -> list[list[int]]:
    """Group word indexes into chunks of speech up to max_len seconds,
    breaking at pauses longer than gap."""
    out, cur = [], []
    for i, w in enumerate(words):
        if cur and (w.start - words[cur[-1]].end > gap or w.end - words[cur[0]].start > max_len):
            out.append(cur)
            cur = []
        cur.append(i)
    if cur:
        out.append(cur)
    return out


def _cluster(emb: np.ndarray, durations: np.ndarray, threshold: float, min_share: float) -> np.ndarray:
    from sklearn.cluster import AgglomerativeClustering
    if len(emb) == 1:
        return np.zeros(1, dtype=int)
    emb = emb / np.linalg.norm(emb, axis=1, keepdims=True)
    try:
        cl = AgglomerativeClustering(n_clusters=None, metric="cosine", linkage="average",
                                     distance_threshold=threshold)
    except TypeError:  # scikit-learn < 1.2
        cl = AgglomerativeClustering(n_clusters=None, affinity="cosine", linkage="average",
                                     distance_threshold=threshold)
    labels = cl.fit_predict(emb)
    # fold tiny clusters (a cough, a crosstalk fragment) into the nearest large one
    total = durations.sum()
    share = {c: durations[labels == c].sum() / total for c in set(labels)}
    big = [c for c, s in share.items() if s >= min_share] or [max(share, key=share.get)]
    cent = {c: emb[labels == c].mean(0) for c in big}
    for i, c in enumerate(labels):
        if c not in big:
            labels[i] = max(big, key=lambda b: float(emb[i] @ cent[b] / np.linalg.norm(cent[b])))
    # renumber by first appearance: S1 is whoever speaks first
    order = {}
    for c in labels:
        order.setdefault(c, len(order))
    return np.array([order[c] for c in labels])


def _sample(words, idx: list[int], length: float = 6.0) -> list[float]:
    """The longest run of this speaker's consecutive words, up to `length` seconds."""
    best, run = (0.0, 0.0), []
    for k, i in enumerate(idx):
        if run and (i != idx[k - 1] + 1 or words[i].start - words[run[-1]].end > 0.6):
            run = []
        run.append(i)
        s, e = words[run[0]].start, min(words[run[-1]].end, words[run[0]].start + length)
        if e - s > best[1] - best[0]:
            best = (s, e)
    return [round(best[0], 2), round(best[1], 2)]


def hf_token() -> str | None:
    tok = os.environ.get("HF_TOKEN") or os.environ.get("HUGGINGFACE_TOKEN")
    if tok:
        return tok
    try:
        from huggingface_hub import get_token
        return get_token()
    except Exception:
        return None


def _turns_pyannote(path: str) -> list[tuple[float, float, str]]:
    """Speaker turns from pyannote/speaker-diarization-3.1 (frame-level, handles
    short interjections and overlap). Gated: needs a Hugging Face token with the
    model's conditions accepted."""
    import torch
    torch.set_num_threads(1)
    from pyannote.audio import Pipeline
    pipe = Pipeline.from_pretrained("pyannote/speaker-diarization-3.1", use_auth_token=hf_token())
    audio = load_audio(path)
    dia = pipe({"waveform": torch.from_numpy(audio).unsqueeze(0), "sample_rate": SR})
    return [(float(t.start), float(t.end), str(lab)) for t, _, lab in dia.itertracks(yield_label=True)]


def words_from_turns(words, turns: list[tuple[float, float, str]]) -> None:
    """Give each word the speaker whose turns overlap it most; a word in a gap
    takes the nearest turn. Labels are renumbered S1, S2... by first appearance."""
    order: dict[str, str] = {}
    for w in words:
        best, best_ov = None, 0.0
        for a, b, lab in turns:
            ov = min(b, w.end) - max(a, w.start)
            if ov > best_ov:
                best, best_ov = lab, ov
        if best is None and turns:
            mid = (w.start + w.end) / 2
            best = min(turns, key=lambda t: min(abs(t[0] - mid), abs(t[1] - mid)))[2]
        if best is not None:
            w.speaker = order.setdefault(best, f"S{len(order) + 1}")


def _embed(model, audio: np.ndarray) -> np.ndarray:
    import torch
    with torch.no_grad():
        e = model.encode_batch(torch.from_numpy(audio).unsqueeze(0)).squeeze().cpu().numpy()
    return e / (np.linalg.norm(e) + 1e-9)


def _labels_ecapa(clip: ClipAnalysis, threshold: float, min_share: float, margin: float = 0.08,
                  short_margin: float = 0.12, pause: float = 0.3) -> None:
    """No-token fallback: cluster ~3 s chunks, then re-check every word on its
    own 1.2 s window against each speaker's average voice, so a one-word
    interjection ("Here!") inside another person's chunk is caught."""
    words = clip.words
    audio = load_audio(clip.audio_path)
    groups = [g for g in chunks(words) if words[g[-1]].end - words[g[0]].start >= 0.5]
    model = _embedder()
    embs = [_embed(model, audio[int(words[g[0]].start * SR):int(words[g[-1]].end * SR)]) for g in groups]
    durs = np.array([words[g[-1]].end - words[g[0]].start for g in groups])
    labels = _cluster(np.stack(embs), durs, threshold, min_share) if embs else np.array([])
    for w in words:
        w.speaker = None
    for g, lab in zip(groups, labels):
        for i in g:
            words[i].speaker = f"S{lab + 1}"
    if len(set(labels)) > 1:
        E = np.stack(embs)
        cent = {f"S{c + 1}": E[labels == c].mean(0) for c in set(labels)}
        cent = {k: v / np.linalg.norm(v) for k, v in cent.items()}
        for i, w in enumerate(words):
            mid = (w.start + w.end) / 2
            # The window stays inside this word's run of speech: it never crosses a
            # pause, so a lone "Here." between two pauses is judged on its own voice
            # and not on the neighbour's words around it.
            lo, hi = i, i
            while lo > 0 and words[lo].start - words[lo - 1].end < pause and mid - words[lo - 1].start <= 0.6:
                lo -= 1
            while hi + 1 < len(words) and words[hi + 1].start - words[hi].end < pause and words[hi + 1].end - mid <= 0.6:
                hi += 1
            a_t = max(words[lo].start, mid - 0.6)
            b_t = min(words[hi].end, mid + 0.6)
            if b_t - a_t < 0.3:
                continue
            e = _embed(model, audio[int(a_t * SR):int(b_t * SR)])
            sims = {k: float(e @ v) for k, v in cent.items()}
            best = max(sims, key=sims.get)
            need = margin if b_t - a_t >= 0.8 else short_margin  # short windows are noisier
            if w.speaker is None:
                # Too short to sit in any chunk (a lone "Here."). Its neighbours would
                # claim it, so it goes to another voice only when that voice beats the
                # neighbour's by the margin; otherwise the neighbour keeps it.
                near = next((words[j].speaker for j in list(range(i - 1, -1, -1)) + list(range(i + 1, len(words)))
                             if words[j].speaker), None)
                if near is None or sims[best] - sims.get(near, -1) > need:
                    w.speaker = best
            elif best != w.speaker and sims[best] - sims.get(w.speaker, -1) > need:
                w.speaker = best
        # a one-word flip in the middle of continuous speech (no pause either side)
        # is noise, not a turn: real interjections are set off by pauses
        for i in range(1, len(words) - 1):
            p, w, n = words[i - 1], words[i], words[i + 1]
            if (w.speaker != p.speaker and p.speaker == n.speaker
                    and w.start - p.end < pause and n.start - w.end < pause):
                w.speaker = p.speaker


def label_speakers(clip: ClipAnalysis, threshold: float = 0.6, min_share: float = 0.08,
                   profile: dict | None = None, backend: str = "auto") -> ClipAnalysis:
    """Give every word a speaker id ("S1", "S2", ...) and fill clip.speakers
    and clip.speaker_turns. backend: "pyannote" (best; needs a Hugging Face
    token), "ecapa" (no token), or "auto" (pyannote when a token and the
    package are present). Works on cached analyses."""
    words = clip.words
    if not words:
        clip.speakers = []
        return clip
    used = "ecapa"
    if backend in ("auto", "pyannote") and hf_token():
        try:
            turns = _turns_pyannote(clip.audio_path)
            for w in words:
                w.speaker = None
            words_from_turns(words, turns)
            used = "pyannote"
        except Exception as e:
            if backend == "pyannote":
                raise
            print(f"[speakers] pyannote unavailable ({e}); using ECAPA fallback", flush=True)
    if used == "ecapa":
        _labels_ecapa(clip, threshold, min_share)

    # words too short to judge: take the nearest labelled neighbour
    last = None
    for w in words:
        if w.speaker:
            last = w.speaker
        elif last:
            w.speaker = last
    first = next((w.speaker for w in words if w.speaker), "S1")
    for w in words:
        if not w.speaker:
            w.speaker = first

    # turns at word precision: a new turn starts whenever the speaker changes
    turns = []
    for w in words:
        if turns and turns[-1][2] == w.speaker:
            turns[-1][1] = w.end
        else:
            turns.append([w.start, w.end, w.speaker])
    clip.speaker_turns = [[round(a, 2), round(b, 2), sp] for a, b, sp in turns]
    clip.diarizer = used
    langs = speaker_languages(clip)

    from dialect_coaching.compare import accent_match
    speakers = []
    for sid, n in sorted(Counter(w.speaker for w in words).items()):
        idx = [i for i, w in enumerate(words) if w.speaker == sid]
        secs = sum(words[i].end - words[i].start for i in idx)
        sub = replace(clip, words=[words[i] for i in idx])
        speakers.append({"id": sid, "seconds": round(secs, 1), "words": n,
                         "start": words[idx[0]].start, "end": words[idx[-1]].end,
                         "match": accent_match(sub, profile) if profile else None,
                         "sample": _sample(words, idx), "diarizer": used,
                         "language": langs.get(sid)})
    clip.speakers = speakers
    return clip


def speaker_languages(clip: ClipAnalysis, min_seconds: float = 4.0, whisper: str = "small") -> dict:
    """Whisper language ID on each speaker's own speech (up to 30 s of it).
    A podcast can switch language between speakers."""
    from dialect_coaching.analyze import detect_language
    audio = load_audio(clip.audio_path)
    out = {}
    for sid in sorted({w.speaker for w in clip.words if w.speaker}):
        parts, total = [], 0.0
        for w in clip.words:
            if w.speaker == sid and total < 30:
                parts.append(audio[int(w.start * SR):int(w.end * SR)])
                total += w.end - w.start
        if total < min_seconds:
            out[sid] = None
            continue
        code, p = detect_language(np.concatenate(parts))
        out[sid] = {"code": code, "prob": round(p, 3)}
    return out


def is_english(lang: dict | None) -> bool:
    """Unknown counts as English; a confident other language does not."""
    return not lang or lang.get("code") == "en" or lang.get("prob", 0) < 0.5


def split_by_speaker(clip: ClipAnalysis, min_words: int = 30) -> list[ClipAnalysis]:
    """One ClipAnalysis per speaker with enough words (clip_id '<id>:S1').
    Audio paths stay the same, so snippets still cut from the original file."""
    if not getattr(clip, "speakers", None):
        return [clip]
    out = []
    for sp in clip.speakers:
        ws = [w for w in clip.words if w.speaker == sp["id"]]
        if len(ws) < min_words or not is_english(sp.get("language")):
            continue
        src = dict(clip.source or {})
        src["speaker"] = sp["id"]
        src["speaker_note"] = (f"Speaker {sp['id'][1:]} of {len(clip.speakers)} in this clip, "
                               f"{sp['seconds']:.0f} s of speech")
        out.append(replace(clip, clip_id=f"{clip.clip_id}:{sp['id']}", words=ws,
                           text=" ".join(w.word for w in ws), source=src, speakers=[sp]))
    return out


def resummarise(clip: ClipAnalysis) -> ClipAnalysis:
    """Rebuild clip.speakers and clip.speaker_turns after word labels changed
    (e.g. the coach moved words to another speaker). Keeps each speaker's
    language and names where known; new speakers get language None."""
    old = {sp["id"]: sp for sp in clip.speakers or []}
    words = clip.words
    speakers = []
    for sid, n in sorted(Counter(w.speaker for w in words if w.speaker).items(), key=lambda kv: int(kv[0][1:]) if kv[0][1:].isdigit() else 999):
        idx = [i for i, w in enumerate(words) if w.speaker == sid]
        prev = old.get(sid, {})
        speakers.append({**{k: v for k, v in prev.items() if k in ("language", "name", "diarizer")},
                         "id": sid, "seconds": round(sum(words[i].end - words[i].start for i in idx), 1), "words": n,
                         "start": words[idx[0]].start, "end": words[idx[-1]].end, "sample": _sample(words, idx)})
    clip.speakers = speakers
    turns = []
    for w in words:
        if turns and turns[-1][2] == w.speaker:
            turns[-1][1] = round(w.end, 2)
        else:
            turns.append([round(w.start, 2), round(w.end, 2), w.speaker])
    clip.speaker_turns = turns
    return clip
