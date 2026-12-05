"""Exact word timings by forced alignment (the WhisperX approach).

Whisper's word timestamps are rough (often 0.1-0.3 s off, and short words
squashed to a sliver), so one word played on its own is clipped or carries
its neighbours. Here the words Whisper heard are aligned to the audio with a
character-level wav2vec2 CTC model: a Viterbi path through the CTC trellis
says which 20 ms frames belong to which letter, and so where each word
starts and ends.

English only for now (facebook/wav2vec2-base-960h, override with
DIALECT_ALIGN_MODEL); other languages keep Whisper's timings.
"""
from __future__ import annotations

import os

import numpy as np

SR = 16000
ALIGN_MODEL = os.environ.get("DIALECT_ALIGN_MODEL", "facebook/wav2vec2-base-960h")
MAX_WINDOW_S = 20.0
_model = None


def _get_model():
    global _model
    if _model is None:
        import torch
        torch.set_num_threads(1)  # see analyze._get_w2v: avoids an OpenMP deadlock on Intel Macs
        from transformers import Wav2Vec2ForCTC, Wav2Vec2Processor
        proc = Wav2Vec2Processor.from_pretrained(ALIGN_MODEL)
        try:
            model = Wav2Vec2ForCTC.from_pretrained(ALIGN_MODEL, use_safetensors=True)
        except Exception:
            model = Wav2Vec2ForCTC.from_pretrained(ALIGN_MODEL)
        model.eval()
        _model = (proc, model)
    return _model


def emissions(audio: np.ndarray) -> tuple[np.ndarray, dict[str, int], int]:
    """Log-probabilities per frame (T x V), the vocabulary, and the blank id."""
    import torch
    proc, model = _get_model()
    inputs = proc(audio, sampling_rate=SR, return_tensors="pt")
    with torch.no_grad():
        logits = model(inputs.input_values).logits[0]
    logp = torch.log_softmax(logits, dim=-1).numpy()
    vocab = proc.tokenizer.get_vocab()
    return logp, vocab, proc.tokenizer.pad_token_id


def viterbi(logp: np.ndarray, tokens: list[int], blank: int) -> np.ndarray | None:
    """Best CTC path for `tokens` through log-probs `logp` (T x V).
    Returns, per frame, the index into `tokens` emitted there, or -1 (blank);
    None when the tokens cannot fit in the frames."""
    T, L = logp.shape[0], len(tokens)
    if L == 0:
        return None
    need = L + sum(1 for a, b in zip(tokens, tokens[1:]) if a == b)
    if need > T:
        return None
    S = 2 * L + 1
    lab = np.full(S, blank, dtype=np.int64)
    lab[1::2] = tokens
    skip = np.zeros(S, dtype=bool)  # s may come from s-2 (a token, not a repeat)
    skip[3::2] = lab[3::2] != lab[1:-2:2]
    NEG = -1e30
    score = np.full(S, NEG)
    score[0], score[1] = logp[0, blank], logp[0, lab[1]]
    back = np.zeros((T, S), dtype=np.int8)  # 0 stay, 1 from s-1, 2 from s-2
    for t in range(1, T):
        stay = score
        one = np.concatenate(([NEG], score[:-1]))
        two = np.where(skip, np.concatenate(([NEG, NEG], score[:-2])), NEG)
        cand = np.stack([stay, one, two])
        arg = np.argmax(cand, axis=0)
        score = cand[arg, np.arange(S)] + logp[t, lab]
        back[t] = arg
    s = S - 1 if score[S - 1] >= score[S - 2] else S - 2
    if score[s] <= NEG / 2:
        return None
    path = np.empty(T, dtype=np.int64)
    for t in range(T - 1, -1, -1):
        path[t] = s
        s -= back[t, s]
    return np.where(path % 2 == 1, (path - 1) // 2, -1)


def _windows(spans: list[tuple[float, float]], duration: float, max_s: float = MAX_WINDOW_S):
    """Cut the audio into windows of whole words, at the gaps between words
    (the widest gap available once a window passes max_s). Every bit of audio
    belongs to exactly one window. Yields (start_s, end_s, first, last+1)."""
    n = len(spans)
    i0, a = 0, 0.0
    while i0 < n:
        i1 = i0 + 1
        best = None
        while i1 < n:
            gap = spans[i1][0] - spans[i1 - 1][1]
            if gap > 0.25 and spans[i1 - 1][1] - a > 2.0:
                best = i1  # a natural pause: cut here
                break
            if spans[i1 - 1][1] - a > max_s:
                # too long: cut at the widest gap among the last words
                cands = range(max(i0 + 1, i1 - 12), i1 + 1)
                best = max(cands, key=lambda k: spans[k][0] - spans[k - 1][1] if k < n else -1)
                break
            i1 += 1
        if best is None:
            yield a, duration, i0, n
            return
        cut = (spans[best - 1][1] + spans[best][0]) / 2
        yield a, max(cut, a + 0.1), i0, best
        i0, a = best, cut


def align_words(audio: np.ndarray, texts: list[str], spans: list[tuple[float, float]],
                log=lambda *a: None) -> list[dict | None]:
    """Per word {start, end, letters}, or None where alignment was not
    possible (keep Whisper's timing for those). `texts` are cleaned words
    (a-z '). letters holds one [start, end] per character of the text: each
    letter runs from its own CTC spike to the next letter's, so selecting the
    "o" of "going" maps to the stretch where the model heard that letter."""
    duration = len(audio) / SR
    out: list[dict | None] = [None] * len(texts)
    for a, b, i0, i1 in _windows(spans, duration):
        seg = audio[int(a * SR):int(b * SR)]
        if len(seg) < 800:
            continue
        try:
            logp, vocab, blank = emissions(seg)
        except Exception as e:  # noqa: BLE001  keep Whisper's times
            log(f"[align] {a:.1f}-{b:.1f}s: {e}")
            continue
        delim = vocab.get("|")
        tokens, owner, pos = [], [], []
        for k in range(i0, i1):
            chars = [(j, vocab[c]) for j, c in enumerate(texts[k].upper()) if c in vocab]
            if not chars:
                continue
            if tokens and delim is not None:
                tokens.append(delim)
                owner.append(-1)
                pos.append(-1)
            tokens += [v for _, v in chars]
            owner += [k] * len(chars)
            pos += [j for j, _ in chars]
        path = viterbi(logp, tokens, blank)
        if path is None:
            log(f"[align] {a:.1f}-{b:.1f}s: could not align {i1 - i0} words; keeping Whisper timings")
            continue
        step = len(seg) / SR / logp.shape[0]
        first: dict[int, int] = {}
        last: dict[int, int] = {}
        letter_f: dict[int, dict[int, int]] = {}  # word -> letter position -> first frame
        for t, ti in enumerate(path):
            if ti < 0:
                continue
            k = owner[ti]
            if k < 0:
                continue
            first.setdefault(k, t)
            last[k] = t
            letter_f.setdefault(k, {}).setdefault(pos[ti], t)
        ks = sorted(first)
        for n, k in enumerate(ks):
            # CTC marks a letter by a short spike, so the last spike comes before
            # the sound dies away: let the word run on into the following blank
            # frames, up to 0.12 s, never into the next word
            nxt = first[ks[n + 1]] if n + 1 < len(ks) else len(path)
            end_f = min(last[k] + 1 + int(0.12 / step), nxt)
            s, e = a + first[k] * step, a + end_f * step
            e = max(e, s + 0.04)
            lf = letter_f.get(k, {})
            starts = [a + lf[j] * step if j in lf else None for j in range(len(texts[k]))]
            for j in range(len(starts)):  # letters with no frame (e.g. ') share their neighbour's start
                if starts[j] is None:
                    starts[j] = starts[j - 1] if j else s
            letters = [[round(starts[j], 3), round(starts[j + 1] if j + 1 < len(starts) else e, 3)]
                       for j in range(len(starts))]
            for L in letters:
                L[1] = max(L[1], L[0])
            out[k] = {"start": round(s, 3), "end": round(e, 3), "letters": letters}
    return out
