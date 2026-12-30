"""Videos watched while they arrive (``Library.remotes``), for a host that knows where to fetch them.

The host gives a function that says where a file is; this fetches it into **one cache file with holes**:
made at its full size at once, filled by Range requests over one connection. First the start and the
end, so ffprobe can read the cache file itself, then on from wherever the player is, then the gaps.
A player that jumps moves the connection there. When the file is whole, it works like any other:
subtitles, fonts and converted copies come out of it.

* **An address is a secret**: it is never kept on the item, shown, printed or put on a command line,
  and every message here is our own, because urllib's can repeat it.
* **Ids are negative**, so one is never taken for an episode in the database, and never used twice,
  because browsers keep what an address answered.
* **An item belongs to its owner.** ``owned`` is the check; ``VideoAPI`` makes it for every request.
* The list is in memory: a restart empties it, and the files with it.
"""

from __future__ import annotations

import http.client
import io
import json
import os
import re
import shutil
import struct
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from cbzwebp.web import FileBody

from .probe import ProbeError

BLOCK = 256 * 1024
HEAD, TAIL = 6 * 1024 * 1024, 2 * 1024 * 1024  # fetched first: what ffprobe reads
NEAR = 4 * 1024 * 1024  # a reader this close ahead of the connection waits for it instead of moving it
INDEX_MAX = 64 * 1024 * 1024  # of an MP4's index (moov)
IDLE = 300  # seconds with nobody watching before fetching pauses
IN_USE = 600  # seconds since its last use before a file may be removed for room
READ_WAIT = 60  # seconds a player's request waits for bytes
TIMEOUT = 15  # seconds without a byte before a connection is given up; a jump can have to wait for it
TRIES = 5  # refusals in a row before giving up
ITEMS_MAX = 20  # per owner
SPARE = 1024**3  # bytes of the disk left free
WATCHED_AT = 0.9
PREPARING, PLAYABLE, FAILED = "preparing", "playable", "failed"


class RemoteError(ValueError):
    """It can't be fetched; asking again won't help. Its text is shown."""


class RemoteBusy(Exception):
    """Asking again later may work. Its text is shown."""

    def __init__(self, reason: str, retry_after: float | None = None):
        super().__init__(reason)
        self.retry_after = retry_after


class _Refused(Exception):
    """The file's server said no: the address may have run out."""


@dataclass(eq=False)
class Remote:
    id: int
    owner: int
    address: Callable[[], tuple[str, str]] = field(repr=False)
    still: Callable[[], bool] = field(repr=False)
    name: str = ""
    path: Path | None = None
    size: int = 0
    have: list = field(default_factory=list)  # [first, end) of what is there, in order, never touching
    state: str = PREPARING
    message: str = ""
    summary: dict | None = None  # probe.summarize
    looked: bool = False  # ffprobe has tried with only the start and the end
    whole: bool = False
    gone: bool = False
    used: float = 0.0  # time.monotonic()
    cursor: int = 0  # where a player read last
    waiting: dict = field(default_factory=dict)  # reader number -> the byte it waits for
    position: float = 0.0
    duration: float = 0.0
    watched: bool = False
    url: str = field(default="", repr=False)

    def arrived(self) -> int:
        return sum(b - a for a, b in self.have)

    def end_of(self, at: int) -> int:
        """Where the bytes there from ``at`` on stop; ``at`` itself when that one isn't there."""
        return next((b for a, b in self.have if a <= at < b), at)

    def gap(self, first: int, end: int) -> int | None:
        """The first byte missing in [first, end)."""
        at = self.end_of(first)
        return at if at < end else None

    def got(self, first: int, end: int) -> None:
        merged = []
        for a, b in sorted([*self.have, [first, end]]):
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        self.have = merged


class _Reader(io.RawIOBase):
    """What the server sends from: ``read`` waits until the bytes are there."""

    def __init__(self, remotes: Remotes, item: Remote, number: int):
        self._remotes, self._item, self._number, self._at = remotes, item, number, 0
        self._file = open(item.path, "rb", buffering=0)

    def seek(self, offset: int, whence: int = 0) -> int:
        self._at = offset
        return offset

    def read(self, n: int = -1) -> bytes:
        n = self._remotes._wait_for(self._item, self._number, self._at, n)
        data = os.pread(self._file.fileno(), n, self._at) if n else b""
        self._at += len(data)
        return data

    def close(self) -> None:
        self._file.close()
        super().close()


class RemoteBody(FileBody):
    def __init__(self, remotes: Remotes, item: Remote):
        super().__init__(item.path)
        self._remotes, self._item = remotes, item

    def open(self):
        return self._remotes._reader(self._item)


class Remotes:
    """``space`` (bytes, 0: off) may be changed while it runs. ``forget(id)`` is called after an item
    is removed, for what was made from it."""

    def __init__(self, folder: Path, probe, suffixes: set[str], space: int = 0, forget=None):
        self.folder, self.space = Path(folder), space
        self._probe, self._suffixes, self._forget = probe, suffixes, forget or (lambda item_id: None)
        self._items: dict[int, Remote] = {}
        self._cond = threading.Condition()  # everything above; never held on the network or in ffprobe
        self._last_id = 0
        self._readers = 0
        self._closed = False
        self.backoff = 1.0  # seconds, doubled for each failure in a row
        for f in self.folder.glob("*"):  # from before the restart: nothing knows them any more
            if re.fullmatch(r"\d+\.\w+", f.name):
                f.unlink(missing_ok=True)

    # ------------------------------------------------------------ the owner's side
    def add(self, owner: int, address, name: str = "", still=None) -> int:
        """Starts fetching. ``address()`` answers (URL, file name) and is asked again when a URL has run
        out; it may raise ``RemoteError`` or ``RemoteBusy``. ``still()``: whether the owner is still who
        they were (a host may give a removed account's number to a new one)."""
        if self.space <= 0:
            raise ValueError("watching while a file arrives is turned off")
        with self._cond:
            if self._closed:
                raise ValueError("shutting down")
            if sum(i.owner == owner for i in self._items.values()) >= ITEMS_MAX:
                raise ValueError(f"at most {ITEMS_MAX} videos at a time: remove some first")
            self._last_id = max(self._last_id + 1, int(time.time() * 1000))
            item = Remote(-self._last_id, owner, address, still or (lambda: True), name[:300])
            item.used = time.monotonic()
            self._items[item.id] = item
        threading.Thread(target=self._run, args=(item,), name="video-remote", daemon=True).start()
        return item.id

    def owned(self, item_id: int, owner) -> bool:
        with self._cond:
            item = self._items.get(item_id)
        if item is None or owner is None or item.owner != owner:
            return False
        if not item.still():
            self._remove(item)
            return False
        return True

    def list(self, owner: int) -> list[dict]:
        with self._cond:
            mine = [i for i in self._items if self._items[i].owner == owner]
        mine = [i for i in mine if self.owned(i, owner)]
        with self._cond:
            return [
                {
                    "id": i.id,
                    "name": i.name,
                    "state": i.state,
                    "size": i.size,
                    "arrived": i.arrived(),
                    "message": i.message,
                }
                for i in map(self._items.get, mine)
                if i is not None
            ]

    def remove(self, item_id: int, owner: int) -> bool:
        if not self.owned(item_id, owner):
            return False
        with self._cond:
            item = self._items.get(item_id)
        if item is not None:
            self._remove(item)
        return item is not None

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    # ------------------------------------------------------------ for the library
    def row(self, item_id: int) -> tuple[dict, dict, dict]:
        """What ``Library.episode`` needs: the item as a row of ``episodes``, its progress, and how much
        has arrived. Counts as use. KeyError when there is no such item."""
        with self._cond:
            item = self._items[item_id]
            self._use(item)
            live = {
                "state": item.state,
                "message": item.message,
                "arrived": item.arrived(),
                "size": item.size,
                "whole": item.whole,
            }
            summary = item.summary or {"container": "", "video": None, "audio": [], "subs": [], "duration": 0}
            row = {
                "id": item.id,
                "series_id": None,
                "season": None,
                "episode": None,
                "episode_end": None,
                "air_date": "",
                "title": item.name,
                "plot": "",
                "duration": summary["duration"],
                "path": str(item.path or ""),
                "probe": json.dumps(summary),
                "sidecars": "[]",
                "thumb": "",
            }
            return row, {"position": item.position, "watched": item.watched}, live

    def body(self, item_id: int) -> RemoteBody:
        with self._cond:
            item = self._items[item_id]
            if item.state != PLAYABLE:
                raise ValueError("this video can't be played yet")
            return RemoteBody(self, item)

    def set_progress(self, item_id: int, position: float, duration: float) -> dict:
        position, duration = max(float(position), 0.0), max(float(duration), 0.0)
        with self._cond:
            item = self._items[item_id]
            length = duration or (item.summary or {}).get("duration", 0)
            done = bool(length and position >= WATCHED_AT * length)
            item.position, item.watched = 0.0 if done else position, item.watched or done
        return {"watched": done}

    # ------------------------------------------------------------ readers
    def _use(self, item: Remote) -> None:
        item.used = time.monotonic()
        self._cond.notify_all()  # fetching may have paused

    def _reader(self, item: Remote) -> _Reader:
        with self._cond:
            self._readers += 1
            return _Reader(self, item, self._readers)

    def _wait_for(self, item: Remote, number: int, at: int, n: int) -> int:
        """Waits for the byte at ``at``; how many of the ``n`` asked for are there. 0: it won't come."""
        until = time.monotonic() + READ_WAIT
        with self._cond:
            try:
                while (end := item.end_of(at)) == at:
                    left = until - time.monotonic()
                    if at >= item.size or left <= 0 or item.gone or item.state == FAILED or self._closed:
                        return 0
                    if item.waiting.get(number) != at:
                        item.waiting[number] = at
                        self._use(item)
                    self._cond.wait(left)
                item.cursor = end if n < 0 else min(end, at + n)
                self._use(item)
                return item.cursor - at
            finally:
                item.waiting.pop(number, None)

    # ------------------------------------------------------------ fetching, one thread an item
    def _run(self, item: Remote) -> None:
        failures = refused = 0
        while True:
            with self._cond:
                while not self._over(item) and time.monotonic() - item.used > IDLE:
                    self._cond.wait()
                if self._over(item):
                    break
                before = item.arrived()
            wait, why = None, ""
            try:
                if self._step(item):
                    return
                failures = refused = 0
                continue
            except RemoteError as e:
                return self._fail(item, str(e))
            except RemoteBusy as e:
                wait, why = e.retry_after, str(e)
            except _Refused as e:
                refused += 1
                why = str(e)
                if item.arrived() > before:
                    refused = 1
                if refused >= TRIES:
                    return self._fail(item, why)
            except (OSError, http.client.HTTPException):  # their texts can hold the address
                why = "the connection broke"
            except Exception as e:  # noqa: BLE001 - the same goes for any other
                print(f"video-shelf: fetching a video: unexpected {type(e).__name__}", flush=True)
                return self._fail(item, f"something went wrong ({type(e).__name__})")
            item.url = ""  # a fresh one for the next attempt
            failures = 1 if item.arrived() > before else failures + 1
            if wait is None:
                wait = self.backoff * 2 ** min(failures - 1, 6)
            until = time.monotonic() + min(max(wait, 0), 300)
            with self._cond:
                item.message = f"{why}; trying again"
                while not self._over(item) and (left := until - time.monotonic()) > 0:
                    self._cond.wait(left)
        if item.gone and item.path is not None:
            item.path.unlink(missing_ok=True)  # it may have been made just after the removal

    def _over(self, item: Remote) -> bool:
        return item.gone or self._closed

    def _fail(self, item: Remote, why: str) -> None:
        with self._cond:
            item.state, item.message, item.have = FAILED, why, []
            self._cond.notify_all()
        if item.path is not None:
            item.path.unlink(missing_ok=True)

    def _step(self, item: Remote) -> bool:
        """One request, or one look with ffprobe. True when there is nothing left to do."""
        if item.size and not item.looked and self._first(item) is None:
            self._look(item)
            return False
        with self._cond:
            at = self._next(item, item.cursor)
        if at is not None:
            self._fetch(item, at)
            return False
        if item.state != PLAYABLE:
            self._look(item)
            if item.state != PLAYABLE:
                raise RemoteError("this isn't a video that can be read")
        with self._cond:
            item.whole, item.message, item.url = True, "", ""
            self._cond.notify_all()
        return True

    def _look(self, item: Remote) -> None:
        item.looked = True
        try:
            summary = self._probe(item.path)
        except ProbeError:
            return  # tried again when it is whole
        with self._cond:
            item.summary, item.state = summary, PLAYABLE
            self._cond.notify_all()

    def _next(self, item: Remote, at: int) -> int | None:
        """The byte to fetch now, for a connection at ``at``: what a player waits for, the start and the
        end, on from ``at``, then the gaps. None when all of it is there."""
        if not item.size:
            return 0
        if item.waiting:
            # The newest request: an older one may be from before a jump, its player gone.
            want = item.waiting[max(item.waiting)]
            if item.end_of(want) == want:
                return at if at <= want <= at + NEAR and item.end_of(at) == at else want
        if not item.looked:
            return self._first(item)  # None: time for ffprobe
        on = item.gap(at, item.size) if at < item.size else None
        return on if on is not None else item.gap(0, item.size)

    def _first(self, item: Remote) -> int | None:
        """The first byte missing of what ffprobe reads: the start, the end, and an MP4's index."""
        for a, b in ((0, HEAD), (max(item.size - TAIL, 0), item.size)):
            if (gap := item.gap(a, min(b, item.size))) is not None:
                return gap
        at = 0
        with open(item.path, "rb") as f:
            for _ in range(64):  # the file's boxes, each with its length first
                if at + 16 > item.size:
                    return None
                if (gap := item.gap(at, at + 16)) is not None:
                    return gap
                f.seek(at)
                length, kind, longer = struct.unpack(">I4sQ", f.read(16))
                if at == 0 and kind != b"ftyp":
                    return None  # not an MP4
                length = longer if length == 1 else length
                if kind == b"moov":
                    return item.gap(at, min(at + min(length, INDEX_MAX), item.size))
                if length < 8:
                    return None
                at += length
        return None

    def _fetch(self, item: Remote, at: int) -> None:
        """One connection from ``at`` on, for as long as that is what's needed."""
        with self._open(item, at) as answer, open(item.path, "r+b", buffering=0) as f:
            while True:
                data = answer.read1(BLOCK)[: item.size - at]
                if not data:
                    raise OSError("it ended early")
                os.pwrite(f.fileno(), data, at)
                with self._cond:
                    item.got(at, at + len(data))
                    item.message = ""
                    at += len(data)
                    self._cond.notify_all()
                    if self._over(item) or time.monotonic() - item.used > IDLE or self._next(item, at) != at:
                        return

    def _open(self, item: Remote, at: int):
        if not item.url:
            url, name = item.address()
            if urlsplit(url).scheme not in ("http", "https"):
                raise RemoteError("its address isn't a web address")
            item.url = url
            if item.path is None:
                self._named(item, name)
        req = Request(item.url, headers={"Range": f"bytes={at}-", "User-Agent": "video-shelf"})
        try:
            answer = urlopen(req, timeout=TIMEOUT)
        except HTTPError as e:
            e.close()
            if e.code == 429 or e.code >= 500:
                after = e.headers.get("Retry-After", "")
                raise RemoteBusy(
                    f"the file's server is busy (HTTP {e.code})", float(after) if after.isdigit() else None
                ) from None
            raise _Refused(f"the file's server refused (HTTP {e.code})") from None
        try:
            span = re.fullmatch(r"bytes (\d+)-\d+/(\d+)", answer.headers.get("Content-Range", "").strip())
            if answer.status != 206 or not span or int(span[1]) != at:
                raise RemoteError(
                    "its server only sends the file from the start, so it can't be watched while it arrives"
                )
            if not item.size:
                self._make_room(item, int(span[2]))
            elif int(span[2]) != item.size:
                raise RemoteError("the file changed while it was arriving")
        except BaseException:
            answer.close()
            raise
        return answer

    def _named(self, item: Remote, name: str) -> None:
        name = (name or item.name).replace("\\", "/").rsplit("/", 1)[-1][:300]
        suffix = Path(name).suffix.lower()
        if suffix not in self._suffixes:
            raise RemoteError(f"{name or 'this file'} isn't a video")
        with self._cond:
            item.name, item.path = name, self.folder / f"{-item.id}{suffix}"

    def _make_room(self, item: Remote, size: int) -> None:
        """Takes the item's space, removing the ones unused for longest when that is enough."""
        if size <= 0:
            raise RemoteError("the file is empty")
        gb = f"{self.space / 1024**3:.0f} GB"
        if size > self.space:
            raise RemoteError(f"it is {size / 1024**3:.1f} GB, more than the space for these videos ({gb})")
        with self._cond:
            self._still(item)
            self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            others = [i for i in self._items.values() if i.size and i.state != FAILED and i is not item]
            over = sum(i.size for i in others) + size - self.space
            old = sorted((i for i in others if time.monotonic() - i.used > IN_USE), key=lambda i: i.used)
            gone = []
            while over > 0 and old:
                gone.append(old.pop(0))
                over -= gone[-1].size
            if over > 0:
                raise RemoteError(f"the space for these videos ({gb}) is full: remove one, then try again")
            coming = sum(i.size - i.arrived() for i in others if i not in gone)
            if shutil.disk_usage(self.folder).free + sum(i.arrived() for i in gone) < coming + size + SPARE:
                raise RemoteError("there isn't enough free disk space")
            item.size = size
        for other in gone:
            self._remove(other)
        with self._cond:
            self._still(item)
            fd = os.open(item.path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
            try:
                os.truncate(fd, size)
            finally:
                os.close(fd)

    def _still(self, item: Remote) -> None:
        """With ``_cond`` held: nothing is made on the disk after ``close`` or a removal."""
        if self._over(item):
            raise OSError("not wanted any more")

    def _remove(self, item: Remote) -> None:
        with self._cond:
            self._items.pop(item.id, None)
            item.gone = True
            self._cond.notify_all()
        if item.path is not None:
            item.path.unlink(missing_ok=True)
        self._forget(item.id)
