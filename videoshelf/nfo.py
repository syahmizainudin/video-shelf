"""Kodi ``.nfo`` files: ``tvshow.nfo`` in a series folder, ``<video name>.nfo`` next to an episode.

They are XML written by other tools (Kodi, Sonarr, tinyMediaManager), so they are read carefully: at
most ``NFO_MAX`` bytes, nothing with a DOCTYPE or an entity declaration (no entity expansion at all),
and only the plain text of a few known elements. Some tools append a URL line after the XML; anything
after the root element's end is ignored. A file that doesn't parse gives nothing, never an error.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

NFO_MAX = 256 * 1024
TEXT_MAX = 4000  # characters kept of a plot
_YEAR = re.compile(r"\b(19|20)\d\d\b")


def _root(path: Path, tag: str) -> ET.Element | None:
    try:
        if not path.is_file() or path.stat().st_size > NFO_MAX:
            return None
        text = path.read_bytes().decode("utf-8-sig", "replace")
    except OSError:
        return None
    if re.search(r"<!(DOCTYPE|ENTITY)", text, re.I):
        return None
    end = text.find(f"</{tag}>")
    if end < 0:
        return None
    try:
        root = ET.fromstring(text[: end + len(tag) + 3].strip())
    except ET.ParseError:
        return None
    return root if root.tag == tag else None


def _text(root: ET.Element, name: str, limit: int = 300) -> str:
    el = root.find(name)
    return (el.text or "").strip()[:limit] if el is not None and el.text else ""


def _int(text: str) -> int | None:
    return int(text) if text.isdigit() and len(text) <= 5 else None


def read_show(folder: Path) -> dict:
    """``title``, ``year``, ``plot``, ``genres`` from ``tvshow.nfo`` ({} when there is none)."""
    root = _root(Path(folder) / "tvshow.nfo", "tvshow")
    if root is None:
        return {}
    year = _int(_text(root, "year"))
    if year is None:
        m = _YEAR.search(_text(root, "premiered"))
        year = int(m.group(0)) if m else None
    genres = [(g.text or "").strip()[:40] for g in root.findall("genre") if g.text and g.text.strip()][:10]
    return {
        "title": _text(root, "title"),
        "year": year,
        "plot": _text(root, "plot", TEXT_MAX),
        "genres": genres,
    }


def read_episode(path: Path) -> dict:
    """``title``, ``plot``, ``aired`` and, when given, ``season`` and ``episode`` ({} when none)."""
    root = _root(Path(path), "episodedetails")
    if root is None:
        return {}
    out = {
        "title": _text(root, "title"),
        "plot": _text(root, "plot", TEXT_MAX),
        "aired": _text(root, "aired", 10),
    }
    for key in ("season", "episode"):
        v = _int(_text(root, key))
        if v is not None:
            out[key] = v
    return out
