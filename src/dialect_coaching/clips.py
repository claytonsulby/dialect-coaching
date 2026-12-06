"""Goal 1: find accent audio in sources that are not labelled by accent.

Accent corpora (Speech Accent Archive, Common Voice) are small and read
speech. Real conversational audio sits in oral history collections, local
radio and podcasts, filed by place and topic, not by accent. This module
searches those by place-and-context queries, pulls a short window of audio
from each hit, and leaves scoring to the analysis step (compare.accent_match).

Sources (all public, no API key):
- Internet Archive  (oral histories, old radio, lectures, local podcasts)
- Library of Congress audio  (American Folklife Center oral histories)
- Podcasts via the iTunes Search API + RSS enclosures
- Wikimedia Commons audio files
"""
from __future__ import annotations

import json
import re
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path

import requests

UA = {"User-Agent": "dialect-coaching/0.1 (accent research tool)"}
TIMEOUT = 30


@dataclass
class Candidate:
    source: str
    title: str
    url: str            # page a person can open
    audio_url: str      # direct media URL
    license: str = ""
    description: str = ""
    why: str = ""       # which query found it
    extra: dict = field(default_factory=dict)


# ---------------------------------------------------------------- query ideas

QUERY_TEMPLATES = [
    "{place} oral history", "{place} oral history interview", "{place} neighborhood memories",
    "{place} local radio interview", "{place} podcast",
]


def queries_for(place: str, extra_terms: list[str] | None = None) -> list[str]:
    qs = [t.format(place=place) for t in QUERY_TEMPLATES] if place else []
    return qs + list(extra_terms or [])


# ---------------------------------------------------------------- sources

def search_internet_archive(query: str, rows: int = 10) -> list[Candidate]:
    r = requests.get("https://archive.org/advancedsearch.php", headers=UA, timeout=TIMEOUT, params={
        # Match the query in title or subject only: a bare query matches long
        # descriptions and returns unrelated radio dumps.
        "q": f"(title:({query}) OR subject:({query})) AND mediatype:audio", "fl[]": ["identifier", "title", "description", "licenseurl"],
        "rows": rows, "output": "json", "sort[]": "downloads desc"})
    r.raise_for_status()
    out = []
    for d in r.json().get("response", {}).get("docs", []):
        ident = d["identifier"]
        try:
            meta = requests.get(f"https://archive.org/metadata/{ident}", headers=UA, timeout=TIMEOUT).json()
        except Exception:
            continue
        files = [f for f in meta.get("files", []) if f.get("name", "").lower().endswith(".mp3")]
        if not files:
            continue
        f = files[0]
        desc = d.get("description") or ""
        if isinstance(desc, list):
            desc = " ".join(desc)
        out.append(Candidate("Internet Archive", str(d.get("title", ident)),
                             f"https://archive.org/details/{ident}",
                             f"https://archive.org/download/{ident}/{requests.utils.quote(f['name'])}",
                             d.get("licenseurl", "") or "See item page for rights",
                             re.sub(r"<[^>]+>", " ", desc)[:400], why=query))
    return out


def search_loc(query: str, rows: int = 10) -> list[Candidate]:
    r = requests.get("https://www.loc.gov/audio/", headers=UA, timeout=TIMEOUT,
                     params={"q": query, "fo": "json", "c": rows})
    r.raise_for_status()
    out = []
    for it in r.json().get("results", []):
        media = [u for res in it.get("resources", []) for u in ([res.get("audio")] if res.get("audio") else [])]
        if not media:
            continue
        out.append(Candidate("Library of Congress", it.get("title", ""), it.get("url", ""), media[0],
                             "; ".join(it.get("rights", []) if isinstance(it.get("rights"), list) else [str(it.get("rights", ""))]),
                             " ".join(it.get("description", []) or [])[:400], why=query))
    return out


def search_podcasts(term: str, shows: int = 5, episodes: int = 3) -> list[Candidate]:
    r = requests.get("https://itunes.apple.com/search", headers=UA, timeout=TIMEOUT,
                     params={"term": term, "media": "podcast", "limit": shows})
    r.raise_for_status()
    out = []
    for show in r.json().get("results", []):
        feed = show.get("feedUrl")
        if not feed:
            continue
        try:
            root = ET.fromstring(requests.get(feed, headers=UA, timeout=TIMEOUT).content)
        except Exception:
            continue
        for item in root.iter("item"):
            enc = item.find("enclosure")
            if enc is None or "audio" not in (enc.get("type") or "audio"):
                continue
            out.append(Candidate("Podcast", f"{show.get('collectionName')}: {item.findtext('title', '')}",
                                 item.findtext("link") or show.get("collectionViewUrl", ""), enc.get("url"),
                                 "Podcast episode, all rights reserved by the publisher; short excerpts for study",
                                 re.sub(r"<[^>]+>", " ", item.findtext("description", ""))[:400], why=term))
            if sum(1 for c in out if c.title.startswith(str(show.get("collectionName")))) >= episodes:
                break
    return out


def search_commons(query: str, rows: int = 10) -> list[Candidate]:
    r = requests.get("https://commons.wikimedia.org/w/api.php", headers=UA, timeout=TIMEOUT, params={
        "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
        "gsrsearch": f"{query} filetype:audio", "gsrlimit": rows,
        "prop": "imageinfo", "iiprop": "url|extmetadata"})
    r.raise_for_status()
    out = []
    for p in (r.json().get("query", {}).get("pages", {}) or {}).values():
        ii = (p.get("imageinfo") or [{}])[0]
        meta = ii.get("extmetadata", {})
        out.append(Candidate("Wikimedia Commons", p.get("title", ""), ii.get("descriptionurl", ""), ii.get("url", ""),
                             meta.get("LicenseShortName", {}).get("value", ""),
                             re.sub(r"<[^>]+>", " ", meta.get("ImageDescription", {}).get("value", ""))[:400], why=query))
    return out


SOURCES = {"archive": search_internet_archive, "loc": search_loc, "podcast": search_podcasts, "commons": search_commons}


def find_candidates(place: str, sources: list[str] | None = None, extra_terms: list[str] | None = None,
                    per_query: int = 5) -> list[Candidate]:
    """Search every (query, source) pair, then interleave the hit lists
    round-robin so a cap on candidates samples every query, not just the first."""
    buckets: list[list[Candidate]] = []
    for q in queries_for(place, extra_terms):
        for name in sources or list(SOURCES):
            try:
                buckets.append(SOURCES[name](q, per_query))
            except Exception as e:  # one dead source should not stop the search
                print(f"[clips] {name} '{q}': {e}", flush=True)
    seen, out = set(), []
    for i in range(max((len(b) for b in buckets), default=0)):
        for b in buckets:
            if i < len(b) and b[i].audio_url and b[i].audio_url not in seen:
                seen.add(b[i].audio_url)
                out.append(b[i])
    return out


# ---------------------------------------------------------------- download

def fetch_window(audio_url: str, dest: str | Path, start: float = 60.0, duration: float = 90.0) -> Path:
    """Pull [start, start+duration] of a remote file as 16 kHz mono WAV.
    Skipping the first minute avoids intros, music and announcers."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", str(start), "-t", str(duration),
                    "-user_agent", UA["User-Agent"], "-i", audio_url, "-ac", "1", "-ar", "16000", str(dest)],
                   check=True, timeout=600)
    return dest


def save_candidates(cands: list[Candidate], path: str | Path) -> None:
    Path(path).write_text(json.dumps([asdict(c) for c in cands], indent=1, ensure_ascii=False))
