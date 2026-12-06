"""Offline check of the clip library builder on the committed trial analyses.

Audio is not in the repo, so placeholder MP3s stand in; this checks the
transcript lines, timings, accent scores and clip status, not the audio.
"""
import json
import tempfile
from pathlib import Path

from dialect_coaching.library import build

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "trials" / "results" / "rp_to_philadelphia"


def test_library_from_trial():
    cfg = json.loads((ROOT / "trials" / "rp_to_philadelphia.json").read_text())
    out = Path(tempfile.mkdtemp())
    (out / "audio").mkdir()
    for a in (RES / "analysis").glob("*.json"):
        (out / "audio" / f"{a.stem}.mp3").write_bytes(b"x")
    build(RES, out, cfg, title="test")
    lib = json.loads((out / "library.json").read_text())
    assert lib["accents"] == ["Posh British (RP)", "Philadelphian"]
    assert (out / "index.html").read_text().startswith("<!DOCTYPE html>")
    assert len(lib["clips"]) >= 20
    statuses = {c["status"] for c in lib["clips"]}
    assert "used" in statuses and statuses <= {"used", "dropped", "extra"}
    for c in lib["clips"]:
        assert c["target"] and 0 <= c["target"]["score"] <= 1
        words = c["words"]
        assert words and all(w["s"] <= w["e"] for w in words)
        assert all(words[i]["s"] <= words[i + 1]["s"] for i in range(len(words) - 1))
        sents = c["sentences"]
        assert sents[0]["a"] == 0 and sents[-1]["b"] == len(words) - 1
        assert all(sents[i]["b"] + 1 == sents[i + 1]["a"] for i in range(len(sents) - 1))
        assert all(words[s["b"]]["w"].rstrip('"\u201d)')[-1:] in ".?!\u2026" for s in sents)
        assert c["paras"][0] == 0 and c["ref"] >= 1
    assert all(s["n"] == i + 1 for i, s in enumerate(lib["sources"]))



def test_library_speakers():
    """Words labelled by speaker (speakers.label_speakers) split sentences at turns
    and get their own accent scores."""
    work = Path(tempfile.mkdtemp())
    (work / "analysis").mkdir()
    src = json.loads((RES / "analysis" / "1f0973ee2e.json").read_text())
    for i, w in enumerate(src["words"]):
        w["speaker"] = "S2" if (i // 25) % 3 == 1 else "S1"
    (work / "analysis" / "1f0973ee2e.json").write_text(json.dumps(src))
    out = work / "lib"
    (out / "audio").mkdir(parents=True)
    (out / "audio" / "1f0973ee2e.mp3").write_bytes(b"x")
    build(work, out, json.loads((ROOT / "trials" / "rp_to_philadelphia.json").read_text()))
    c = json.loads((out / "library.json").read_text())["clips"][0]
    assert [s["id"] for s in c["speakers"]] == ["S1", "S2"]
    assert all(s["target"] is not None for s in c["speakers"])
    assert all(len({c["words"][i].get("sp") for i in range(s["a"], s["b"] + 1)}) == 1 for s in c["sentences"])


if __name__ == "__main__":
    test_library_from_trial()
    test_library_speakers()
    print("ok")
