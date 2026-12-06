"""Who is speaking when: speaker separation (diarization) for a clip.

Oral histories, radio and podcasts nearly always have more than one voice:
an interviewer, a host, a caller, an ad read. Judging the clip as a whole
mixes their accents. This module labels every word with a speaker, so the
pipeline can score and compare each speaker on their own.

Method (no account or token needed):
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


def label_speakers(clip: ClipAnalysis, threshold: float = 0.6, min_share: float = 0.08,
                   profile: dict | None = None) -> ClipAnalysis:
    """Give every word a speaker id ("S1", "S2", ...) and fill clip.speakers.
    Works on cached analyses: it only needs the words and the audio file."""
    import torch
    words = clip.words
    if not words:
        clip.speakers = []
        return clip
    audio = load_audio(clip.audio_path)
    groups = [g for g in chunks(words) if words[g[-1]].end - words[g[0]].start >= 0.5]
    model = _embedder()
    embs, durs = [], []
    for g in groups:
        a, b = int(words[g[0]].start * SR), int(words[g[-1]].end * SR)
        with torch.no_grad():
            e = model.encode_batch(torch.from_numpy(audio[a:b]).unsqueeze(0)).squeeze().cpu().numpy()
        embs.append(e)
        durs.append(words[g[-1]].end - words[g[0]].start)
    labels = _cluster(np.stack(embs), np.array(durs), threshold, min_share) if embs else np.array([])

    for w in words:
        w.speaker = None
    for g, lab in zip(groups, labels):
        for i in g:
            words[i].speaker = f"S{lab + 1}"
    # words in chunks too short to embed: take the nearest labelled neighbour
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

    from dialect_coaching.compare import accent_match
    speakers = []
    for sid, n in sorted(Counter(w.speaker for w in words).items()):
        idx = [i for i, w in enumerate(words) if w.speaker == sid]
        secs = sum(words[i].end - words[i].start for i in idx)
        sub = replace(clip, words=[words[i] for i in idx])
        speakers.append({"id": sid, "seconds": round(secs, 1), "words": n,
                         "start": words[idx[0]].start, "end": words[idx[-1]].end,
                         "match": accent_match(sub, profile) if profile else None,
                         "sample": _sample(words, idx)})
    clip.speakers = speakers
    return clip


def split_by_speaker(clip: ClipAnalysis, min_words: int = 30) -> list[ClipAnalysis]:
    """One ClipAnalysis per speaker with enough words (clip_id '<id>:S1').
    Audio paths stay the same, so snippets still cut from the original file."""
    if not getattr(clip, "speakers", None):
        return [clip]
    out = []
    for sp in clip.speakers:
        ws = [w for w in clip.words if w.speaker == sp["id"]]
        if len(ws) < min_words:
            continue
        src = dict(clip.source or {})
        src["speaker"] = sp["id"]
        src["speaker_note"] = (f"Speaker {sp['id'][1:]} of {len(clip.speakers)} in this clip, "
                               f"{sp['seconds']:.0f} s of speech")
        out.append(replace(clip, clip_id=f"{clip.clip_id}:{sp['id']}", words=ws,
                           text=" ".join(w.word for w in ws), source=src, speakers=[sp]))
    return out
