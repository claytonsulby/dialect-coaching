"""Compare two accents (or two clips): build the IPA translation map.

For every lexical set and consonant feature, gather how accent A and accent
B realise it, pick the dominant realisation on each side, and keep example
words (with timings) so the report can play them.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field

from dialect_coaching import phones as P
from dialect_coaching.analyze import ClipAnalysis

FEATURE_LABELS = {
    "R_AFTER_VOWEL": ("R after a vowel", "car, water, more"),
    "T_BETWEEN_VOWELS": ("T between vowels", "water, better, city"),
    "FINAL_T": ("T at the end of a word", "that, right, what"),
    "ING": ("-ING endings", "going, thinking"),
    "L_AFTER_VOWEL": ("L after a vowel", "feel, old, school"),
    "TH": ("TH sounds", "think, this, with"),
}


@dataclass
class Example:
    word: str
    clip_id: str
    start: float
    end: float
    heard: str
    word_ipa: str


@dataclass
class Side:
    n: int
    dominant: str
    share: float
    variants: list[tuple[str, int]]
    examples: list[Example] = field(default_factory=list)


@dataclass
class MapRow:
    kind: str
    key: str
    label: str
    keywords: str
    reference: str
    a: Side | None
    b: Side | None
    differs: bool
    confidence: str


@dataclass
class Comparison:
    label_a: str
    label_b: str
    clips_a: list[dict]
    clips_b: list[dict]
    rows: list[MapRow]

    def to_dict(self) -> dict:
        return asdict(self)


def _normalise(heard: str) -> str:
    """Collapse length marks so near-identical variants pool together."""
    return heard.replace("ː", "") if heard not in ("∅",) else heard


def _collect(clips: list[ClipAnalysis]):
    data: dict[tuple[str, str], list[tuple[str, Example, str]]] = defaultdict(list)
    for c in clips:
        for w in c.words:
            for s in w.slots:
                ex = Example(w.word, c.clip_id, w.start, w.end, s.actual, w.actual)
                data[(s.kind, s.key)].append((_normalise(s.actual), ex, s.ref))
    return data


def _side(items, max_examples: int) -> Side | None:
    if not items:
        return None
    cnt = Counter(h for h, _, _ in items)
    dom, n_dom = cnt.most_common(1)[0]
    raw = Counter(ex.heard for h, ex, _ in items if h == dom)
    shown = raw.most_common(1)[0][0]
    # examples: prefer distinct words that show the dominant realisation
    seen, exs = set(), []
    for h, ex, _ in sorted(items, key=lambda t: (t[0] != dom, -(t[1].end - t[1].start))):
        if ex.word in seen:
            continue
        seen.add(ex.word)
        exs.append(ex)
        if len(exs) >= max_examples:
            break
    return Side(n=len(items), dominant=shown, share=round(n_dom / len(items), 2),
                variants=cnt.most_common(4), examples=exs)


def compare(clips_a: list[ClipAnalysis], clips_b: list[ClipAnalysis], label_a: str, label_b: str,
            min_tokens: int = 2, max_examples: int = 3) -> Comparison:
    da, db = _collect(clips_a), _collect(clips_b)
    rows: list[MapRow] = []
    order = [("vowel", k) for k in P.LEXICAL_SET_ORDER] + [("feature", k) for k in FEATURE_LABELS]
    for kind, key in order:
        ia, ib = da.get((kind, key), []), db.get((kind, key), [])
        if not ia and not ib:
            continue
        sa, sb = _side(ia, max_examples), _side(ib, max_examples)
        ref = Counter(r for _, _, r in ia + ib).most_common(1)[0][0]
        differs = bool(sa and sb and _normalise(sa.dominant) != _normalise(sb.dominant))
        n = min(sa.n if sa else 0, sb.n if sb else 0)
        conf = "high" if n >= 6 and sa.share >= 0.5 and sb.share >= 0.5 else "medium" if n >= min_tokens else "low"
        if kind == "vowel":
            label, kw = key, P.LEXICAL_SET_KEYWORDS.get(key, "")
        else:
            label, kw = FEATURE_LABELS[key]
        rows.append(MapRow(kind, key, label, kw, ref, sa, sb, differs, conf))
    secs = lambda c: c.speakers[0]["seconds"] if (":" in c.clip_id and getattr(c, "speakers", None)) else c.duration
    meta = lambda cs: [{"clip_id": c.clip_id, "label": c.label, "duration": round(secs(c), 1),
                        "source": c.source, "words": len(c.words)} for c in cs]
    return Comparison(label_a, label_b, meta(clips_a), meta(clips_b), rows)


def accent_match(clip: ClipAnalysis, profile: dict) -> dict:
    """Score a clip against a seed accent profile's signature patterns.

    profile["patterns"] entries have expected_phone / actual_phone. We check
    how often the clip's heard phones show each pattern where it could apply.
    Returns {"score": 0..1, "hits": [...]}.
    """
    heard_by_ref: dict[str, Counter] = defaultdict(Counter)
    for w in clip.words:
        for s in w.slots:
            heard_by_ref[s.ref.replace("ː", "")][s.actual.replace("ː", "")] += 1
    hits, total = [], 0.0
    for pat in profile.get("patterns", []):
        exp = pat["expected_phone"].replace("ː", "")
        act = pat["actual_phone"].replace("ː", "").replace("Ø", "∅")
        c = heard_by_ref.get(exp)
        if not c:
            continue
        frac = c[act] / sum(c.values())
        total += 1
        hits.append({"expected": exp, "actual": act, "observed": round(frac, 2), "n": sum(c.values())})
    score = round(sum(h["observed"] for h in hits) / total, 2) if total else 0.0
    return {"profile": profile.get("name"), "score": score, "patterns": hits}
