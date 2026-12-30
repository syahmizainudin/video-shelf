"""The page's endpoints, mounted at ``/api/video/`` on cbz-webp's console server.

Videos are sent by cbz-webp's ``FileBody``: in chunks, with one ``Range`` request answered 206, which
is what a ``<video>`` element needs to play and seek. A file is only ever found by its episode id.
"""

from __future__ import annotations

import hashlib
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from cbzwebp.web import FileBody, serve

from .library import Library
from .lookup import Closed, Paused

HERE = Path(__file__).parent
PREFIX = "/api/video/"
# Permissions a host (harbor) can withhold through ``can``. Standalone, everything is allowed.
WATCH, MANAGE = "video.watch", "video.manage"
POST_NEEDS = {
    "progress": WATCH,
    "convert": WATCH,
    "convert-many": WATCH,
    "watched": WATCH,
    "favourite": WATCH,
    "add-root": MANAGE,
    "remove-root": MANAGE,
    "scan": MANAGE,
    # Online details (lookup.py). The first asks outside too: a POST, so another site can't cause it.
    "lookup-search": MANAGE,
    "lookup-set": MANAGE,
    "lookup-clear": MANAGE,
    "lookup-refresh": MANAGE,
}
# What works on a video that is still arriving (a negative id, remote.py), and only for its owner.
REMOTE_ACTIONS = {"episode", "stream", "converted", "subs", "fonts", "font", "convert", "progress"}
DENIED = {"error": "you don't have permission for this"}
STREAM_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",  # what Chrome played in phase 0
    ".ogv": "video/ogg",
    ".avi": "video/x-msvideo",
    ".ts": "video/mp2t",
    ".m2ts": "video/mp2t",
    ".wmv": "video/x-ms-wmv",
}

# What the page needs to draw styled subtitles: JASSUB's worker and WebAssembly, built by web/ (see
# ass/THIRD_PARTY.txt). Asked for only when such a track is chosen, and only by these names.
ASSETS = {
    "worker": ("jassub-worker.js", "text/javascript; charset=utf-8"),
    "glue": ("jassub-wasm.js", "text/javascript; charset=utf-8"),
    "wasm": ("jassub.wasm", "application/wasm"),
    "font": ("default.woff2", "font/woff2"),
}


def page() -> bytes:
    """The page: ``ui.html`` with the built ``app.js`` inlined (one file, no other requests)."""
    html = (HERE / "ui.html").read_text()
    app = (HERE / "app.js").read_text() if (HERE / "app.js").is_file() else ""
    build = hashlib.sha256()
    for name, _ in ASSETS.values():
        build.update((HERE / "ass" / name).read_bytes())
    html = html.replace("<!--tmdb-->", (HERE / "tmdb.svg").read_text().strip())  # its terms ask for the logo
    html = html.replace("<!--assets-->", build.hexdigest()[:12])  # part of their addresses, for the cache
    app = app.replace("</script", "<\\/script")  # a string in the code can't end the tag
    return html.replace("<!--app-->", "<script>" + app + "</script>").encode()


def _json(obj, status: int = 200) -> tuple[int, dict, bytes]:
    return status, {"Content-Type": "application/json"}, json.dumps(obj).encode()


class VideoAPI:
    """``user_of()`` names the user a request acts for (progress and favourites are per user;
    standalone it is 0; None is a guest, whose progress is answered but not saved).
    ``can(permission)``: ``video.watch`` (browse, play, own progress), ``video.manage`` (folders,
    scans). ``visible()``: the ids of the library folders the user may see, or None for all."""

    def __init__(self, library: Library, user_of=None, can=None, visible=None):
        self.lib = library
        self.user_of = user_of or (lambda: 0)
        self.can = can or (lambda permission: True)
        self.visible = visible or (lambda: None)
        self._scan_thread: threading.Thread | None = None

    def _theirs(self, action: str, given: dict, user) -> bool:
        """False when the request names a video still arriving that isn't this user's, or can't do this."""
        ids = given.get("ids")
        for i in (given.get("id"), *(ids if isinstance(ids, list) else ())):
            try:
                n = int(i)
            except (TypeError, ValueError, OverflowError):
                continue  # refused below, like any other bad id
            if n < 0 and not (action in REMOTE_ACTIONS and self.lib.remotes.owned(n, user)):
                return False
        return True

    def _strip(self, d: dict) -> dict:
        """Server paths, and how the online lookup went, only go to managers."""
        if not self.can(MANAGE):
            d.pop("folder", None)
            d.pop("path", None)
            d.pop("lookup", None)
        return d

    def state(self) -> dict:
        # Polled every second by a host: no queries here. Folders come from GET roots.
        watch, manage = self.can(WATCH), self.can(MANAGE)
        st = self.lib.scan_status
        return {
            "video_can": {"watch": watch, "manage": manage, "guest": watch and self.user_of() is None},
            "video_scan": {
                "running": st["running"],
                "done": st["done"],
                "total": st["total"],
                "last": st["last"],
            }
            if manage
            else None,
            "video_lookup": self.lib.lookup.state() if manage else None,
        }

    def get(self, action: str, query: dict):
        if not self.can(WATCH):
            return _json(DENIED, 403)
        user, vis = self.user_of(), self.visible()
        if not self._theirs(action, query, user):
            return _json({"error": "not found"}, 404)
        try:
            if action == "roots":
                if not self.can(MANAGE):
                    return _json(DENIED, 403)
                return _json({"roots": self.lib.roots()})
            if action == "series":
                items = [self._strip(s) for s in self.lib.series_list(user, vis, query.get("q", ""))]
                return _json(
                    {
                        "series": items,
                        "continue": [self._cont(c) for c in self.lib.continue_watching(user, vis)],
                    }
                )
            if action == "show":
                d = self._strip(self.lib.show(int(query.get("id", "")), user, vis))
                for season in d["seasons"]:
                    season["episodes"] = [self._strip(e) for e in season["episodes"]]
                return _json(d)
            if action == "episode":
                return _json(self._strip(self.lib.episode(int(query.get("id", "")), user, vis)))
            if action == "stream":
                eid = int(query.get("id", ""))
                path = self.lib.file_of(eid, vis)
                ctype = STREAM_TYPES.get(path.suffix.lower(), "application/octet-stream")
                # No caching of one still arriving: an answer cut short must not be kept.
                cache = "private, max-age=3600" if eid > 0 else "no-store"
                body = FileBody(path) if eid > 0 else self.lib.remotes.body(eid)
                return 200, {"Content-Type": ctype, "Cache-Control": cache}, body
            if action == "converted":
                ep = self.lib.episode(int(query.get("id", "")), visible=vis)
                picture = str(query.get("video", "copy"))
                path = self.lib.converter.file_of(ep, str(query.get("audio", "")), picture)
                if path is None:
                    return _json({"error": "not converted (any more)"}, 404)
                return (
                    200,
                    {"Content-Type": "video/mp4", "Cache-Control": "private, max-age=3600"},
                    FileBody(path),
                )
            if action in ("thumb", "poster"):
                get = self.lib.thumb if action == "thumb" else self.lib.poster
                got = get(int(query.get("id", "")), vis)
                if got is None:
                    return _json({"error": "no picture"}, 404)
                data, ctype = got
                return 200, {"Content-Type": ctype, "Cache-Control": "private, max-age=86400"}, data
            if action == "subs" and query.get("picture") == "1":
                path = self.lib.pictures(int(query.get("id", "")), str(query.get("track", "")), vis)
                head = {"Content-Type": "application/octet-stream", "Cache-Control": "private, max-age=86400"}
                return 200, head, FileBody(path)
            if action == "subs":
                styled = query.get("styled") == "1"
                data = self.lib.subtitle(int(query.get("id", "")), str(query.get("track", "")), vis, styled)
                ctype = "text/plain" if styled else "text/vtt"
                return (
                    200,
                    {"Content-Type": f"{ctype}; charset=utf-8", "Cache-Control": "private, max-age=86400"},
                    data,
                )
            if action == "fonts":
                return _json({"fonts": self.lib.fonts(int(query.get("id", "")), vis)})
            if action == "font":
                path = self.lib.font(int(query.get("id", "")), str(query.get("name", "")), vis)
                head = {"Content-Type": "application/octet-stream", "Cache-Control": "private, max-age=86400"}
                return 200, head, FileBody(path)
            if action == "asset":
                name, ctype = ASSETS[str(query.get("name", ""))]
                head = {"Content-Type": ctype, "Cache-Control": "private, max-age=86400"}
                return 200, head, FileBody(HERE / "ass" / name)
        except (KeyError, FileNotFoundError):
            return _json({"error": "not found"}, 404)
        except ValueError as e:
            ours = action in ("subs", "fonts", "font", "converted") or str(query.get("id")).startswith("-")
            return _json({"error": str(e) if ours else "a number id is needed"}, 400)
        return _json({"error": "not found"}, 404)

    def _cont(self, c: dict) -> dict:
        self._strip(c["episode"])
        return c

    def post(self, action: str, body: dict):
        need = POST_NEEDS.get(action)
        if need is None:
            return 404, {"error": "not found"}
        if not self.can(need):
            return 403, DENIED
        user, vis = self.user_of(), self.visible()
        if not self._theirs(action, body, user):
            return 404, {"error": "not found"}
        try:
            if action == "convert-many":
                return self._convert_many(body, user, vis)
            if action == "convert":
                # A POST, so another site can't start one. Asked again every second or two while
                # waiting and every minute while watching, which keeps the job or its copy alive.
                ep = self.lib.episode(int(body["id"]), visible=vis)
                if ep["id"] < 0 and not ep["live"]["whole"]:  # it is made from the whole file
                    return 200, {"state": "arriving", "progress": 0}
                return 200, self.lib.converter.request(
                    ep,
                    str(body.get("audio", "")),
                    guest=user is None,
                    ahead=body.get("ahead") is True,
                    retry=body.get("retry") is True,
                    picture=str(body.get("video", "copy")),
                    start=body.get("start") is not False,
                )
            if action in ("progress", "watched", "favourite"):
                if action == "favourite":
                    self.lib.show(int(body["id"]), user, vis)  # 404 when it isn't visible
                    if user is None:
                        return 200, {"ok": True, "saved": False}  # a guest: answered, not saved
                    self.lib.set_favourite(user, int(body["id"]), bool(body.get("on", True)))
                    return 200, {"ok": True, "saved": True}
                ids = body.get("ids") if action == "watched" else [body.get("id")]
                if not isinstance(ids, list) or not ids:
                    raise ValueError("ids must be a list of episode ids")
                for i in ids:
                    self.lib.episode(int(i), visible=vis)  # 404 when it isn't visible
                if user is None:
                    return 200, {"ok": True, "saved": False}
                if action == "progress" and int(body["id"]) < 0:
                    got = self.lib.remotes.set_progress(
                        int(body["id"]), body.get("position", 0), body.get("duration", 0)
                    )
                    return 200, {"ok": True, "saved": True, **got}
                if action == "progress":
                    got = self.lib.set_progress(
                        user, int(body["id"]), body.get("position", 0), body.get("duration", 0)
                    )
                    return 200, {"ok": True, "saved": True, **got}
                n = self.lib.set_watched(user, ids, bool(body.get("on", True)))
                return 200, {"ok": True, "saved": True, "changed": n}
            if action.startswith("lookup-"):
                return self._lookup(action, self.lib.show(int(body["id"]), user, vis)["id"], body)
            if action == "add-root":
                return 200, self.lib.add_root(str(body.get("path", "")), scan=False) | {
                    "scan": self._start_scan()
                }
            if action == "remove-root":
                if not self.lib.remove_root(int(body["id"])):
                    return 404, {"error": "no such folder"}
                return 200, {"ok": True}
            return 200, {"scan": self._start_scan()}  # scan
        except (KeyError, FileNotFoundError):
            return 404, {"error": "not found"}
        except (TypeError, ValueError) as e:
            return 400, {"error": str(e)}

    def _lookup(self, action: str, sid: int, body: dict) -> tuple[int, dict]:
        look = self.lib.lookup
        try:
            if action == "lookup-search":
                return 200, look.search(sid, str(body.get("q", "")), str(body.get("provider", "")))
            if action == "lookup-set":
                return 200, {"ok": True, "title": look.pick(sid, str(body["provider"]), str(body["ref"]))}
            if action == "lookup-clear":
                look.clear(sid)
            else:
                look.refresh(sid)
            return 200, {"ok": True}
        except Paused as e:
            minutes = max(round(e.seconds / 60), 1)
            return 503, {"error": f"{e}: try again in about {minutes} minute{'' if minutes == 1 else 's'}"}
        except Closed:
            return 503, {"error": "shutting down"}

    def _start_scan(self) -> bool:
        """Scans run in their own thread (thousands of files to probe); progress is in the state."""
        if self._scan_thread is not None and self._scan_thread.is_alive():
            return False
        self._scan_thread = threading.Thread(target=self._scan, name="video-scan", daemon=True)
        self._scan_thread.start()
        return True

    def _convert_many(self, body: dict, user, vis):
        """The pictures of several episodes of one series: ``do`` is ``start``, ``stop`` or ``look``."""
        ids, do = body.get("ids"), body.get("do")
        if do not in ("start", "stop", "look"):
            raise ValueError("do must be start, stop or look")
        if not isinstance(ids, list) or not all(type(i) is int for i in ids):
            raise ValueError("ids must be a list of episode ids")
        if user is None:
            return 401, {"error": "sign in to have pictures converted"}
        series = int(body["id"])
        self.lib.show(series, user, visible=vis)  # KeyError when it isn't there for this user
        wanted, conv = set(ids), self.lib.converter
        eps = [e for e in self.lib.episodes_of(series, user) if e["id"] in wanted]
        if do == "start":
            conv.keep(eps, user)
        elif do == "stop":
            conv.unkeep(eps, user)
        states = zip(eps, conv.pictures(eps, user), strict=True)
        return 200, {"on": conv.pictures_on, "episodes": {str(e["id"]): s for e, s in states}}

    def _scan(self) -> None:
        try:
            self.lib.scan()
        except Exception as e:  # noqa: BLE001 - a failed scan is a note, never a dead thread with a lost reason
            self.lib.scan_status["last"] = {"error": str(e)}


def serve_video(port: int, library: Library) -> tuple[ThreadingHTTPServer, VideoAPI]:
    """This package's console: the video library page at /."""
    api = VideoAPI(library)
    return serve(port, page(), {PREFIX: api}), api
