"""Looking series up online, off unless asked for: AniList for anime, TMDB for everything else.

**What is sent:** a series' title (from its folder or ``tvshow.nfo``) or an id from its ``.nfo``, and
nothing else: never a path, a user or an address. Only the server asks; the page makes no outside
requests, and pictures are downloaded once and served from the data folder.

**What comes back is a layer under the local details** (table ``lookups``, merged when read): it fills
what the files don't say and never renames a series. A match is taken only when it is clearly ahead;
otherwise a manager picks one (``search``, ``pick``). A pick wins over everything, then an id from the
``.nfo``, then the search.

**One worker thread**, outside the library's locks, spaces its requests and stops for as long as a
service asks. What a service sends is somebody else's data: size-capped, reduced to plain text, and its
pictures come only from the service's own hosts.

Details not refreshed for ``KEEP`` days are dropped (TMDB's terms allow six months); the match stays.
"""

from __future__ import annotations

import difflib
import hashlib
import html
import http.client
import json
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from . import __version__

CHOICES = {"off": (), "anilist": ("anilist",), "tmdb": ("tmdb",), "both": ("anilist", "tmdb")}
LABELS = {"anilist": "AniList", "tmdb": "TMDB"}
DAY = 86400
REFRESH = 30 * DAY  # a series is asked about again after this
RETRY = DAY  # after an answer that made no sense
KEEP = 180 * DAY  # TMDB's terms: nothing cached for longer than six months
TIMEOUT = 15  # seconds for one request
JSON_MAX = 4 * 1024 * 1024
PICTURE_MAX = 10 * 1024 * 1024
TEXT_MAX = 4000
SEASONS_MAX = 30  # seasons asked for in one series
# AniList allows 30 requests a minute at the moment (90 normally), TMDB about 40 a second.
GAP = {"anilist": 2.5, "tmdb": 0.25}
CLEAR, AHEAD, NEAR = 0.9, 0.05, 0.75  # a match: this good, and this far ahead; NEAR: worth asking about
SYNONYM = 0.88  # an alternative name alone is never taken: they can belong to another series
DIFFERENT = 0.78  # the most for another season or another year: never taken by itself

ANILIST = "https://graphql.anilist.co"
TMDB = "https://api.themoviedb.org/3"
TMDB_PICTURES = "https://image.tmdb.org/t/p/w500"
PICTURE_HOSTS = (".anilist.co", "image.tmdb.org")
_FIELDS = """id title { romaji english native } synonyms format startDate { year } episodes genres
  description(asHtml: false) coverImage { extraLarge } siteUrl isAdult"""
ANILIST_SEARCH = (
    "query ($search: String) { Page(page: 1, perPage: 10) { "
    f"media(search: $search, type: ANIME, isAdult: false) {{ {_FIELDS} }} }} }}"
)
ANILIST_ID = f"query ($id: Int) {{ Media(id: $id, type: ANIME) {{ {_FIELDS} }} }}"

_ROMAN = {"ii": 2, "iii": 3, "iv": 4, "vi": 6, "vii": 7, "viii": 8, "ix": 9}
_YEAR_NOTE = re.compile(r"(?<=\S)\s*[(\[](?:19|20)\d\d[)\]]\s*$")
_YEAR_END = re.compile(r"^(.*\S)\s+((?:19|20)\d\d)$")


class LookupFailed(ValueError):
    """An answer that is no use for this series; the next one may still work."""


class Paused(Exception):
    """The service can't be asked now: it said so, or it can't be reached."""

    def __init__(self, provider: str, seconds: float, message: str):
        super().__init__(message)
        self.provider, self.seconds = provider, seconds


class Closed(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an error: it could carry the key, or a request, to another host."""

    def redirect_request(self, *args, **kwargs):
        return None


# ---------------------------------------------------------------- matching
def normal(title: str) -> str:
    """For comparing: no case, accents or punctuation; ``&`` is ``and``."""
    t = unicodedata.normalize("NFKD", title).casefold().replace("&", " and ")
    t = "".join(c for c in t if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w]|_", " ", t).split())


def _numbers(normalised: str) -> set[int]:
    """The numbers in a title (``2``, ``2nd``, ``II``): what tells a sequel from its series."""
    out = set()
    for word in normalised.split():
        m = re.fullmatch(r"(\d{1,6})(?:st|nd|rd|th)?", word)
        if m:
            out.add(int(m.group(1)))
        elif word in _ROMAN:
            out.add(_ROMAN[word])
    return out - {1}


def _alike(a: str, b: str) -> float:
    # A remake's own name has its year ("Fruits Basket (2019)"): left out here, compared in score().
    a, b = normal(_YEAR_NOTE.sub("", a)), normal(_YEAR_NOTE.sub("", b))
    if not a or not b:
        return 0.0
    r = 1.0 if a == b else difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()
    return r if _numbers(a) == _numbers(b) else min(r, DIFFERENT)


def score(title: str, year: int | None, cand: dict) -> float:
    """How well a candidate fits, 0 to 1."""
    best = max((_alike(title, n) for n in cand["names"]), default=0.0)
    best = max([best, *(SYNONYM * _alike(title, n) for n in cand.get("synonyms", ()))])
    if year and cand["year"]:
        away = abs(year - cand["year"])
        if away > 1:
            best = min(best, DIFFERENT)
        elif away:
            best -= 0.02
    if cand.get("aside"):  # a film or a special with the series' own name
        best -= 0.06
    return best


def queries(title: str, year: int | None) -> list[tuple[str, int | None]]:
    """What to search for: the title, then without a year at its end (``Show 2019``), which can also
    be the title itself (``Space 1999``)."""
    m = _YEAR_END.match(title)
    return [(title, year)] + ([(m.group(1), int(m.group(2)))] if m else [])


def choose(title: str, year: int | None, cands: list[dict]) -> tuple[str, dict | None]:
    """``("clear", cand)``, ``("unsure", None)`` or ``("none", None)``."""
    if not cands:
        return "none", None
    scored = sorted(((score(title, year, c), i) for i, c in enumerate(cands)), key=lambda x: (-x[0], x[1]))
    best = scored[0][0]
    if best >= CLEAR and (len(scored) == 1 or best - scored[1][0] >= AHEAD):
        return "clear", cands[scored[0][1]]
    return ("unsure" if best >= NEAR else "none"), None


# ---------------------------------------------------------------- answers
def _str(v, limit: int = 300) -> str:
    return v.strip()[:limit] if isinstance(v, str) else ""


def _int(v) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10**9 else None


def _list(v) -> list:
    return v if isinstance(v, list) else []


def _dict(v) -> dict:
    return v if isinstance(v, dict) else {}


def plain(text) -> str:
    """A description as plain text: AniList's come with ``<br>``, ``<i>`` and ``~!spoilers!~``."""
    t = re.sub(r"~!.*?!~", "", _str(text, TEXT_MAX * 4), flags=re.S)
    t = re.sub(r"\s*<br\s*/?>\s*", "\n", t, flags=re.I)
    t = html.unescape(re.sub(r"<[^<>]*>", "", t))
    return re.sub(r"\n{3,}", "\n\n", t).strip()[:TEXT_MAX]


def _anilist(m: dict) -> dict:
    title = _dict(m.get("title"))
    names = [n for n in (_str(title.get(k)) for k in ("english", "romaji", "native")) if n]
    ref = _int(m.get("id"))
    if ref is None or not names:
        raise LookupFailed("AniList's answer had no title")
    form = _str(m.get("format"), 20)
    return {
        "provider": "anilist",
        "ref": str(ref),
        "names": names,
        "synonyms": [s for s in (_str(x) for x in _list(m.get("synonyms"))[:30]) if s],
        "aside": form not in ("TV", "TV_SHORT", "ONA"),
        "format": form.replace("_", " "),
        "title": names[0],
        "original": _str(title.get("native")) or names[-1],
        "year": _int(_dict(m.get("startDate")).get("year")),
        "episodes": _int(m.get("episodes")),
        "plot": plain(m.get("description")),
        "genres": [g for g in (_str(x, 40) for x in _list(m.get("genres"))[:10]) if g],
        "picture": _str(_dict(m.get("coverImage")).get("extraLarge"), 500),
        "url": f"https://anilist.co/anime/{ref}",
    }


def _tmdb(m: dict) -> dict:
    ref, name, original = _int(m.get("id")), _str(m.get("name")), _str(m.get("original_name"))
    if ref is None or not (name or original):
        raise LookupFailed("TMDB's answer had no title")
    year = _str(m.get("first_air_date"), 4)
    path = _str(m.get("poster_path"), 200)
    return {
        "provider": "tmdb",
        "ref": str(ref),
        "names": [n for n in (name, original) if n],
        "format": "TV",
        "title": name or original,
        "original": original,
        "year": int(year) if year.isdigit() and len(year) == 4 else None,
        "episodes": _int(m.get("number_of_episodes")),
        "plot": plain(m.get("overview")),
        "genres": [g for g in (_str(_dict(x).get("name"), 40) for x in _list(m.get("genres"))[:10]) if g],
        "picture": TMDB_PICTURES + path if re.fullmatch(r"/[A-Za-z0-9_-]+\.(jpg|png|webp)", path) else "",
        "url": f"https://www.themoviedb.org/tv/{ref}",
    }


def own_picture(url: str) -> bool:
    """Whether a picture's address is one of the services' own hosts, over HTTPS."""
    try:
        u = urllib.parse.urlsplit(url)
        host, port = u.hostname or "", u.port
    except ValueError:
        return False
    ours = any(host == h or (h[0] == "." and host.endswith(h)) for h in PICTURE_HOSTS)
    return u.scheme == "https" and port is None and u.username is None and ours


def _some(make, items) -> list[dict]:
    out = []
    for m in _list(items):
        try:
            out.append(make(_dict(m)))
        except LookupFailed:
            continue
    return out


# ---------------------------------------------------------------- the services
class Services:
    """Talks to AniList and TMDB, spaced out, and only to those in ``on``."""

    def __init__(self, tmdb_key: str = "", on: tuple = ()):
        if re.fullmatch(r"[0-9a-fA-F]{32}", tmdb_key):
            raise ValueError("that is TMDB's API key; the lookup needs its longer API Read Access Token")
        if tmdb_key and not re.fullmatch(r"[\x21-\x7e]+", tmdb_key):
            raise ValueError("the TMDB token has a space or a character that can't be sent")
        self._key, self.on = tmdb_key, on
        self.closed = threading.Event()
        self._lock = threading.Lock()
        self._next = {"anilist": 0.0, "tmdb": 0.0}
        self._paused: dict[str, tuple[float, str]] = {}  # until when, and why
        self._opener = urllib.request.build_opener(_NoRedirect)

    def problems(self) -> list[str]:
        now = time.monotonic()
        return [why for until, why in list(self._paused.values()) if until > now]

    def _pause(self, provider: str, seconds: float, why: str) -> Paused:
        with self._lock:
            self._paused[provider] = (time.monotonic() + seconds, why)
        return Paused(provider, seconds, why)

    def _turn(self, provider: str) -> None:
        """Waits for this request's turn. Every request passes here, so a service that is off is never
        asked, whatever an old match says."""
        if provider not in self.on:
            raise LookupFailed(f"{LABELS.get(provider, provider)} is turned off")
        with self._lock:
            now = time.monotonic()
            until, why = self._paused.get(provider, (0.0, ""))
            if until > now:
                raise Paused(provider, until - now, why)
            at = max(now, self._next[provider])
            self._next[provider] = at + GAP[provider]
        if self.closed.wait(max(at - now, 0)):
            raise Closed

    def _read(self, provider: str, req: urllib.request.Request, limit: int, picture: bool = False) -> bytes:
        """``picture``: only being told to wait pauses the service; its details may still be had."""
        name = LABELS[provider]
        req.add_header("User-Agent", f"video-shelf/{__version__}")
        try:
            with self._opener.open(req, timeout=TIMEOUT) as r:
                data = r.read(limit + 1)
        except urllib.error.HTTPError as e:
            with e:
                wait = e.headers.get("Retry-After", "")
            if e.code == 429:
                seconds = min(max(int(wait), 1), 3600) if wait.isdigit() else 60
                raise self._pause(provider, seconds, f"{name} asked us to wait") from None
            if picture:
                raise LookupFailed(f"{name}'s picture answered {e.code}") from None
            if e.code == 401:
                raise self._pause(provider, DAY, f"{name} refused the key") from None
            if e.code == 403:
                raise self._pause(provider, 3600, f"{name} isn't taking requests now") from None
            if e.code in (502, 503, 504):
                raise self._pause(provider, 900, f"{name} is unavailable") from None
            raise LookupFailed(f"{name} answered {e.code}") from None
        except (OSError, http.client.HTTPException):  # URLError and timeouts are OSErrors
            if picture:
                raise LookupFailed(f"{name}'s pictures can't be reached") from None
            raise self._pause(provider, 900, f"{name} can't be reached") from None
        if len(data) > limit:
            raise LookupFailed(f"{name} sent too much")
        return data

    def _json(self, provider: str, req: urllib.request.Request) -> dict:
        self._turn(provider)
        req.add_header("Accept", "application/json")
        try:
            return _dict(json.loads(self._read(provider, req, JSON_MAX)))
        except (ValueError, RecursionError) as e:
            if isinstance(e, LookupFailed):
                raise
            raise LookupFailed(f"{LABELS[provider]}'s answer couldn't be read") from None

    def _ask_anilist(self, query: str, variables: dict) -> dict:
        body = json.dumps({"query": query, "variables": variables}).encode()
        req = urllib.request.Request(ANILIST, body, {"Content-Type": "application/json"})
        return _dict(self._json("anilist", req).get("data"))

    def _ask_tmdb(self, path: str, **query) -> dict:
        url = f"{TMDB}/{path}" + (f"?{urllib.parse.urlencode(query)}" if query else "")
        return self._json(
            "tmdb", urllib.request.Request(url, headers={"Authorization": f"Bearer {self._key}"})
        )

    def search(self, provider: str, title: str) -> list[dict]:
        if provider == "anilist":
            page = _dict(self._ask_anilist(ANILIST_SEARCH, {"search": title}).get("Page"))
            return _some(_anilist, [m for m in _list(page.get("media")) if not _dict(m).get("isAdult")])
        got = self._ask_tmdb("search/tv", query=title, include_adult="false")
        return _some(_tmdb, [m for m in _list(got.get("results"))[:10] if not _dict(m).get("adult")])

    def find(self, source: str, external: str) -> str | None:
        """TMDB's id for a TVDB or IMDb id."""
        got = self._ask_tmdb(f"find/{urllib.parse.quote(external, safe='')}", external_source=source)
        ids = [_int(_dict(m).get("id")) for m in _list(got.get("tv_results"))]
        return str(ids[0]) if len(ids) == 1 and ids[0] is not None else None

    def details(self, provider: str, ref: str, seasons: set, longest: int) -> tuple[dict, dict]:
        """(the series, its episodes as ``{"1:2": {title, plot}}`` plus ``counts``). ``seasons``: the
        ones there are files for; None in it means numbered straight through, up to ``longest``.
        AniList has no numbered episodes, so none come from it."""
        if provider == "anilist":
            return _anilist(_dict(self._ask_anilist(ANILIST_ID, {"id": int(ref)}).get("Media"))), {}
        show = self._ask_tmdb(f"tv/{int(ref)}")
        counts = {}
        for s in _list(show.get("seasons")):
            n, many = _int(_dict(s).get("season_number")), _int(_dict(s).get("episode_count"))
            if n is not None and many is not None:
                counts[n] = many
        want = {s for s in seasons if s is not None}
        if None in seasons:
            total = 0
            for n in sorted(k for k in counts if k > 0):
                if total >= longest:
                    break
                want.add(n)
                total += counts[n]
        eps = {}
        for n in sorted(want & set(counts))[:SEASONS_MAX]:
            for e in _list(self._ask_tmdb(f"tv/{int(ref)}/season/{n}").get("episodes")):
                num = _int(_dict(e).get("episode_number"))
                if num is not None:
                    eps[f"{n}:{num}"] = {"title": _str(e.get("name")), "plot": plain(e.get("overview"))}
        return _tmdb(show), {"episodes": eps, "counts": {str(k): v for k, v in counts.items() if k > 0}}

    def picture(self, provider: str, url: str) -> bytes | None:
        """A poster, only from the service's own hosts. None: not a picture to have. Raises
        ``LookupFailed`` when it may work later."""
        from .library import image_type

        if not own_picture(url):
            return None
        self._turn(provider)
        data = self._read(provider, urllib.request.Request(url), PICTURE_MAX, picture=True)
        return data if image_type(data) else None


# ---------------------------------------------------------------- the library's side
class Lookup:
    """What the library knows from outside, and the worker that asks. ``mode`` is one of ``CHOICES``;
    TMDB needs its token. With nothing to ask, what was looked up before still shows until it is old."""

    def __init__(self, library, mode: str = "off", tmdb_key: str = ""):
        if mode not in CHOICES:
            raise ValueError(f"lookup must be one of {', '.join(CHOICES)}")
        self.lib = library
        self.on = tuple(p for p in CHOICES[mode] if p != "tmdb" or tmdb_key)
        self.services = Services(tmdb_key, self.on)
        self.folder = library.data_dir / "lookup"
        self.status = {"running": False, "left": 0}
        self._wake = threading.Event()
        self._start = threading.Lock()
        self._thread: threading.Thread | None = None

    def state(self) -> dict:
        return {"on": list(self.on), **self.status, "problems": self.services.problems()}

    def close(self) -> None:
        self.services.closed.set()
        self._wake.set()

    def kick(self) -> None:
        """Something may be due (a scan ended): start the worker, or wake it."""
        if not self.on or self.services.closed.is_set():
            return
        self._wake.set()
        with self._start:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._work, name="video-lookup", daemon=True)
                self._thread.start()

    def _work(self) -> None:
        closed = self.services.closed
        while not closed.is_set():
            self._wake.clear()
            wait = 6 * 3600.0  # what falls due while nothing is scanned
            try:
                self.run()
            except Paused as p:
                wait = p.seconds + 1
            except Closed:
                return
            except Exception as e:  # noqa: BLE001 - a dead worker would stop every later lookup
                if closed.is_set():
                    return  # the database was closed under it
                print(f"video-shelf: the online lookup stopped: {e}", flush=True)
            finally:
                self.status.update(running=False, left=0)
            self._wake.wait(wait)

    def run(self) -> None:
        """Look up everything that is due. Raises ``Paused`` when nobody can be asked for now."""
        self.drop_old()
        due = self.due()
        paused = None
        self.status.update(running=bool(due), left=len(due))
        for sid in due:
            if self.services.closed.is_set():
                raise Closed
            try:
                self.look(sid)
            except Paused as p:  # the other service may still answer for other series
                paused = p if paused is None or p.seconds < paused.seconds else paused
                if len(self.services.problems()) >= len(self.on):
                    raise paused from None
            except KeyError:
                pass  # removed meanwhile
            self.status["left"] -= 1
        if paused:
            raise paused

    # -------------------------------------------------------- what is due
    def _seasons(self, sid: int) -> tuple[set, int]:
        rows = self.lib._q(
            "SELECT season, max(episode) AS n FROM episodes"
            " WHERE series_id = ? AND missing = 0 GROUP BY season",
            (sid,),
        )
        return {r["season"] for r in rows}, max((r["n"] or 0 for r in rows if r["season"] is None), default=0)

    def due(self) -> list[int]:
        now, out = time.time(), []
        rows = self.lib._q(
            """SELECT s.id, s.ids, l.status, l.provider, l.ref, l.picked, l.picture, l.seasons, l.checked_at
               FROM series s LEFT JOIN lookups l ON l.series_id = s.id
               WHERE s.missing = 0 ORDER BY l.checked_at IS NOT NULL, l.checked_at, s.id"""
        )
        for r in rows:
            age = now - (r["checked_at"] or 0)
            if r["status"] is None:
                out.append(r["id"])
            elif r["status"] == "off" or (r["picked"] and r["provider"] not in self.on):
                continue
            elif age >= (RETRY if r["status"] == "error" else REFRESH):
                out.append(r["id"])
            elif r["status"] == "error":
                continue
            elif not r["picked"] and self._nfo_differs(json.loads(r["ids"]), r):
                out.append(r["id"])
            elif r["status"] == "matched" and r["provider"] in self.on:
                lost = r["picture"] and not (self.folder / r["picture"]).is_file()
                have = {None if s is None else int(s) for s in json.loads(r["seasons"])}
                if lost or (r["provider"] == "tmdb" and self._seasons(r["id"])[0] - have):
                    out.append(r["id"])
        return out

    def _nfo_differs(self, ids: dict, row) -> bool:
        """The .nfo names a series of a service that is on, and it isn't the one matched."""
        given = {p: str(ids[p]) for p in self.on if ids.get(p)}
        return (
            bool(given)
            and given.get(row["provider"]) != row["ref"]
            and (row["provider"] not in given or row["status"] == "matched")
        )

    # -------------------------------------------------------- one series
    def _row(self, sid: int):
        rows = self.lib._q("SELECT * FROM lookups WHERE series_id = ?", (sid,))
        return rows[0] if rows else None

    def order(self, sid: int) -> list[str]:
        """Who to ask first when both are on: AniList when the files look like anime (a ``[Group]`` in
        front of the name, or Japanese as the first sound track), else TMDB."""
        if len(self.on) < 2:
            return list(self.on)
        rows = self.lib._q(
            "SELECT path, probe FROM episodes WHERE series_id = ? AND missing = 0 LIMIT 5", (sid,)
        )
        anime = 0
        for r in rows:
            audio = json.loads(r["probe"]).get("audio") or [{}]
            grouped = os.path.basename(r["path"]).startswith("[")
            anime += grouped or audio[0].get("lang") in ("jpn", "ja", "jp")
        return ["anilist", "tmdb"] if anime * 2 > len(rows) else ["tmdb", "anilist"]

    def look(self, sid: int) -> None:
        """Ask about one series and keep the answer."""
        s = self.lib._q("SELECT * FROM series WHERE id = ?", (sid,))
        if not s:
            raise KeyError(sid)
        s, row = s[0], self._row(sid)
        try:
            if row and row["picked"]:
                self._keep(sid, row["provider"], row["ref"], picked=True)
                return
            ref = self._from_nfo(json.loads(s["ids"]))
            if ref is None and row and row["status"] in ("matched", "error") and row["ref"]:
                ref = (row["provider"], row["ref"]) if row["provider"] in self.on else None
            if ref is None:
                state, cand = self._search(sid, s["title"], s["year"])
                if cand is None:
                    self._mark(sid, state, "")
                else:
                    self._keep(sid, cand["provider"], cand["ref"], found=cand)
                return
            self._keep(sid, *ref)
        except LookupFailed as e:
            self._mark(sid, "error", str(e))

    def _from_nfo(self, ids: dict) -> tuple[str, str] | None:
        for p in ("tmdb", "anilist"):
            if p in self.on and ids.get(p):
                return p, str(ids[p])
        if "tmdb" in self.on:
            for source in ("tvdb", "imdb"):
                if ids.get(source):
                    found = self.services.find(f"{source}_id", str(ids[source]))
                    if found:
                        return "tmdb", found
        return None

    def _search(self, sid: int, title: str, year) -> tuple[str, dict | None]:
        """A service that can't answer now ends this (``Paused``), so the first choice stays first."""
        for p in self.order(sid):
            unsure = False
            for q, y in queries(title, year):
                verdict, cand = choose(q, y, self.services.search(p, q))
                if cand:
                    return "matched", cand
                unsure = unsure or verdict == "unsure"
            if unsure:  # a near miss is for a manager, not for the other service
                return "unsure", None
        return "none", None

    def _keep(self, sid: int, provider: str, ref: str, picked=False, chosen=False, found=None) -> None:
        """Fetch a series' details and store them. ``chosen``: a manager is picking it right now.
        ``found``: what the search said, which for AniList is everything (its limit is low)."""
        seasons, longest = self._seasons(sid)
        if found and provider == "anilist":
            data, eps = found, {}
        else:
            data, eps = self.services.details(provider, ref, seasons, longest)
        blob, soon = None, 0
        if data["picture"]:
            try:
                blob = self.services.picture(provider, data["picture"])
            except (LookupFailed, Paused):
                soon = REFRESH - DAY  # the details are kept now, the picture is tried again tomorrow
        name = f"{sid}-{hashlib.sha256(blob).hexdigest()[:16]}.img" if blob else ""
        if blob:
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = self.folder / f"{name}.{threading.get_ident()}.tmp"
            tmp.write_bytes(blob)
            os.replace(tmp, self.folder / name)
        kept = {k: data[k] for k in ("title", "original", "year", "plot", "genres", "url")}
        now = time.time()
        with self.lib._lock:
            old = self._row(sid)
            # Decided while this was being fetched: a manager's word stands.
            if not chosen and old:
                same = (old["provider"], old["ref"]) == (provider, ref)
                if old["status"] == "off" or (old["picked"] and not (picked and same)):
                    return
            self.lib._db.execute(
                """INSERT OR REPLACE INTO lookups(series_id, status, provider, ref, picked, data, episodes,
                   seasons, picture, note, checked_at, fetched_at)
                   VALUES (?,'matched',?,?,?,?,?,?,?,'',?,?)""",
                (sid, provider, ref, int(picked), json.dumps(kept), json.dumps(eps),
                 json.dumps(sorted(seasons, key=lambda x: -1 if x is None else x)), name, now - soon, now),
            )  # fmt: skip
        if old and old["picture"] and old["picture"] != name:
            (self.folder / old["picture"]).unlink(missing_ok=True)

    def _mark(self, sid: int, status: str, note: str) -> None:
        """No (new) details: what was there stays, with the reason beside it."""
        with self.lib._lock:
            old = self._row(sid)
            if old and old["status"] == "off":
                return
            self.lib._db.execute(
                """INSERT INTO lookups(series_id, status, note, checked_at) VALUES (?,?,?,?)
                   ON CONFLICT(series_id) DO UPDATE SET status = excluded.status, note = excluded.note,
                   checked_at = excluded.checked_at""",
                (sid, status, note, time.time()),
            )

    # -------------------------------------------------------- what a manager does
    def search(self, sid: int, text: str, provider: str = "") -> dict:
        """Candidates for a series, best first: ``text`` as typed, or its own title."""
        s = self.lib._q("SELECT title, year FROM series WHERE id = ?", (sid,))[0]
        if not self.on:
            raise ValueError("the online lookup is off")
        provider = provider or self.order(sid)[0]
        if provider not in self.on:
            raise ValueError(f"not turned on: {provider}")
        text = " ".join(text.split())[:200] or s["title"]
        found = self.services.search(provider, text)
        found.sort(key=lambda c: -score(text, s["year"], c))
        keys = ("provider", "ref", "title", "original", "year", "format", "episodes", "url")
        return {"provider": provider, "q": text, "results": [{k: c[k] for k in keys} for c in found]}

    def pick(self, sid: int, provider: str, ref: str) -> str:
        """A manager's match: kept through every refresh. Returns its title."""
        if provider not in self.on:
            raise ValueError(f"not turned on: {provider}")
        if not re.fullmatch(r"\d{1,9}", ref):
            raise ValueError("ref must be the service's number for the series")
        self._keep(sid, provider, ref, picked=True, chosen=True)
        return json.loads(self._row(sid)["data"])["title"]

    def clear(self, sid: int) -> None:
        """Forget the match, and don't look this series up again until asked."""
        with self.lib._lock:
            old = self._row(sid)
            self.lib._db.execute(
                "INSERT OR REPLACE INTO lookups(series_id, status, checked_at) VALUES (?, 'off', ?)",
                (sid, time.time()),
            )
        if old and old["picture"]:
            (self.folder / old["picture"]).unlink(missing_ok=True)

    def refresh(self, sid: int) -> None:
        """Ask again now. After ``clear``, that means looking it up from the start."""
        if not self.on:
            raise ValueError("the online lookup is off")
        with self.lib._lock:
            self.lib._db.execute("DELETE FROM lookups WHERE series_id = ? AND status = 'off'", (sid,))
        self.look(sid)

    # -------------------------------------------------------- what the library shows
    def fill_episodes(self, sid: int, eps: list[dict]) -> None:
        """Titles and plots the files don't give."""
        row = self._row(sid)
        got = json.loads(row["episodes"]) if row else {}
        known, counts = got.get("episodes") or {}, {int(k): v for k, v in (got.get("counts") or {}).items()}
        if not known:
            return
        for e in eps:
            season, n = e["season"], e["episode"]
            if n is None:
                continue
            if season is None:  # numbered straight through: 13 is S02E01 after a season of 12
                for season in sorted(counts):
                    if n <= counts[season]:
                        break
                    n -= counts[season]
                else:
                    continue
            d = known.get(f"{season}:{n}")
            if d:
                e["title"], e["plot"] = e["title"] or d["title"], e["plot"] or d["plot"]

    def picture_of(self, sid: int):
        row = self._row(sid)
        return self.folder / row["picture"] if row and row["picture"] else None

    def drop_old(self) -> None:
        """Details nobody refreshed for ``KEEP`` days go; a manager's match stays, to be asked again."""
        with self.lib._lock:
            old = self.lib._q(
                "SELECT series_id, picture FROM lookups WHERE fetched_at > 0 AND fetched_at < ?",
                (time.time() - KEEP,),
            )
            for r in old:
                self.lib._db.execute(
                    "DELETE FROM lookups WHERE series_id = ? AND picked = 0", (r["series_id"],)
                )
                self.lib._db.execute(
                    """UPDATE lookups SET data = '{}', episodes = '{}', seasons = '[]', picture = '',
                       fetched_at = 0, checked_at = 0 WHERE series_id = ?""",
                    (r["series_id"],),
                )
        for r in old:
            if r["picture"]:
                (self.folder / r["picture"]).unlink(missing_ok=True)
