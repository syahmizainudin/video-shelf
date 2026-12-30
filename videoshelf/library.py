"""The video library: folders to scan, the series, seasons and episodes in them, and progress per user.

**Layout.** A series is a folder directly under a library folder (``Root/Show/``). Seasons are its
``Season 1`` / ``S01`` / ``Specials`` subfolders, or the ``S01E02`` in a file's name, or none (anime
numbered 1, 2, 3…). Video files directly in a library folder are grouped into series by the show name
in their file names. Numbers come from ``names.parse``; a Kodi ``.nfo`` next to a file, or
``tvshow.nfo`` in the series folder, wins over the name.

**Never changes the user's video files.** Library folders are only read. What the library makes
(thumbnails, subtitles, their fonts, converted copies) goes in its own data folder, never next to a video.

**ffprobe** runs during a scan, for new and changed files only (a file is known by its path, size and
modification time), outside the database lock, with a timeout. A file ffprobe can't read is skipped
and counted, never stored half-known.

Removing a folder, or a file going missing, keeps its progress: the episode is marked missing and comes
back with it when found again.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from cbzwebp.core import natural_key, normalize_path

from . import names, nfo
from .convert import CACHE_BYTES, Converter
from .lookup import Lookup
from .remote import Remotes
from .probe import (
    PICTURE_SUBS,
    STYLED_SUBS,
    ProbeError,
    attachment_sizes,
    container_kind,
    run_ffprobe,
    summarize,
)

VIDEO_EXT = {".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".ts", ".m2ts", ".wmv", ".ogv"}
SUB_EXT = {".srt", ".vtt", ".ass", ".ssa"}
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp")
POSTER_NAMES = ("poster", "folder", "cover", "show")
SCAN_DEPTH = 6  # folders below a library folder searched for videos
SKIP_DIRS = {"sample", "samples", "@eadir", "$recycle.bin", "system volume information"}
WATCHED_AT = 0.9  # an episode counts as watched past this share of its length
CONTINUE_MAX = 20
IMAGE_MAX = 10 * 1024 * 1024  # bytes of one poster or thumbnail served
SUB_MAX = 5 * 1024 * 1024  # bytes of one subtitle file read
FONT_MAX = 40 * 1024 * 1024  # bytes of one font attached to a video (the big CJK ones are 10-25 MB)
FONTS_MAX = 100 * 1024 * 1024  # bytes of all of one video's fonts: the page loads them into memory
FONTS_COUNT = 100
FONT_MAGIC = (b"\x00\x01\x00\x00", b"OTTO", b"ttcf", b"true")  # TrueType, OpenType and collections
PICTURES_MAX = 200 * 1024 * 1024  # bytes of one picture subtitle track (a film's is 20-60 MB)
PICTURES_KEPT = 1024 * 1024 * 1024  # bytes of all of them in the data folder; the longest unused go first
FFMPEG_TIMEOUT = 300  # seconds for one subtitle extraction or thumbnail (a big file on a slow disk)
FFMPEG_AT_ONCE = 2  # thumbnails and subtitles made at the same time; a season page asks for many at once
THUMB_WIDTH = 480

LOOKED_UP = ", ".join(  # columns of lookups l, beside those of series s
    f"l.{c} AS l_{c}" for c in ("status", "provider", "picked", "data", "picture", "note", "checked_at")
)

MIGRATIONS = [
    """CREATE TABLE roots (id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, added_at REAL NOT NULL)""",
    """CREATE TABLE series (
           id INTEGER PRIMARY KEY,
           root_id INTEGER REFERENCES roots(id) ON DELETE SET NULL,
           key TEXT NOT NULL UNIQUE,         -- the series folder, or <root>/#<name> for loose files
           folder TEXT NOT NULL,             -- where tvshow.nfo and the poster are looked for
           title TEXT NOT NULL, year INTEGER, plot TEXT NOT NULL DEFAULT '',
           genres TEXT NOT NULL DEFAULT '[]',
           poster TEXT NOT NULL DEFAULT '',  -- a picture in folder, by file name
           missing INTEGER NOT NULL DEFAULT 0,
           added_at REAL NOT NULL, updated_at REAL NOT NULL)""",
    """CREATE TABLE episodes (
           id INTEGER PRIMARY KEY,
           series_id INTEGER NOT NULL REFERENCES series(id) ON DELETE CASCADE,
           path TEXT NOT NULL UNIQUE,
           size INTEGER NOT NULL, mtime REAL NOT NULL,
           season INTEGER, episode INTEGER, episode_end INTEGER,
           air_date TEXT NOT NULL DEFAULT '',
           title TEXT NOT NULL DEFAULT '', plot TEXT NOT NULL DEFAULT '',
           duration REAL NOT NULL DEFAULT 0,
           probe TEXT NOT NULL,              -- probe.summarize() as JSON
           sidecars TEXT NOT NULL DEFAULT '[]',  -- subtitle files next to it
           thumb TEXT NOT NULL DEFAULT '',   -- a picture next to it, by file name
           missing INTEGER NOT NULL DEFAULT 0,
           added_at REAL NOT NULL, updated_at REAL NOT NULL)""",
    """CREATE INDEX episodes_series ON episodes(series_id)""",
    """CREATE TABLE progress (
           user_id INTEGER NOT NULL,
           episode_id INTEGER NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
           position REAL NOT NULL DEFAULT 0, duration REAL NOT NULL DEFAULT 0,
           watched INTEGER NOT NULL DEFAULT 0,
           updated_at REAL NOT NULL,
           PRIMARY KEY (user_id, episode_id))""",
    """CREATE TABLE series_users (
           user_id INTEGER NOT NULL,
           series_id INTEGER NOT NULL REFERENCES series(id) ON DELETE CASCADE,
           favourite INTEGER NOT NULL DEFAULT 0,
           PRIMARY KEY (user_id, series_id))""",
    """ALTER TABLE series ADD COLUMN ids TEXT NOT NULL DEFAULT '{}'""",  # from tvshow.nfo: {"tmdb": "123"}
    # What was looked up online (lookup.py): a layer under the series and episodes tables, which every
    # scan writes anew from the files.
    """CREATE TABLE lookups (
           series_id INTEGER PRIMARY KEY REFERENCES series(id) ON DELETE CASCADE,
           status TEXT NOT NULL,             -- matched, unsure, none, error, off (a manager said so)
           provider TEXT NOT NULL DEFAULT '', ref TEXT NOT NULL DEFAULT '',
           picked INTEGER NOT NULL DEFAULT 0,  -- a manager chose it
           data TEXT NOT NULL DEFAULT '{}',
           episodes TEXT NOT NULL DEFAULT '{}',
           seasons TEXT NOT NULL DEFAULT '[]',  -- the seasons there were files for
           picture TEXT NOT NULL DEFAULT '',  -- in the data folder
           note TEXT NOT NULL DEFAULT '',
           checked_at REAL NOT NULL, fetched_at REAL NOT NULL DEFAULT 0)""",
]


def default_db() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "video-shelf" / "video.db"


def image_type(data: bytes) -> str | None:
    """The MIME type of a raster picture by its first bytes; None for anything else (SVG included)."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _inside(path: Path, top: Path) -> bool:
    try:
        return path.resolve().is_relative_to(top.resolve())
    except OSError:
        return False


def _sub_lang(stem: str, sub_stem: str) -> tuple[str, bool]:
    """``Show.S01E02.en.forced`` next to ``Show.S01E02`` → ("en", True)."""
    rest = sub_stem[len(stem) :].strip(" ._-").lower().split(".")
    forced = "forced" in rest
    lang = next((p for p in rest if p and p not in ("forced", "sdh", "cc", "default")), "")
    return lang[:20], forced


def episode_sort_key(e: dict) -> tuple:
    season = e["season"]
    s = 10**6 if season == 0 else (season if season is not None else 1)
    n = e["episode"] if e["episode"] is not None else 10**6
    return (s, e["air_date"] or "", n, natural_key(Path(e["path"]).name))


class Library:
    """``probe(path) -> summary`` defaults to ffprobe; tests pass their own.
    ``streams``, ``guest_streams``, ``cache_bytes`` and ``picture_height`` are the ``Converter``'s limits. ``lookup`` (``off``,
    ``anilist``, ``tmdb``, ``both``) and ``tmdb_key`` are ``Lookup``'s. ``remote_bytes`` is the space for
    videos a host has watched while they arrive (``Remotes``); 0 turns that off."""

    def __init__(
        self,
        db_path: str | Path,
        data_dir: str | Path | None = None,
        ffmpeg: str = "ffmpeg",
        ffprobe: str = "ffprobe",
        probe=None,
        streams: int = 1,
        guest_streams: int = 1,
        cache_bytes: int = CACHE_BYTES,
        picture_height: int = 720,
        lookup: str = "off",
        tmdb_key: str = "",
        remote_bytes: int = 0,
    ):
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.data_dir = Path(data_dir) if data_dir else path.parent / "video-shelf-data"
        self.ffmpeg, self.ffprobe = ffmpeg, ffprobe
        self.converter = Converter(
            self.data_dir / "converted", ffmpeg, streams, guest_streams, cache_bytes, ffprobe, picture_height
        )
        self.lookup = Lookup(self, lookup, tmdb_key)
        self._probe = probe or (lambda p: summarize(run_ffprobe(str(p), ffprobe)))
        self.remotes = Remotes(
            self.data_dir / "arriving", self._probe, VIDEO_EXT, remote_bytes, self._forget_remote
        )
        self._forget_remote()  # from before a restart
        self._lock = threading.RLock()
        self._scan_lock = threading.Lock()  # one scan at a time
        self._closed = False  # set by close(): a running scan stops at the next file
        self._ffmpeg_slots = threading.BoundedSemaphore(FFMPEG_AT_ONCE)
        self._making: dict[Path, list] = {}  # output file -> [lock, waiters], so one file is made once
        self._making_lock = threading.Lock()
        self.scan_status = {"running": False, "done": 0, "total": 0, "last": None}
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._migrate()
        self.lookup.drop_old()
        try:
            path.chmod(0o600)
        except OSError:
            pass

    def _migrate(self) -> None:
        with self._lock:
            have = self._db.execute("PRAGMA user_version").fetchone()[0]
            for i, step in enumerate(MIGRATIONS[have:], start=have + 1):
                self._db.execute("BEGIN")
                self._db.execute(step)
                self._db.execute(f"PRAGMA user_version = {i}")
                self._db.execute("COMMIT")

    def close(self) -> None:
        """Stops conversions and closes the database. A scan still running stops at its next file, and a request still
        running gets an error, never a half-written row."""
        self._closed = True
        self.remotes.close()
        self.converter.close()
        self.lookup.close()
        with self._lock:
            self._db.close()

    def _q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    # ------------------------------------------------------------ folders
    def roots(self, counts: bool = True) -> list[dict]:
        """The folders, with how many series and episodes each holds (``counts=False``: id and path
        only, cheap enough for a host's polled state)."""
        if not counts:
            return [dict(r) for r in self._q("SELECT id, path FROM roots ORDER BY path")]
        rows = self._q(
            """SELECT r.id, r.path,
                      (SELECT count(*) FROM series s WHERE s.root_id = r.id AND s.missing = 0) AS series,
                      (SELECT count(*) FROM episodes e JOIN series s ON s.id = e.series_id
                        WHERE s.root_id = r.id AND e.missing = 0) AS episodes
               FROM roots r ORDER BY r.path"""
        )
        return [dict(r) for r in rows]

    def root_ids(self) -> set[int]:
        """The folders' ids, without counts: cheap enough for every request (a host's ``visible``)."""
        return {r["id"] for r in self._q("SELECT id FROM roots")}

    def add_root(self, folder: str, scan: bool = True) -> dict:
        path = normalize_path(str(folder))
        if not path.is_dir():
            raise ValueError(f"not a folder: {path}")
        for r in self.roots():
            other = Path(r["path"])
            if path == other or other in path.parents or path in other.parents:
                raise ValueError(f"{path} overlaps the library folder {other}")
        with self._lock:
            self._db.execute("INSERT INTO roots(path, added_at) VALUES (?, ?)", (str(path), time.time()))
            root_id = self._db.execute("SELECT id FROM roots WHERE path = ?", (str(path),)).fetchone()[0]
        if scan:
            self.scan(root_id)
        return next(r for r in self.roots() if r["id"] == root_id)

    def remove_root(self, root_id: int) -> bool:
        """Forget a folder. Its series and episodes are marked missing; progress is kept."""
        with self._lock:
            self._db.execute("BEGIN")
            self._db.execute(
                "UPDATE episodes SET missing = 1 WHERE series_id IN (SELECT id FROM series WHERE root_id = ?)",
                (int(root_id),),
            )
            self._db.execute("UPDATE series SET missing = 1 WHERE root_id = ?", (int(root_id),))
            gone = self._db.execute("DELETE FROM roots WHERE id = ?", (int(root_id),)).rowcount
            self._db.execute("COMMIT")
            return bool(gone)

    # ------------------------------------------------------------ scanning
    def _walk(self, top: Path):
        """Video files under ``top``. Symlinks are followed only when they stay inside ``top``."""
        stack = [(top, 0)]
        while stack:
            d, depth = stack.pop()
            try:
                entries = list(os.scandir(d))
            except OSError:
                continue
            for e in entries:
                if e.name.startswith("."):
                    continue
                p = Path(e.path)
                try:
                    if e.is_symlink() and not _inside(p, top):
                        continue
                    if e.is_dir():
                        if depth < SCAN_DEPTH and e.name.lower() not in SKIP_DIRS:
                            stack.append((p, depth + 1))
                    elif e.is_file() and p.suffix.lower() in VIDEO_EXT:
                        if not p.stem.lower().endswith(("-sample", ".sample")):
                            yield p
                except OSError:
                    continue

    def _place(self, root: Path, file: Path) -> dict:
        """Where a file belongs: its series key, folder and name, and what its name says."""
        rel = file.relative_to(root)
        parsed = names.parse(file.stem)
        if len(rel.parts) >= 2:
            folder = root / rel.parts[0]
            key, title = str(folder), names.tidy(rel.parts[0]) or rel.parts[0]
            for part in rel.parts[1:-1]:
                season = names.season_of_dir(part)
                if season is not None:
                    if parsed["season"] is None or season == 0:
                        parsed["season"] = season
                    break
        else:
            show = parsed["show"] or file.stem
            folder, key, title = root, f"{root}/#{show.lower()}", show
        year = names.year_of(rel.parts[0])
        return {**parsed, "key": key, "folder": folder, "series_title": title, "series_year": year}

    def _sidecars(self, file: Path) -> tuple[list[dict], str]:
        """Subtitle files and a thumbnail next to a video, by file name."""
        subs, thumb = [], ""
        stem = file.stem
        try:
            entries = sorted(os.scandir(file.parent), key=lambda e: natural_key(e.name))
        except OSError:
            return subs, thumb
        for e in entries:
            if not e.name.startswith(stem) or e.name == file.name:
                continue
            p = Path(e.path)
            ext = p.suffix.lower()
            try:
                if not e.is_file() or (e.is_symlink() and not _inside(p, file.parent)):
                    continue
            except OSError:
                continue
            if ext in SUB_EXT:
                lang, forced = _sub_lang(stem, p.stem)
                subs.append({"file": e.name, "lang": lang, "forced": forced, "codec": ext[1:]})
            elif ext in IMAGE_EXT and p.stem in (stem, f"{stem}-thumb") and not thumb:
                thumb = e.name
        return subs, thumb

    @staticmethod
    def _poster(folder: Path) -> str:
        for n in POSTER_NAMES:
            for ext in IMAGE_EXT:
                p = folder / f"{n}{ext}"
                if p.is_file() and _inside(p, folder):
                    return p.name
        return ""

    def scan(self, root_id: int | None = None, files: list[Path] | None = None) -> dict:
        """Find videos in every folder (or one, or just ``files``). Returns counts: added, updated,
        missing, unreadable. ``files`` adds or refreshes only those and marks nothing missing."""
        with self._scan_lock:
            if files is not None:  # one new file (a download): the last full scan's status stays
                counts = self._scan(root_id, files, {"total": 0, "done": 0})
            else:
                self.scan_status.update(running=True, done=0, total=0)
                try:
                    counts = self._scan(root_id, files, self.scan_status)
                finally:
                    self.scan_status["running"] = False
                self.scan_status["last"] = counts
                self.lookup.drop_old()  # also with the lookup off, when no worker does it
        self.lookup.kick()
        return counts

    def _scan(self, root_id, files, status: dict) -> dict:
        counts = {"added": 0, "updated": 0, "missing": 0, "unreadable": 0}
        roots = [r for r in self.roots() if root_id is None or r["id"] == root_id]
        for r in roots:
            top = Path(r["path"])
            if files is not None:
                found = [
                    Path(f) for f in files if _inside(Path(f), top) and Path(f).suffix.lower() in VIDEO_EXT
                ]
                if not found:
                    continue
            else:
                found = list(self._walk(top))
            status["total"] += len(found)
            known = {
                row["path"]: row for row in self._q("SELECT id, path, size, mtime, missing FROM episodes")
            }
            rows, seen = [], set()
            for f in found:
                if self._closed:
                    return counts
                seen.add(str(f))
                try:
                    st = f.stat()
                except OSError:
                    counts["unreadable"] += 1
                    continue
                old = known.get(str(f))
                place = self._place(top, f)
                place["_path"] = str(f)
                subs, thumb = self._sidecars(f)
                if old is not None and old["size"] == st.st_size and old["mtime"] == st.st_mtime:
                    rows.append((place, None, st, subs, thumb))  # unchanged: names and sidecars only
                else:
                    try:
                        summary = self._probe(f)  # outside the lock: it can take a while
                    except ProbeError:
                        counts["unreadable"] += 1
                        status["done"] += 1
                        continue
                    rows.append((place, summary, st, subs, thumb))
                status["done"] += 1
            if self._closed:
                return counts
            self._store(r["id"], rows, counts, known)
            if files is None:
                with self._lock:
                    for path, row in known.items():
                        if path not in seen and not row["missing"] and _inside(Path(path), top):
                            self._db.execute("UPDATE episodes SET missing = 1 WHERE id = ?", (row["id"],))
                            counts["missing"] += 1
                    self._db.execute(
                        """UPDATE series SET missing = 1 WHERE root_id = ? AND missing = 0 AND NOT EXISTS
                           (SELECT 1 FROM episodes e WHERE e.series_id = series.id AND e.missing = 0)""",
                        (r["id"],),
                    )
        return counts

    def _store(self, root_id: int, rows: list, counts: dict, known: dict) -> None:
        now = time.time()
        series_info: dict[str, dict] = {}
        for place, *_ in rows:
            if place["key"] not in series_info:
                info = {
                    "title": place["series_title"],
                    "year": place["series_year"],
                    "plot": "",
                    "genres": [],
                    "ids": {},
                }
                if not place["key"].split("/")[-1].startswith("#"):
                    info.update({k: v for k, v in nfo.read_show(place["folder"]).items() if v})
                info["poster"] = self._poster(place["folder"]) if "/#" not in place["key"] else ""
                series_info[place["key"]] = info
        with self._lock:
            self._db.execute("BEGIN")
            try:
                ids = {}
                for key, info in series_info.items():
                    folder = next(p["folder"] for p, *_ in rows if p["key"] == key)
                    vals = (
                        info["title"],
                        info["year"],
                        info["plot"],
                        json.dumps(info["genres"]),
                        info["poster"],
                        json.dumps(info["ids"]),
                    )
                    cur = self._db.execute("SELECT id FROM series WHERE key = ?", (key,)).fetchone()
                    if cur:
                        self._db.execute(
                            """UPDATE series SET root_id = ?, folder = ?, title = ?, year = ?, plot = ?, genres = ?,
                               poster = ?, ids = ?, missing = 0, updated_at = ? WHERE id = ?""",
                            (root_id, str(folder), *vals, now, cur[0]),
                        )
                        ids[key] = cur[0]
                    else:
                        ids[key] = self._db.execute(
                            """INSERT INTO series(root_id, key, folder, title, year, plot, genres, poster, ids,
                               added_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                            (root_id, key, str(folder), *vals, now, now),
                        ).lastrowid
                for place, summary, st, subs, thumb in rows:
                    path = place["_path"]
                    ep = nfo.read_episode(Path(path).with_suffix(".nfo"))
                    fields = {
                        "series_id": ids[place["key"]],
                        "season": ep.get("season", place["season"]),
                        "episode": ep.get("episode", place["episode"]),
                        "episode_end": place["episode_end"],
                        "air_date": ep.get("aired") or place["air_date"],
                        "title": ep.get("title") or place["title"],
                        "plot": ep.get("plot", ""),
                        "sidecars": json.dumps(subs),
                        "thumb": thumb,
                    }
                    old = known.get(path)
                    if summary is not None:
                        fields.update(
                            size=st.st_size,
                            mtime=st.st_mtime,
                            duration=summary["duration"],
                            probe=json.dumps(summary),
                        )
                    if old is None:
                        cols = ["path", *fields, "added_at", "updated_at"]
                        self._db.execute(
                            f"INSERT INTO episodes({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                            (path, *fields.values(), now, now),
                        )
                        counts["added"] += 1
                    else:
                        sets = ", ".join(f"{k} = ?" for k in fields)
                        self._db.execute(
                            f"UPDATE episodes SET {sets}, missing = 0, updated_at = ? WHERE id = ?",
                            (*fields.values(), now, old["id"]),
                        )
                        if summary is not None or old["missing"]:
                            counts["updated"] += 1
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def scan_file(self, path: str | Path) -> dict:
        """Add or refresh one file (a finished download), if it is inside a library folder."""
        p = Path(path)
        for r in self.roots():
            if _inside(p, Path(r["path"])):
                return self.scan(r["id"], files=[p])
        return {"added": 0, "updated": 0, "missing": 0, "unreadable": 0}

    # ------------------------------------------------------------ reading
    @staticmethod
    def _series(row, user_row=None) -> dict:
        """A row of ``series`` joined with ``lookups``: what the files say, and below it what was looked
        up. The title is always the files'."""
        found = json.loads(row["l_data"] or "{}")
        return {
            "id": row["id"],
            "root_id": row["root_id"],
            "title": row["title"],
            "original": found.get("original", ""),
            "year": row["year"] or found.get("year"),
            "plot": row["plot"] or found.get("plot", ""),
            "genres": json.loads(row["genres"]) or found.get("genres", []),
            "has_poster": True,  # the poster falls back to an episode's thumbnail
            "poster_v": row["l_picture"] or "",  # part of its address, so a new one shows at once
            "credit": {"provider": row["l_provider"], "url": found["url"]} if found else None,
            "lookup": {  # for managers (VideoAPI._strip)
                "status": row["l_status"] or "",
                "title": found.get("title", ""),
                "picked": bool(row["l_picked"]),
                "note": row["l_note"] or "",
                "checked_at": row["l_checked_at"],
            },
            "folder": row["folder"],
            "favourite": bool(user_row["favourite"]) if user_row else False,
        }

    @staticmethod
    def _episode(row, prog=None) -> dict:
        probe = json.loads(row["probe"])
        p = Path(row["path"])
        return {
            "id": row["id"],
            "series_id": row["series_id"],
            "season": row["season"],
            "episode": row["episode"],
            "episode_end": row["episode_end"],
            "air_date": row["air_date"],
            "title": row["title"],
            "plot": row["plot"],
            "duration": row["duration"],
            "path": row["path"],
            "name": p.name,
            "container": container_kind(probe["container"], p.suffix),
            "video": probe["video"],
            "audio": probe["audio"],
            "subs": Library._subs(probe, json.loads(row["sidecars"])),
            "position": prog["position"] if prog else 0,
            "watched": bool(prog["watched"]) if prog else False,
        }

    @staticmethod
    def _subs(probe: dict, sidecars: list) -> list[dict]:
        """Subtitle tracks the page can offer: ``x<n>`` files next to the video, ``s<n>`` embedded."""
        out = []
        for i, s in enumerate(sidecars):
            out.append(
                {
                    "track": f"x{i}",
                    "lang": s["lang"],
                    "title": s["file"],
                    "forced": s["forced"],
                    "codec": s["codec"],
                    "text": True,
                    "styled": s["codec"] in STYLED_SUBS,
                    "picture": False,
                    "default": False,
                }
            )
        for i, s in enumerate(probe.get("subs", [])):
            out.append(
                {
                    "track": f"s{i}",
                    "lang": s["lang"],
                    "title": s["title"],
                    "forced": s["forced"],
                    "codec": s["codec"],
                    "text": s["text"],
                    "styled": s["codec"] in STYLED_SUBS,
                    "picture": s["codec"] in PICTURE_SUBS,
                    "default": s["default"],
                }
            )
        return out

    @staticmethod
    def _in(column: str, visible) -> tuple[str, tuple]:
        if visible is None:
            return "", ()
        ids = tuple(sorted(int(v) for v in visible))
        if not ids:
            return " AND 0", ()
        return f" AND {column} IN ({','.join('?' * len(ids))})", ids

    def series_list(self, user_id: int | None = None, visible=None, q: str = "") -> list[dict]:
        """Present series with episode counts and, for ``user_id``, favourite and watched counts.
        ``visible``: the library folder ids the user may see, or None for all."""
        where, args = self._in("s.root_id", visible)
        rows = self._q(
            f"""SELECT s.*, {LOOKED_UP}, count(e.id) AS episodes,
                       sum(CASE WHEN p.watched = 1 THEN 1 ELSE 0 END) AS watched,
                       max(e.added_at) AS last_added,
                       coalesce(u.favourite, 0) AS favourite
                FROM series s JOIN episodes e ON e.series_id = s.id AND e.missing = 0
                LEFT JOIN progress p ON p.episode_id = e.id AND p.user_id = ?
                LEFT JOIN series_users u ON u.series_id = s.id AND u.user_id = ?
                LEFT JOIN lookups l ON l.series_id = s.id
                WHERE s.missing = 0{where} GROUP BY s.id""",
            (user_id, user_id, *args),
        )
        out = []
        needle = q.strip().lower()
        for r in rows:
            d = self._series(r, r)
            if needle and needle not in d["title"].lower() and needle not in d["original"].lower():
                continue
            d.update(episodes=r["episodes"], watched=r["watched"] or 0, last_added=r["last_added"])
            out.append(d)
        out.sort(key=lambda d: natural_key(d["title"].lower()))
        return out

    def _series_row(self, series_id: int, visible) -> sqlite3.Row:
        where, args = self._in("s.root_id", visible)
        rows = self._q(
            f"""SELECT s.*, {LOOKED_UP} FROM series s LEFT JOIN lookups l ON l.series_id = s.id
                WHERE s.id = ? AND s.missing = 0{where}""",
            (int(series_id), *args),
        )
        if not rows:
            raise KeyError(series_id)
        return rows[0]

    def show(self, series_id: int, user_id: int | None = None, visible=None) -> dict:
        """A series with its episodes in order, grouped by season, with ``user_id``'s progress."""
        row = self._series_row(series_id, visible)
        fav = self._q(
            "SELECT favourite FROM series_users WHERE user_id = ? AND series_id = ?", (user_id, row["id"])
        )
        d = self._series(row, fav[0] if fav else None)
        eps = self.episodes_of(row["id"], user_id)
        seasons: dict = {}
        for e in eps:
            seasons.setdefault(e["season"], []).append(e)
        d["seasons"] = [{"season": k, "episodes": v} for k, v in seasons.items()]
        d["next"] = self._continue_in(eps)
        return d

    def episodes_of(self, series_id: int, user_id: int | None = None) -> list[dict]:
        rows = self._q(
            """SELECT e.*, p.position, p.watched FROM episodes e
               LEFT JOIN progress p ON p.episode_id = e.id AND p.user_id = ?
               WHERE e.series_id = ? AND e.missing = 0""",
            (user_id, int(series_id)),
        )
        eps = [self._episode(r, r if r["position"] is not None else None) for r in rows]
        eps.sort(key=episode_sort_key)
        self.lookup.fill_episodes(int(series_id), eps)
        return eps

    def _remote(self, item_id: int) -> dict:
        """A video that is still arriving (or was watched that way), as an episode of its own. Whose it
        is was checked before: ``VideoAPI`` asks ``remotes.owned`` first."""
        row, prog, live = self.remotes.row(item_id)
        d = self._episode(row, prog)
        d.update(series_title="Watching while it arrives", prev_id=None, next_id=None, live=live)
        return d

    def _forget_remote(self, item_id: int | None = None) -> None:
        """Remove what was made from a video that arrived, or from every one: only their ids are negative."""
        for sub in ("subs", "fonts", "converted"):  # a font itself may be another video's too
            for f in (self.data_dir / sub).glob(f"{item_id}-*" if item_id else "-[0-9]*-*"):
                f.unlink(missing_ok=True)

    def _made_from(self, e: dict) -> dict:
        """What the things made from an episode are named and made with. A video still arriving has
        none yet."""
        if e["id"] > 0:
            return dict(self._q("SELECT thumb, mtime, sidecars FROM episodes WHERE id = ?", (e["id"],))[0])
        if not e["live"]["whole"]:
            raise ValueError("this video hasn't all arrived yet")
        return {"thumb": "", "mtime": Path(e["path"]).stat().st_mtime, "sidecars": "[]"}

    def episode(self, episode_id: int, user_id: int | None = None, visible=None) -> dict:
        if int(episode_id) < 0:
            return self._remote(int(episode_id))
        where, args = self._in("s.root_id", visible)
        rows = self._q(
            f"""SELECT e.*, p.position, p.watched, s.title AS series_title FROM episodes e
                JOIN series s ON s.id = e.series_id
                LEFT JOIN progress p ON p.episode_id = e.id AND p.user_id = ?
                WHERE e.id = ? AND e.missing = 0 AND s.missing = 0{where}""",
            (user_id, int(episode_id), *args),
        )
        if not rows:
            raise KeyError(episode_id)
        r = rows[0]
        d = self._episode(r, r if r["position"] is not None else None)
        d["series_title"] = r["series_title"]
        eps = self.episodes_of(r["series_id"], user_id)
        ids = [e["id"] for e in eps]
        i = ids.index(r["id"])
        d["title"], d["plot"] = eps[i]["title"], eps[i]["plot"]  # with what was looked up
        d["prev_id"] = ids[i - 1] if i > 0 else None
        d["next_id"] = ids[i + 1] if i + 1 < len(ids) else None
        return d

    def file_of(self, episode_id: int, visible=None) -> Path:
        """The video file for an episode id: the only way a file is found, never by a path from a request."""
        return Path(self.episode(episode_id, visible=visible)["path"])

    # ------------------------------------------------------------ progress
    @staticmethod
    def _continue_in(eps: list[dict]) -> int | None:
        """Where to carry on in a series: the last episode started and not finished, else the one
        after the last watched, else the first."""
        if not eps:
            return None
        last = None
        for i, e in enumerate(eps):
            if e["watched"] or e["position"] > 0:
                last = i
        if last is None:
            return eps[0]["id"]
        if not eps[last]["watched"]:
            return eps[last]["id"]
        rest = [e for e in eps[last + 1 :] if not e["watched"]]
        return rest[0]["id"] if rest else None

    def set_progress(self, user_id: int, episode_id: int, position: float, duration: float) -> dict:
        position, duration = max(float(position), 0.0), max(float(duration), 0.0)
        with self._lock:
            row = self._db.execute(
                "SELECT duration FROM episodes WHERE id = ?", (int(episode_id),)
            ).fetchone()
            if row is None:
                raise KeyError(episode_id)
            length = duration or row["duration"]
            watched = 1 if length and position >= WATCHED_AT * length else 0
            self._db.execute(
                """INSERT INTO progress(user_id, episode_id, position, duration, watched, updated_at)
                   VALUES (?,?,?,?,?,?) ON CONFLICT(user_id, episode_id) DO UPDATE SET
                   position = excluded.position, duration = excluded.duration,
                   watched = max(progress.watched, excluded.watched), updated_at = excluded.updated_at""",
                (user_id, int(episode_id), 0 if watched else position, length, watched, time.time()),
            )
        return {"watched": bool(watched)}

    def set_watched(self, user_id: int, episode_ids, on: bool) -> int:
        ids = [int(i) for i in episode_ids]
        now = time.time()
        with self._lock:
            self._db.execute("BEGIN")
            n = 0
            for i in ids:
                if not self._db.execute("SELECT 1 FROM episodes WHERE id = ?", (i,)).fetchone():
                    continue
                if on:
                    self._db.execute(
                        """INSERT INTO progress(user_id, episode_id, position, watched, updated_at) VALUES (?,?,0,1,?)
                           ON CONFLICT(user_id, episode_id) DO UPDATE SET position = 0, watched = 1,
                           updated_at = excluded.updated_at""",
                        (user_id, i, now),
                    )
                else:
                    self._db.execute(
                        "DELETE FROM progress WHERE user_id = ? AND episode_id = ?", (user_id, i)
                    )
                n += 1
            self._db.execute("COMMIT")
        return n

    def set_favourite(self, user_id: int, series_id: int, on: bool) -> None:
        with self._lock:
            if not self._db.execute("SELECT 1 FROM series WHERE id = ?", (int(series_id),)).fetchone():
                raise KeyError(series_id)
            self._db.execute(
                """INSERT INTO series_users(user_id, series_id, favourite) VALUES (?,?,?)
                   ON CONFLICT(user_id, series_id) DO UPDATE SET favourite = excluded.favourite""",
                (user_id, int(series_id), int(bool(on))),
            )

    def continue_watching(self, user_id: int | None, visible=None) -> list[dict]:
        """Series the user is part way through, most recent first, each with the episode to play next."""
        if user_id is None:
            return []
        where, args = self._in("s.root_id", visible)
        rows = self._q(
            f"""SELECT e.series_id, max(p.updated_at) AS at FROM progress p
                JOIN episodes e ON e.id = p.episode_id JOIN series s ON s.id = e.series_id
                WHERE p.user_id = ? AND e.missing = 0 AND s.missing = 0{where}
                GROUP BY e.series_id ORDER BY at DESC LIMIT ?""",
            (user_id, *args, CONTINUE_MAX),
        )
        out = []
        for r in rows:
            eps = self.episodes_of(r["series_id"], user_id)
            nxt = self._continue_in(eps)
            if nxt is None:
                continue
            e = next(x for x in eps if x["id"] == nxt)
            title = self._q("SELECT title FROM series WHERE id = ?", (r["series_id"],))[0]["title"]
            out.append({"series_id": r["series_id"], "series_title": title, "episode": e})
        return out

    # ------------------------------------------------------------ pictures and subtitles
    @staticmethod
    def _read_image(path: Path) -> tuple[bytes, str] | None:
        try:
            if path.stat().st_size > IMAGE_MAX:
                return None
            data = path.read_bytes()
        except OSError:
            return None
        kind = image_type(data)
        return (data, kind) if kind else None

    def thumb(self, episode_id: int, visible=None) -> tuple[bytes, str] | None:
        """An episode's picture: one next to the file, else a frame ffmpeg takes 10% in, kept in the
        data folder."""
        e = self.episode(episode_id, visible=visible)
        made = self._made_from(e)
        video = Path(e["path"])
        if made["thumb"]:
            got = self._read_image(video.parent / made["thumb"])
            if got:
                return got
        out = self.data_dir / "thumbs" / f"{e['id']}-{int(made['mtime'])}.jpg"
        if not out.is_file():
            with self._making_one(out), self._ffmpeg_slots:
                if not self._make_thumb(video, e["duration"], out):
                    return None
        return self._read_image(out)

    @contextlib.contextmanager
    def _making_one(self, out: Path):
        """Held while ``out`` is being made: a second request for the same file waits, then finds it made."""
        with self._making_lock:
            entry = self._making.setdefault(out, [threading.Lock(), 0])
            entry[1] += 1
        try:
            with entry[0]:
                yield
        finally:
            with self._making_lock:
                entry[1] -= 1
                if not entry[1]:
                    del self._making[out]

    def _make_thumb(self, video: Path, duration: float, out: Path) -> bool:
        """Takes the frame into ``out``; True when it is there (made now, or by a request that held the
        slot before this one)."""
        if out.is_file():
            return True
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(f".{threading.get_ident()}.tmp.jpg")
        at = max(duration * 0.1, 0)
        cmd = [
            self.ffmpeg,
            "-v",
            "error",
            "-y",
            "-ss",
            f"{at:.2f}",
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-vf",
            f"scale={THUMB_WIDTH}:-2",
            "-q:v",
            "5",
            str(tmp),
        ]
        try:
            subprocess.run(cmd, capture_output=True, timeout=FFMPEG_TIMEOUT, check=True)
            os.replace(tmp, out)
        except (OSError, subprocess.SubprocessError):
            tmp.unlink(missing_ok=True)
            return False
        return True

    def poster(self, series_id: int, visible=None) -> tuple[bytes, str] | None:
        """The series' poster from its folder, else the one looked up, else its first episode's thumbnail."""
        row = self._series_row(series_id, visible)
        if row["poster"]:
            got = self._read_image(Path(row["folder"]) / row["poster"])
            if got:
                return got
        found = self.lookup.picture_of(row["id"])
        got = self._read_image(found) if found else None
        if got:
            return got
        eps = self.episodes_of(row["id"])
        return self.thumb(eps[0]["id"], visible) if eps else None

    def subtitle(self, episode_id: int, track: str, visible=None, styled: bool = False) -> bytes:
        """A text subtitle track (``x<n>``: a file next to the video, ``s<n>``: the n-th embedded
        subtitle track), taken out by ffmpeg and kept in the data folder: as WebVTT, or with
        ``styled`` an ASS track as it is (UTF-8), for the page to draw with its styles."""
        e = self.episode(episode_id, visible=visible)
        tracks = {t["track"]: t for t in e["subs"]}
        t = tracks.get(track)
        if t is None:
            raise KeyError(track)
        if not t["text"]:
            raise ValueError("this subtitle track is pictures, not text")
        if styled and not t["styled"]:
            raise ValueError("this subtitle track has no styles")
        form = ["-c", "copy", "-f", "ass"] if styled else ["-f", "webvtt"]
        made = self._made_from(e)
        video = Path(e["path"])
        out = self.data_dir / "subs" / f"{e['id']}-{track}-{int(made['mtime'])}.{'ass' if styled else 'vtt'}"
        if out.is_file():
            return out.read_bytes()
        if track.startswith("x"):
            src = video.parent / json.loads(made["sidecars"])[int(track[1:])]["file"]
            if not _inside(src, video.parent) or src.stat().st_size > SUB_MAX:
                raise ValueError("subtitle file too big or outside the folder")
            cmd = [self.ffmpeg, "-v", "error", "-i", str(src), *form, "-"]
        else:
            cmd = [
                self.ffmpeg,
                "-v",
                "error",
                "-i",
                str(video),
                "-map",
                f"0:s:{int(track[1:])}",
                *form,
                "-",
            ]
        with self._making_one(out), self._ffmpeg_slots:
            if out.is_file():  # made while this request waited
                return out.read_bytes()
            try:
                done = subprocess.run(cmd, capture_output=True, timeout=FFMPEG_TIMEOUT, check=True)
            except (OSError, subprocess.SubprocessError) as ex:
                raise ValueError(f"could not convert the subtitles: {ex}") from ex
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(f".{threading.get_ident()}.tmp")
        tmp.write_bytes(done.stdout)
        os.replace(tmp, out)
        return done.stdout

    def pictures(self, episode_id: int, track: str, visible=None) -> Path:
        """A picture (PGS) subtitle track, copied out of the video as it is, for the page to draw."""
        e = self.episode(episode_id, visible=visible)
        t = next((t for t in e["subs"] if t["track"] == track), None)
        if t is None:
            raise KeyError(track)
        if not t["picture"]:
            raise ValueError("this subtitle track isn't pictures the page can draw")
        mtime = self._made_from(e)["mtime"]
        out = self.data_dir / "subs" / f"{e['id']}-{track}-{int(mtime)}.sup"
        with self._making_one(out):
            if not out.is_file():
                out.parent.mkdir(parents=True, exist_ok=True)
                tmp = out.with_suffix(f".{threading.get_ident()}.tmp")
                cmd = [self.ffmpeg, "-v", "error", "-y", "-i", e["path"], "-map", f"0:s:{int(track[1:])}"]
                cmd += ["-c", "copy", "-fs", str(PICTURES_MAX), "-f", "sup", str(tmp)]
                try:
                    with self._ffmpeg_slots:
                        subprocess.run(cmd, capture_output=True, timeout=FFMPEG_TIMEOUT, check=True)
                    os.replace(tmp, out)
                except (OSError, subprocess.SubprocessError) as ex:
                    raise ValueError("could not take the subtitles out of this file") from ex
                finally:
                    tmp.unlink(missing_ok=True)
                self._drop_pictures(out)
            os.utime(out)  # used now
        return out

    @staticmethod
    def _drop_pictures(keep: Path) -> None:
        """Remove the picture tracks unused for longest, until the rest fit in ``PICTURES_KEPT``."""
        files = []
        for f in keep.parent.glob("*.sup"):
            with contextlib.suppress(OSError):
                files.append((f == keep, f.stat().st_mtime, f.stat().st_size, f))
        total = 0
        for _, _, size, f in sorted(files, reverse=True):  # the new one first, then the latest used
            total += size
            if total > PICTURES_KEPT and f != keep:
                f.unlink(missing_ok=True)

    def fonts(self, episode_id: int, visible=None) -> list[str]:
        """The fonts attached to an episode's video, by content hash. They are taken out once and kept
        in the data folder one file per different font: a season's episodes usually carry the same ones."""
        e = self.episode(episode_id, visible=visible)
        folder = self.data_dir / "fonts"
        listing = folder / f"{e['id']}-{int(self._made_from(e)['mtime'])}.json"
        got = self._listed_fonts(listing)
        if got is not None:
            return got
        with self._making_one(listing), self._ffmpeg_slots:
            got = self._listed_fonts(listing)
            if got is None:
                got = self._take_fonts(Path(e["path"]), folder)
                tmp = listing.with_suffix(f".{threading.get_ident()}.tmp")
                tmp.write_text(json.dumps(got))
                os.replace(tmp, listing)
        return got

    @staticmethod
    def _listed_fonts(listing: Path) -> list[str] | None:
        """What was taken out before, or None when it has to be done (again)."""
        try:
            names = json.loads(listing.read_text())
        except (OSError, ValueError):
            return None
        return names if all((listing.parent / f"{n}.font").is_file() for n in names) else None

    def _take_fonts(self, video: Path, folder: Path) -> list[str]:
        """Attachments are somebody else's files: their names are never used, and only what starts
        like a font, within the limits, is kept."""
        folder.mkdir(parents=True, exist_ok=True)
        try:
            sizes = attachment_sizes(video, self.ffprobe)
        except ProbeError as ex:
            raise ValueError("could not read the fonts in this file") from ex
        want, total = [], 0
        for i, size in enumerate(sizes):
            if 0 < size <= FONT_MAX and total + size <= FONTS_MAX and len(want) < FONTS_COUNT:
                want.append(i)
                total += size
        if not want:
            return []
        out: list[str] = []
        with tempfile.TemporaryDirectory(dir=folder, prefix=".taking-") as tmp:
            cmd = [self.ffmpeg, "-v", "error", "-y"]
            for i in want:
                cmd += [f"-dump_attachment:t:{i}", str(Path(tmp) / str(i))]
            try:
                # No output file is asked for, so ffmpeg ends with an error even when it wrote them all.
                subprocess.run([*cmd, "-i", str(video)], capture_output=True, timeout=FFMPEG_TIMEOUT)
            except (OSError, subprocess.SubprocessError) as ex:
                raise ValueError("could not take the fonts out of this file") from ex
            files = [Path(tmp) / str(i) for i in want]
            if not any(f.is_file() for f in files):
                raise ValueError("could not take the fonts out of this file")
            for f in files:
                data = f.read_bytes() if f.is_file() else b""
                name = hashlib.sha256(data).hexdigest()
                if data.startswith(FONT_MAGIC) and name not in out:
                    os.replace(f, folder / f"{name}.font")
                    out.append(name)
        return out

    def font(self, episode_id: int, name: str, visible=None) -> Path:
        """One of ``fonts()``: only a font the episode's own video carries is found."""
        if name not in self.fonts(episode_id, visible):
            raise KeyError(name)
        return self.data_dir / "fonts" / f"{name}.font"

    def clear_cache(self) -> None:
        """Remove what the library made or fetched (thumbnails, subtitles, fonts, converted copies, posters
        looked up). Never touches a library folder."""
        for sub in ("thumbs", "subs", "fonts", "converted", "lookup"):
            shutil.rmtree(self.data_dir / sub, ignore_errors=True)
