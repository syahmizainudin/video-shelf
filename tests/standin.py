"""A stand-in for AniList and TMDB, answering as their documentation says. Tests never ask the real ones.

``python3 tests/standin.py <library folder> <port>`` runs video-shelf against it, for ``tests/e2e``.
"""

from __future__ import annotations

import json
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from videoshelf import lookup

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32 + b"poster"
TOKEN = "test.read-access_token"


def anime(ref, english, year, *, romaji="", native="", synonyms=(), form="TV", adult=False, **more):
    return {
        "id": ref,
        "title": {"romaji": romaji or english, "english": english, "native": native},
        "synonyms": list(synonyms),
        "format": form,
        "startDate": {"year": year},
        "episodes": 12,
        "genres": ["Action"],
        "description": "Bold <i>heroes</i>.<br><br>Then ~!everyone dies!~ &amp; more.",
        "coverImage": {"extraLarge": None},
        "siteUrl": "https://elsewhere.invalid/",
        "isAdult": adult,
        **more,
    }


def tv(ref, name, year, *, original="", seasons=((0, 1), (1, 2), (2, 3)), poster="/p.jpg"):
    return {
        "id": ref,
        "name": name,
        "original_name": original or name,
        "first_air_date": f"{year}-04-05",
        "overview": f"All about {name}.",
        "poster_path": poster,
        "adult": False,
        "genres": [{"id": 1, "name": "Drama"}],
        "number_of_episodes": 5,
        "seasons": [{"season_number": n, "episode_count": c} for n, c in seasons],
    }


class StandIn:
    def __init__(self):
        self.anime, self.tv = [], []
        self.requests: list[dict] = []
        self.answers: list = []  # (status, headers, body) given first, one per request
        self.picture = JPEG
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _answer(self, status, headers, body):
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _any(self, body=b""):
                outer.requests.append(
                    {"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body}
                )
                if outer.answers:
                    return self._answer(*outer.answers.pop(0))
                u = urllib.parse.urlsplit(self.path)
                if u.path.startswith("/pic/"):
                    return self._answer(200, {"Content-Type": "image/jpeg"}, outer.picture)
                got = (
                    outer.anilist(json.loads(body)) if self.command == "POST" else outer.tmdb(u, self.headers)
                )
                status, d = got
                return self._answer(status, {"Content-Type": "application/json"}, json.dumps(d).encode())

            def do_GET(self):
                self._any()

            def do_POST(self):
                self._any(self.rfile.read(int(self.headers["Content-Length"])))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        self.patches = [
            mock.patch.object(lookup, "ANILIST", self.base + "/anilist"),
            mock.patch.object(lookup, "TMDB", self.base + "/3"),
            mock.patch.object(lookup, "TMDB_PICTURES", self.base + "/pic"),
            mock.patch.object(lookup, "own_picture", lambda url: url.startswith(self.base + "/pic/")),
            mock.patch.object(lookup, "GAP", {"anilist": 0, "tmdb": 0}),
        ]
        for p in self.patches:
            p.start()

    def close(self):
        for p in self.patches:
            p.stop()
        self.server.shutdown()
        self.server.server_close()

    def anilist(self, body):
        v = body["variables"]
        if "search" in v:
            words = v["search"].lower().split()[0]
            found = [m for m in self.anime if words in json.dumps([m["title"], m["synonyms"]]).lower()]
            return 200, {"data": {"Page": {"media": found}}}
        for m in self.anime:
            if m["id"] == v["id"]:
                return 200, {"data": {"Media": m}}
        return 404, {"data": None, "errors": [{"message": "Not Found.", "status": 404}]}

    def tmdb(self, u, headers):
        if headers.get("Authorization") != f"Bearer {TOKEN}":
            return 401, {"status_message": "Invalid API key"}
        q = dict(urllib.parse.parse_qsl(u.query))
        parts = u.path.split("/")[2:]
        if parts == ["search", "tv"]:
            word = q["query"].lower().split()[0]
            return 200, {"results": [m for m in self.tv if word in m["name"].lower()]}
        if parts[0] == "find":
            return 200, {"tv_results": [{"id": m["id"]} for m in self.tv if parts[1] == f"9{m['id']}"]}
        show = next((m for m in self.tv if str(m["id"]) == parts[1]), None)
        if show is None:
            return 404, {"status_message": "not found"}
        if len(parts) == 2:
            return 200, show
        n = int(parts[3])
        count = {s["season_number"]: s["episode_count"] for s in show["seasons"]}[n]
        eps = [
            {"episode_number": i, "name": f"T{n}x{i}", "overview": f"Plot {n}x{i}"}
            for i in range(1, count + 1)
        ]
        return 200, {"episodes": eps}


def main():
    from helpers import fake_probe

    from videoshelf.library import Library
    from videoshelf.web import serve_video

    folder, port = Path(sys.argv[1]), int(sys.argv[2])
    s = StandIn()
    pic = s.base + "/pic/a.jpg"
    s.anime = [
        anime(1, "Fruits Basket", 2001, native="フルーツバスケット", coverImage={"extraLarge": pic}),
        anime(2, "Fruits Basket", 2019, native="フルーツバスケット", coverImage={"extraLarge": pic}),
    ]
    s.tv = [tv(7, "Harbour Lights", 2015, original="Hafenlichter")]
    poster = folder.parent / "poster.jpg"
    if poster.is_file():
        s.picture = poster.read_bytes()
    lib = Library(folder.parent / "video.db", probe=fake_probe, lookup="both", tmdb_key=TOKEN)
    if not lib.roots():
        lib.add_root(str(folder))
    server, _ = serve_video(port, lib)
    print("ready", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
