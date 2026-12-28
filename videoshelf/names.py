"""Series, season and episode numbers from file and folder names.

Recognised, in this order (case doesn't matter):

- ``S01E02``, ``s1e2``, ``S01.E02``, ``S01E01-E02`` / ``S01E01E02`` (a file holding two episodes)
- ``1x02``
- a date, for daily shows: ``2024-05-01`` / ``2024.05.01``
- anime absolute numbering: ``[Group] Show - 02 [1080p]``, ``Show - 102v2``, ``Show Episode 5``,
  ``Show Ep 05``, ``Show E05``

A name nothing matches gets no number: the library lists it under "Other" in its series, never drops it.
"""

from __future__ import annotations

import re

SEASON_DIR = re.compile(r"^(?:season|series|s)[ ._-]*(\d{1,3})$", re.I)
SPECIALS_DIR = re.compile(r"^(?:specials?|extras?|ova|ovas|sp)$", re.I)

_SE = re.compile(
    r"(?<![a-z0-9])s(\d{1,3})[ ._-]?e(\d{1,4})(?:(?:[ ._]?-[ ._]?e?|e)(\d{1,4})(?![0-9a-z]))?(?![0-9])", re.I
)
_X = re.compile(r"(?<![a-z0-9])(\d{1,2})x(\d{2,3})(?![0-9a-z])", re.I)
_DATE = re.compile(r"(?<!\d)((?:19|20)\d\d)[-. ](0[1-9]|1[0-2])[-. ](0[1-9]|[12]\d|3[01])(?!\d)")
_EPWORD = re.compile(r"(?<![a-z])(?:episode|ep|e)[ ._-]?(\d{1,4})(?:v\d)?(?![0-9])", re.I)
_DASH_NUM = re.compile(r"\s-\s(\d{1,4})(?:v\d)?(?=\s|$|[\[(])")
_BRACKETS = re.compile(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}")
# Release tags that end a title ("Show - 02 - Title 1080p WEB x264").
_TAGS = re.compile(
    r"(?<![a-z0-9])(?:2160p|1080p|1080i|720p|576p|480p|4k|uhd|hdr|hdr10|dv|web(?:-?dl|rip)?|bluray|blu-ray|"
    r"bdrip|brrip|dvdrip|hdtv|x264|x265|h\.?264|h\.?265|hevc|avc|10bit|8bit|aac|ac3|eac3|dts|flac|opus|"
    r"proper|repack|remux|multi|dual[ ._-]?audio)(?![a-z0-9])",
    re.I,
)
_YEAR = re.compile(r"[\[(]((?:19|20)\d\d)[\])]")
_SEP = re.compile(r"[._]+")
_DOTS = str.maketrans("._", "  ")


def tidy(text: str) -> str:
    """Dots and underscores to spaces, brackets and release tags dropped, spaces squeezed."""
    text = _BRACKETS.sub(" ", text)
    if " " not in text.strip() or text.count(".") >= 2:  # "Show.Name.S01E02": dots are spaces
        text = _SEP.sub(" ", text)
    else:
        text = text.replace("_", " ")
    m = _TAGS.search(text)
    if m:
        text = text[: m.start()]
    return re.sub(r"\s+", " ", text).strip(" -–—.,")


def year_of(name: str) -> int | None:
    """The year in brackets in a folder's or file's name: ``Show (2019)``."""
    m = _YEAR.search(name)
    return int(m.group(1)) if m else None


def season_of_dir(name: str) -> int | None:
    """``Season 1`` / ``S01`` / ``Series 2`` → its number, ``Specials`` → 0, else None."""
    m = SEASON_DIR.match(name.strip())
    if m:
        return int(m.group(1))
    if SPECIALS_DIR.match(name.strip()):
        return 0
    return None


def parse(stem: str) -> dict:
    """What a file's name (without its extension) says.

    Returns ``season``, ``episode``, ``episode_end`` (a file with two episodes), ``air_date``
    (YYYY-MM-DD), ``show`` (the name before the number, tidied; '' when none) and ``title`` (the
    episode title after it, tidied; '' when none). Missing numbers are None.
    """
    out = {"season": None, "episode": None, "episode_end": None, "air_date": "", "show": "", "title": ""}
    m = _SE.search(stem)
    if m:
        out["season"], out["episode"] = int(m.group(1)), int(m.group(2))
        if m.group(3) and int(m.group(3)) > out["episode"]:
            out["episode_end"] = int(m.group(3))
    else:
        m = _X.search(stem)
        if m:
            out["season"], out["episode"] = int(m.group(1)), int(m.group(2))
        else:
            m = _DATE.search(stem)
            if m:
                out["air_date"] = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
            else:
                m = _absolute(stem)
                if m:
                    out["episode"] = int(m.group(1))
    if m:
        out["show"] = tidy(stem[: m.start()])
        out["title"] = tidy(stem[m.end() :])
    else:
        out["show"] = tidy(stem)
    return out


def _absolute(stem: str) -> re.Match | None:
    """Anime-style numbering. Brackets ([Group], [1080p], (2019)) are blanked first, keeping
    positions, so a resolution or a CRC is never taken for an episode number."""
    blanked = _BRACKETS.sub(lambda b: " " * len(b.group(0)), stem)
    flat = blanked if " " in blanked.strip() else blanked.translate(_DOTS)  # same length
    return _DASH_NUM.search(flat) or _EPWORD.search(flat)
