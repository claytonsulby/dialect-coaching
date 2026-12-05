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
    assert statuses == {"used", "dropped", "extra"}
    for c in lib["clips"]:
        assert c["target"] and 0 <= c["target"]["score"] <= 1
        words = [w for l in c["lines"] for w in l["words"]]
        assert words and all(w["s"] <= w["e"] for w in words)
        assert all(words[i]["s"] <= words[i + 1]["s"] for i in range(len(words) - 1))
        assert all(len(l["words"]) <= 16 for l in c["lines"])


if __name__ == "__main__":
    test_library_from_trial()
    print("ok")
