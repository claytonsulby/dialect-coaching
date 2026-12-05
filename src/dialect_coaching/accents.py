"""Self-classify each speaker's accent against baselines.

A sample is *searched as* one accent, but each speaker in it is judged on their
own: we compare how they realise every vowel group and consonant habit with
how trusted reference speakers of each accent do, and give the speaker the
accent that explains their sounds best.

Baselines, most trusted first:
1. measured, from speakers a person has tagged (the clip library's "right"
   verdicts, or any [{"sample_id","speaker","accent"}] list);
2. measured, from Speech Accent Archive speakers chosen by birthplace
   (read speech, but tagged by the archive);
3. textbook, from web/seed_data/accent_profiles.json patterns (marked so).

Model: for each speaker sound (lexical set or consonant habit, and the
reference phone it stands for) a baseline gives P(heard | sound), smoothed
towards the pooled average of everyone analysed. A speaker's score per
accent is the average log-likelihood of what they said, turned into shares
that add to 1 (a soft, deliberately cautious naive Bayes).
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from dialect_coaching.analyze import ClipAnalysis

SEED = Path(__file__).resolve().parents[2] / "web" / "seed_data" / "accent_profiles.json"
ALPHA = 2.0        # smoothing weight toward the pooled average
MIN_KEY_N = 5      # a sound is used only when every measured baseline has this many examples
SHARPNESS = 12.0
CLIP = 1.0         # largest log-likelihood ratio one sound can contribute   # scales the per-token log-likelihood before softmax


def _norm(h: str) -> str:
    return h.replace("ː", "") if h != "∅" else h


def _keys(slot) -> list[str]:
    return [f"{slot.kind}:{slot.key}", f"ref:{slot.ref.replace('ː', '')}"]


@dataclass
class Baseline:
    name: str
    kind: str                       # "measured" or "textbook"
    source: str                     # where it came from, for the report
    speakers: int = 0
    tokens: int = 0
    dist: dict[str, dict[str, float]] = field(default_factory=dict)   # key -> heard -> count or prob
    mass: dict[str, float] = field(default_factory=dict)              # textbook: share the patterns cover

    def to_json(self) -> dict:
        return self.__dict__

    @classmethod
    def from_json(cls, d: dict) -> "Baseline":
        return cls(**d)


# ---------------------------------------------------------------- building baselines

def speaker_words(clip: ClipAnalysis, speaker: str | None):
    return [w for w in clip.words if speaker is None or w.speaker == speaker]


def measured_baseline(name: str, members: list[tuple[ClipAnalysis, str | None]], source: str) -> Baseline:
    dist: dict[str, Counter] = defaultdict(Counter)
    tokens = 0
    for clip, sp in members:
        for w in speaker_words(clip, sp):
            for s in w.slots:
                h = _norm(s.actual)
                for k in _keys(s):
                    dist[k][h] += 1
                tokens += 1
    return Baseline(name, "measured", source, len(members), tokens, {k: dict(v) for k, v in dist.items()})


def textbook_baselines(path: Path = SEED) -> list[Baseline]:
    out = []
    for p in json.loads(path.read_text()):
        dist, mass = {}, {}
        for pat in p.get("patterns", []):
            k = "ref:" + pat["expected_phone"].replace("ː", "")
            act = pat["actual_phone"].replace("ː", "").replace("Ø", "∅")
            f = float(pat.get("frequency", 0.7))
            dist.setdefault(k, {})[act] = dist.get(k, {}).get(act, 0) + f
            mass[k] = min(1.0, mass.get(k, 0) + f)
        out.append(Baseline(p["name"], "textbook", "seed accent profile (textbook values, not measured)",
                            0, 0, dist, mass))
    return out


def baselines_from_tags(tags: list[dict], analyses: dict[str, ClipAnalysis], source: str) -> list[Baseline]:
    """tags: [{"sample_id", "speaker", "accent"}] for speakers a person confirmed."""
    by: dict[str, list] = defaultdict(list)
    for t in tags:
        a = analyses.get(t["sample_id"])
        if a:
            by[t["accent"]].append((a, t.get("speaker")))
    return [measured_baseline(name, m, source) for name, m in by.items()]


def baseline_from_speech_accent_archive(name: str, birthplace: str, work: Path, limit: int = 8,
                                        whisper: str = "small", log=print) -> Baseline:
    """Analyse Speech Accent Archive English speakers whose birthplace matches
    (e.g. 'philadelphia', 'england'). Each recording is one tagged speaker."""
    from dialect_coaching.analyze import analyze_clip
    from dialect_coaching.clips import fetch_window
    from web.services import speech_accent_archive as saa

    langs = [u for u, n in saa._get_language_list() if n.strip().lower() == "english"]
    members = []
    listing = saa._list_samples(langs[0]) if langs else []
    # the listing already names each speaker's birthplace: only open the matches
    candidates = [u for u, summary in listing if re.search(birthplace, summary, re.I)] if listing else \
        (saa._get_speakers_for_language(langs[0]) if langs else [])
    log(f"[baseline {name}] {len(candidates)} Speech Accent Archive English speakers born in /{birthplace}/")
    for detail in candidates:
        if len(members) >= limit:
            break
        try:
            d = saa._get_speaker_detail(detail)
        except Exception:
            continue
        if not re.search(birthplace, d.get("birthplace", ""), re.I) or not d.get("audio_url"):
            continue
        sid = f"saa{d['speaker_id']}"
        aj = work / "baselines" / "saa" / f"{sid}.json"
        if aj.exists():
            a = ClipAnalysis.load(aj)
        else:
            wav = fetch_window(d["audio_url"], work / "baselines" / "saa" / f"{sid}.wav", 0, 60)
            a = analyze_clip(wav, sid, name, whisper_size=whisper,
                             source={"title": f"Speech Accent Archive {sid}", "url": f"https://accent.gmu.edu/{detail}",
                                     "license": "Speech Accent Archive, for research use", "why": d.get("birthplace", "")})
            aj.parent.mkdir(parents=True, exist_ok=True)
            aj.write_text(a.to_json())
        log(f"[baseline {name}] {sid} {d.get('birthplace')}: {len(a.words)} words")
        members.append((a, None))
    return measured_baseline(name, members, f"Speech Accent Archive, {len(members)} speakers born in {birthplace}")


def add_into(base: Baseline, extra: Baseline) -> Baseline:
    """Pool a second measured baseline into one of the same accent."""
    for k, d in extra.dist.items():
        tgt = base.dist.setdefault(k, {})
        for h, n in d.items():
            tgt[h] = tgt.get(h, 0) + n
    base.speakers += extra.speakers
    base.tokens += extra.tokens
    base.source = f"{base.source}; {extra.source}"
    return base


def accent_renames(corrections: dict) -> dict[str, str | None]:
    """The coach's accent edits (corrections["accents"], one per slug:
    {label, name, note, custom, deleted}) as old label -> new name, or None
    when she deleted the accent."""
    out: dict[str, str | None] = {}
    for slug, a in (corrections.get("accents") or {}).items():
        if not a:
            continue
        label = a.get("label") or slug
        out[label] = None if a.get("deleted") else (a.get("name") or label)
    return out


def rename_accent(label: str | None, renames: dict[str, str | None]) -> str | None:
    """Follow renames (also chains, A -> B -> C); None if deleted."""
    seen = set()
    while label in renames and label not in seen:
        seen.add(label)
        new = renames[label]
        if new is None or new == label:
            return new
        label = new
    return label


def deleted_samples(corrections: dict) -> set[str]:
    """Sample ids the coach deleted in the library (edits/<id>.deleted)."""
    return {sid for sid, ed in (corrections.get("samples") or {}).items() if ed and ed.get("deleted")}


def rename_baselines(bs: list[Baseline], renames: dict[str, str | None]) -> list[Baseline]:
    """Apply the coach's accent renames and deletions to baselines; baselines
    that end up with the same name are pooled."""
    out: dict[str, Baseline] = {}
    for b in bs:
        name = rename_accent(b.name, renames)
        if name is None:
            continue
        b.name = name
        if name not in out:
            out[name] = b
        elif out[name].kind == b.kind == "measured":
            out[name] = add_into(out[name], b)
        elif b.kind == "measured":  # a measured baseline beats a textbook one
            out[name] = b
    return list(out.values())


def apply_corrections(samples: list[ClipAnalysis], corrections: dict) -> list[dict]:
    """Apply the coach's edits from the clip library (corrections.json:
    {"samples": {id: {accent, speaker_of_word, speaker_accent, names, ...}}}).
    Her word-to-speaker moves override the diarizer, her sample tag replaces
    "searched as", and her speaker accents are returned as trusted tags."""
    from dialect_coaching.speakers import resummarise
    tags = []
    renames = accent_renames(corrections)
    by_id = {c.clip_id: c for c in samples}
    for sid, ed in (corrections.get("samples") or {}).items():
        c = by_id.get(sid)
        if not c or not ed or ed.get("deleted"):
            continue
        moves = ed.get("speaker_of_word") or {}
        for i, sp in moves.items():
            i = int(i)
            if 0 <= i < len(c.words):
                c.words[i].speaker = sp
        if moves or ed.get("names"):
            resummarise(c)
            for sp in c.speakers:
                if (ed.get("names") or {}).get(sp["id"]):
                    sp["name"] = ed["names"][sp["id"]]
        if ed.get("accent") and rename_accent(ed["accent"], renames):
            c.searched_as = rename_accent(ed["accent"], renames)
        for spk, acc in (ed.get("speaker_accent") or {}).items():
            acc = rename_accent(acc, renames) if acc else None
            if acc:
                tags.append({"sample_id": sid, "speaker": spk, "accent": acc})
    return tags


def save_baselines(bs: list[Baseline], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([b.to_json() for b in bs], ensure_ascii=False, indent=1))


def load_baselines(path: Path) -> list[Baseline]:
    return [Baseline.from_json(d) for d in json.loads(path.read_text())] if path.exists() else []


def merge(measured: list[Baseline], textbook: list[Baseline]) -> list[Baseline]:
    """Use measured baselines only, once there are at least two: textbook
    profiles are too coarse to compete fairly with measured ones (in a test,
    17 textbook profiles labelled nearly everyone Boston or General American).
    Textbook profiles are the fallback when fewer than two are measured."""
    if len(measured) >= 2:
        return measured
    names = {b.name for b in measured}
    return measured + [b for b in textbook if b.name not in names]


# ---------------------------------------------------------------- classifying

def ev_placeholder() -> list:
    return []


class Classifier:
    def __init__(self, baselines: list[Baseline], pool: list[ClipAnalysis]):
        self.baselines = baselines
        bg: dict[str, Counter] = defaultdict(Counter)
        for c in pool:
            for w in c.words:
                for s in w.slots:
                    for k in _keys(s):
                        bg[k][_norm(s.actual)] += 1
        self.bg = {k: (v, sum(v.values())) for k, v in bg.items()}
        # Measured baselines are compared on equal terms: per sound, every
        # baseline gets the same weight of evidence (the smallest one's count)
        # and the same prior (the baselines pooled, each counted equally).
        # Without this, a small baseline (4 Philadelphia readers) is shrunk
        # toward the average and wins by being average, and baselines read
        # aloud are judged against conversation rather than against each other.
        meas = [b for b in baselines if b.kind == "measured"]
        self.eq: dict[str, tuple[float, dict[str, float]]] = {}
        if len(meas) >= 2:
            for k in set.intersection(*(set(b.dist) for b in meas)):
                ns = [sum(b.dist[k].values()) for b in meas]
                if min(ns) < MIN_KEY_N:
                    continue
                vocab = set().union(*(b.dist[k] for b in meas))
                prior = {h: (sum(b.dist[k].get(h, 0) / n for b, n in zip(meas, ns)) / len(meas)) for h in vocab}
                self.eq[k] = (float(min(ns)), prior)

    def _p_bg(self, k: str, h: str) -> float:
        c, n = self.bg.get(k, (Counter(), 0))
        return (c[h] + 0.5) / (n + 0.5 * (len(c) + 1))

    def _p(self, b: Baseline, k: str, h: str) -> float:
        pb = self._p_bg(k, h)
        d = b.dist.get(k)
        if not d:
            return pb
        if b.kind == "textbook":  # pattern probabilities, the rest of the mass follows the average
            covered = b.mass.get(k, 0.0)
            return d.get(h, 0.0) + (1 - covered) * pb if h in d else max((1 - covered) * pb, 1e-4)
        if k in self.eq:
            return self._p_eq(b, k, h)
        n = sum(d.values())
        return (d.get(h, 0) + ALPHA * pb) / (n + ALPHA)

    def _prior(self, k: str, h: str) -> float:
        n_eff, prior = self.eq[k]
        v = len(prior) + 1
        return (prior.get(h, 0.0) * n_eff + 0.5) / (n_eff + 0.5 * v)

    def _p_eq(self, b: Baseline, k: str, h: str) -> float:
        n_eff, _ = self.eq[k]
        d = b.dist[k]
        f = d.get(h, 0) / sum(d.values())
        return (f * n_eff + ALPHA * self._prior(k, h)) / (n_eff + ALPHA)

    def classify(self, words, min_tokens: int = 15) -> dict:
        obs = [(k, _norm(s.actual), s) for w in words for s in w.slots for k in [f"{s.kind}:{s.key}", f"ref:{s.ref.replace('ː', '')}"]]
        n_tok = sum(len(w.slots) for w in words)
        if n_tok < min_tokens or not self.baselines:
            return {"accent": None, "accent_scores": [], "accent_evidence": [], "tokens": n_tok}
        ll = {b.name: 0.0 for b in self.baselines}
        per_key: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        for k, h, s in obs:
            for b in self.baselines:
                # each sound counts once per baseline: measured ones read lexical-set keys,
                # textbook ones read reference-phone keys
                if (b.kind == "textbook") != k.startswith("ref:"):
                    continue
                if self.eq and b.kind == "measured":
                    if k not in self.eq:
                        continue  # a sound some baseline has too few examples of
                    if h == "∅" and (s.kind == "vowel" or s.key == "TH"):
                        continue  # a vowel or th the recognizer missed: noise, not accent
                    # one sound can only move the verdict so far, so a rare
                    # recognition slip cannot outweigh the clear habits
                    v = max(-CLIP, min(CLIP, math.log(self._p_eq(b, k, h)) - math.log(self._prior(k, h))))
                else:
                    v = math.log(self._p(b, k, h)) - math.log(self._p_bg(k, h))
                ll[b.name] += v
                per_key[f"{s.kind}:{s.key}"][b.name] += v
        z = {n: SHARPNESS * v / max(n_tok, 1) for n, v in ll.items()}
        m = max(z.values())
        tot = sum(math.exp(v - m) for v in z.values())
        scores = sorted(({"label": n, "name": n, "score": round(math.exp(v - m) / tot, 3)} for n, v in z.items()),
                        key=lambda d: -d["score"])
        top, second = scores[0], scores[1] if len(scores) > 1 else None
        b_top = next(b for b in self.baselines if b.name == top["label"])
        n_bl = len(self.baselines)
        conf = ("solid" if n_tok >= 80 and top["score"] >= max(0.75, 2 / n_bl) and b_top.kind == "measured" else
                "fair" if n_tok >= 30 and top["score"] >= min(0.6, 1.5 / n_bl) else "thin")
        heard: dict[str, Counter] = defaultdict(Counter)
        for w in words:
            for s in w.slots:
                heard[f"{s.kind}:{s.key}"][_norm(s.actual)] += 1
        ev = []
        if second:
            for k, d in per_key.items():
                gap = d[top["label"]] - d[second["label"]]
                if gap > 0:
                    h, n = heard[k].most_common(1)[0]
                    ev.append({"key": k.split(":", 1)[1], "heard": h, "n": sum(heard[k].values()),
                               "favours": top["label"], "weight": round(gap, 2)})
            ev = sorted(ev, key=lambda e: -e["weight"])[:5]
        # a weak "best of a bad lot" is not an accent: below the bar, say so
        bar = max(0.5, 1.5 / n_bl)
        if top["score"] < bar:
            accent = {"label": "Unclassified", "name": "Unclassified", "score": top["score"], "confidence": "thin",
                      "tokens": n_tok, "runner_up": None, "best_guess": top, "method": "below threshold",
                      "baseline": f"no baseline above {bar:.2f}"}
            return {"accent": accent, "accent_scores": scores[:6], "accent_evidence": ev_placeholder(), "tokens": n_tok}
        accent = {"label": top["label"], "name": top["label"], "score": top["score"], "confidence": conf,
                  "tokens": n_tok, "runner_up": second, "method": "baseline likelihood (lexical sets + consonant habits)",
                  "baseline": b_top.source}
        return {"accent": accent, "accent_scores": scores[:6], "accent_evidence": ev, "tokens": n_tok}


def classify_sample(clip: ClipAnalysis, clf: Classifier, min_seconds: float = 30, min_words: int = 100) -> ClipAnalysis:
    """Write accent fields into each of clip.speakers (null accent when too short)."""
    if not getattr(clip, "searched_as", None):
        clip.searched_as = clip.label
    sps = clip.speakers or [{"id": None, "seconds": clip.duration, "words": len(clip.words)}]
    from dialect_coaching.speakers import is_english
    for sp in sps:
        lang = sp.get("language") or ({"code": clip.language, "prob": clip.language_prob or 1} if clip.language else None)
        if not is_english(lang):
            sp["accent"], sp["accent_scores"], sp["accents"], sp["accent_evidence"] = None, [], [], []
            sp["excluded"] = f"not English ({lang['code']}): accents are only classified in English"
            continue
        words = speaker_words(clip, sp["id"])
        r = clf.classify(words)
        enough = sp.get("seconds", 0) >= min_seconds or sp.get("words", 0) >= min_words
        sp["accent"] = r["accent"] if enough else None
        sp["accent_scores"] = sp["accents"] = r["accent_scores"]
        sp["accent_evidence"] = r["accent_evidence"]
    if not clip.speakers:
        clip.speakers = sps
    return clip


def accents_index(samples: list[ClipAnalysis], baselines: list[Baseline]) -> dict:
    idx: dict[str, list] = defaultdict(list)
    for c in samples:
        for sp in c.speakers or []:
            a = sp.get("accent")
            if a and a["label"] != "Unclassified":
                idx[a["label"]].append({"sample_id": c.clip_id, "speaker": sp["id"], "score": a["score"],
                                        "confidence": a["confidence"], "seconds": sp.get("seconds"),
                                        "searched_as": getattr(c, "searched_as", c.label)})
    for v in idx.values():
        v.sort(key=lambda d: -d["score"])
    return {"baselines": [{"label": b.name, "kind": b.kind, "source": b.source, "speakers": b.speakers,
                           "tokens": b.tokens} for b in baselines],
            "accents": dict(sorted(idx.items(), key=lambda kv: -len(kv[1])))}
