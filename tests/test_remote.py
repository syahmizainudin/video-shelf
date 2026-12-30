"""Videos watched while they arrive (``remote.py``), from a server on 127.0.0.1 that answers ranges slowly,
refuses, or breaks off when told to."""

import re
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from cbzwebp.web import serve
from helpers import HAVE_FFMPEG, fake_probe, make_clip, video
from test_web_cli import ApiBase

from videoshelf import remote as R
from videoshelf.library import Library
from videoshelf.web import PREFIX, page

SECRET = "zz-secret-zz"
MB = 1024 * 1024


class Source:
    """The file's server. ``ends``: how far each request may be sent (None: all). ``answers``: statuses
    given first. ``ranges``: False sends the whole file, whatever was asked for."""

    def __init__(self, data: bytes):
        self.data, self.ranges, self.answers, self.asked = data, True, [], []
        self.open = threading.Event()  # past ``hold`` it only trickles until this is set
        self.hold, self.breaks = None, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                at = int(re.match(r"bytes=(\d+)-$", self.headers["Range"])[1])
                outer.asked.append((at, self.path))
                if outer.answers:
                    self.send_response(outer.answers.pop(0))
                    self.end_headers()
                    return
                size = len(outer.data)
                at = at if outer.ranges else 0
                self.send_response(206 if outer.ranges else 200)
                if outer.ranges:
                    self.send_header("Content-Range", f"bytes {at}-{size - 1}/{size}")
                self.send_header("Content-Length", str(size - at))
                self.end_headers()
                stop = outer.breaks.pop(0) if outer.breaks else size
                hold = outer.hold if outer.hold is not None and at <= outer.hold else None
                try:
                    while at < min(size, stop):
                        slow = hold is not None and at >= hold and not outer.open.is_set()
                        if slow:
                            time.sleep(0.02)
                        end = min(at + (512 if slow else 64 * 1024), size, stop)
                        self.wfile.write(outer.data[at:end])
                        at = end
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}/{SECRET}"
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def close(self):
        self.open.set()
        self.server.shutdown()
        self.server.server_close()


class RemoteBase(ApiBase):
    SIZE = 3 * MB

    def setUp(self):
        super().setUp()
        patches = {"HEAD": 128 * 1024, "TAIL": 64 * 1024, "NEAR": 128 * 1024, "BLOCK": 32 * 1024}
        for name, value in {**patches, "SPARE": 0}.items():
            p = mock.patch.object(R, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.rem = self.lib.remotes
        self.rem._probe, self.rem.space, self.rem.backoff = fake_probe, 100 * MB, 0.01
        self.src = self.source(b"video" + bytes(i * 7 % 251 for i in range(self.SIZE)))
        self.user = 5

    def source(self, data):
        src = Source(data)
        self.addCleanup(src.close)
        return src

    def add(self, name="A Film.mkv", src=None, owner=5, **more):
        src = src or self.src
        return self.rem.add(owner, lambda: (src.url, name), **more)

    def item(self, i, owner=5):
        return next((x for x in self.rem.list(owner) if x["id"] == i), None)

    def until(self, check, what="it"):
        end = time.monotonic() + 10
        while time.monotonic() < end:
            if got := check():
                return got
            time.sleep(0.01)
        self.fail(f"waited too long for {what}")

    def state(self, i, want):
        return self.until(lambda: (x := self.item(i)) and x["state"] == want and x, want)

    def whole(self, i):
        return self.until(lambda: self.lib.episode(i)["live"]["whole"], "all of it")


class ArriveTests(RemoteBase):
    def test_start_and_end_first_then_the_rest(self):
        self.src.hold = 512 * 1024
        i = self.add()
        self.assertLess(i, 0)
        self.state(i, "playable")
        size = len(self.src.data)
        self.assertEqual([a for a, _ in self.src.asked[:2]], [0, size - 64 * 1024])
        ep = self.get("episode", id=i)[2]
        self.assertEqual(
            (ep["name"], ep["video"]["codec"], ep["live"]["whole"]), (Path(ep["path"]).name, "h264", False)
        )
        self.assertEqual(ep["title"], "A Film.mkv")
        self.assertLess(ep["live"]["arrived"], size)
        self.src.open.set()
        self.whole(i)
        self.assertEqual(Path(ep["path"]).read_bytes(), self.src.data)
        self.assertEqual(self.item(i)["arrived"], size)

    def test_a_jump_moves_the_connection(self):
        self.src.hold = 512 * 1024
        i = self.add()
        self.state(i, "playable")
        with self.get("stream", id=i)[2].open() as f:
            f.seek(2 * MB)
            self.assertEqual(f.read(1000), self.src.data[2 * MB : 2 * MB + 1000])  # the start is still held
        self.assertIn(2 * MB, [a for a, _ in self.src.asked])
        self.src.open.set()
        self.whole(i)
        self.assertEqual(Path(self.lib.episode(i)["path"]).read_bytes(), self.src.data)

    def test_the_newest_reader_wins(self):
        self.src.hold = 512 * 1024
        i = self.add()
        self.state(i, "playable")
        body = self.get("stream", id=i)[2]
        old, new = body.open(), body.open()
        with old, new:
            old.seek(1 * MB)
            new.seek(2 * MB)
            t = threading.Thread(target=old.read, args=(10,))
            with mock.patch.object(self.rem, "_next", side_effect=lambda item, at: at):  # nothing moves yet
                t.start()
            self.assertEqual(new.read(10), self.src.data[2 * MB : 2 * MB + 10])
            t.join(10)
            self.assertFalse(t.is_alive())

    def test_a_broken_connection_goes_on_with_a_fresh_address(self):
        size = len(self.src.data)
        self.src.breaks = [100 * 1024, size, size, MB]  # the start twice, the end, the rest
        asked = []

        def address():
            asked.append(1)
            return f"{self.src.url}{len(asked)}", "A.mkv"

        i = self.rem.add(5, address)
        self.whole(i)
        self.assertGreaterEqual(len(asked), 3)
        self.assertEqual(Path(self.lib.episode(i)["path"]).read_bytes(), self.src.data)

    def test_an_address_that_ran_out_and_a_busy_server(self):
        self.src.answers = [403, 503, 404]
        i = self.add()
        self.whole(i)

    def test_what_ends_it(self):
        self.src.answers = [403] * 9
        x = self.state(self.add(), "failed")
        self.assertEqual(x["message"], "the file's server refused (HTTP 403)")
        self.assertEqual(len(self.src.asked), R.TRIES)
        self.src.answers = []
        self.src.ranges = False
        self.assertIn("only sends the file from the start", self.state(self.add(), "failed")["message"])
        self.src.ranges = True
        self.assertIn("isn't a video", self.state(self.add("A.rar"), "failed")["message"])
        odd = self.rem.add(5, lambda: ("file:///etc/passwd", "a.mkv"))
        self.assertIn("web address", self.state(odd, "failed")["message"])
        junk = self.source(b"junk" * MB)
        self.assertIn("can be read", self.state(self.add(src=junk), "failed")["message"])
        self.assertEqual(list(self.rem.folder.iterdir()), [])  # nothing of them is left

    def test_what_the_host_says(self):
        def no():
            raise R.RemoteError("save your key first")

        self.assertEqual(self.state(self.rem.add(5, no), "failed")["message"], "save your key first")
        answers = [R.RemoteBusy("slow down", 0), None]

        def later():
            if (e := answers.pop(0)) is not None:
                raise e
            return self.src.url, "a.mkv"

        self.whole(self.rem.add(5, later))

    def test_the_address_never_shows(self):
        said = []

        def broken():
            raise OSError(f"no route to {self.src.url}")

        with mock.patch("builtins.print", lambda *a, **k: said.append(a)):
            i = self.rem.add(5, broken)
            self.until(lambda: self.item(i)["message"], "a message")
            j = self.rem.add(5, lambda: 1 / 0)
            self.state(j, "failed")
            self.whole(k := self.add())
        shown = repr([said, self.rem.list(5), self.lib.episode(k), self.rem._items])
        self.assertNotIn(SECRET, shown)
        self.assertIn("ZeroDivisionError", shown)

    def test_pauses_when_nobody_watches(self):
        with mock.patch.object(R, "IDLE", 0.2):
            self.src.hold = 512 * 1024
            i = self.add()
            self.until(lambda: self.rem.list(5)[0]["state"] == "playable")
            time.sleep(0.3)
            self.src.open.set()
            time.sleep(0.3)
            before = self.item(i)["arrived"]
            self.assertLess(before, len(self.src.data))
            time.sleep(0.2)
            self.assertEqual(self.item(i)["arrived"], before)  # listing it isn't watching it
            self.whole(i)  # asking for the episode is

    def test_a_reader_gives_up_when_nothing_comes(self):
        self.src.hold = 512 * 1024
        i = self.add()
        self.state(i, "playable")
        # At the hold, 600 KB is near enough to wait for; from further back the connection would jump there.
        self.until(lambda: self.item(i)["arrived"] >= (512 + 64) * 1024)
        with mock.patch.object(R, "READ_WAIT", 0.05), self.get("stream", id=i)[2].open() as f:
            f.seek(600 * 1024)
            self.assertEqual(f.read(10), b"")

    def test_an_mp4s_index_in_the_middle(self):
        def box(kind, n):
            return (n + 8).to_bytes(4, "big") + kind + b"m" * n

        data = box(b"ftyp", 16) + box(b"free", MB) + box(b"moov", 200_000) + box(b"mdat", 2 * MB)
        src = self.source(data)
        seen = []

        def probe(path):
            seen.append(Path(path).read_bytes())
            return fake_probe_ok(path)

        self.rem._probe = probe
        src.hold = 512 * 1024
        self.state(self.add("a.mp4", src), "playable")
        at = data.index(b"moov")
        self.assertEqual(seen[0][at : at + 200_000], data[at : at + 200_000])
        self.assertEqual(seen[0][2 * MB : 2 * MB + 9], bytes(9))  # and the rest is still a hole


def fake_probe_ok(path):
    from helpers import summary

    return summary(Path(path).name)


class RoomTests(RemoteBase):
    def test_off(self):
        self.rem.space = 0
        with self.assertRaisesRegex(ValueError, "turned off"):
            self.add()

    def test_too_big_or_full_until_one_is_unused(self):
        self.rem.space = MB
        self.assertIn("more than the space", self.state(self.add(), "failed")["message"])
        self.rem.space = 5 * MB
        first = self.add()
        self.whole(first)
        self.assertIn("is full", self.state(self.add(), "failed")["message"])
        self.rem._items[first].used -= R.IN_USE + 1
        self.whole(self.add())
        self.assertIsNone(self.item(first))
        self.assertEqual(len(list(self.rem.folder.iterdir())), 1)

    def test_no_disk_space(self):
        with mock.patch.object(R.shutil, "disk_usage", return_value=mock.Mock(free=MB)):
            self.assertIn("free disk space", self.state(self.add(), "failed")["message"])

    def test_closed_while_connecting_makes_no_file(self):
        asked, go = threading.Event(), threading.Event()

        def address():
            asked.set()
            go.wait(10)
            return self.src.url, "a.mkv"

        self.rem.add(5, address)
        thread = next(t for t in threading.enumerate() if t.name == "video-remote")
        self.assertTrue(asked.wait(10))
        self.rem.close()
        go.set()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertFalse(self.rem.folder.exists())

    def test_at_most_so_many(self):
        with mock.patch.object(R, "ITEMS_MAX", 1):
            self.add()
            with self.assertRaisesRegex(ValueError, "at most 1"):
                self.add()
            self.add(owner=6)  # per owner

    def test_removed_with_what_was_made_from_it(self):
        i = self.add()
        self.whole(i)
        for sub in ("subs", "converted"):
            video(self.lib.data_dir / sub / f"{i}-1-aac.mp4")
        other = video(self.lib.data_dir / "converted" / f"{i}9-1-aac.mp4")
        self.assertFalse(self.rem.remove(i, 6))
        self.assertTrue(self.rem.remove(i, 5))
        self.assertEqual([p for p in self.lib.data_dir.rglob(f"*{i}*") if p.is_file()], [other])
        self.assertEqual(list(self.rem.folder.iterdir()), [])
        self.assertEqual(self.get("episode", id=i)[0], 404)

    def test_removed_while_arriving(self):
        self.src.hold = 512 * 1024
        i = self.add()
        self.state(i, "playable")
        self.rem.remove(i, 5)
        self.src.open.set()
        self.until(lambda: not any(t.name == "video-remote" for t in threading.enumerate()), "its thread")
        self.assertEqual(list(self.rem.folder.iterdir()), [])

    def test_a_restart_removes_what_was_made_from_them(self):
        data = Path(self.tmp.name) / "again"
        kept = [video(data / "converted" / "12-3-4-aac.mp4"), video(data / "subs" / "12-s0-3.vtt")]
        for sub in ("converted", "subs", "fonts"):
            video(data / sub / "-1798614254407-s0-3.x")
        Library(Path(self.tmp.name) / "again.db", data_dir=data).close()
        self.assertEqual(sorted(p for p in data.rglob("*") if p.is_file()), sorted(kept))

    def test_a_restart_empties_the_folder(self):
        self.whole(self.add())
        keep = video(self.rem.folder / "notes.txt")
        R.Remotes(self.rem.folder, fake_probe, {".mkv"})
        self.assertEqual(list(self.rem.folder.iterdir()), [keep])


class WhoTests(RemoteBase):
    def test_only_its_owner(self):
        i = self.add()
        self.whole(i)
        gets = [("episode", {}), ("stream", {}), ("subs", {"track": "s0"}), ("fonts", {}), ("converted", {})]
        posts = [("progress", {"position": 5}), ("convert", {"audio": "aac"})]
        for who in (6, 0, None):
            self.user = who
            for action, q in gets:
                self.assertEqual(self.get(action, id=i, **q)[0], 404, (who, action))
            for action, body in posts:
                self.assertEqual(self.api.post(action, {"id": i, **body})[0], 404, (who, action))
        self.user = 5
        self.assertEqual(self.get("episode", id=i)[0], 200)
        self.perms = {"video.watch"}
        self.assertNotIn("path", self.get("episode", id=i)[2])

    def test_actions_for_the_library_only(self):
        i = self.add()
        self.whole(i)
        self.assertEqual(self.api.post("watched", {"ids": [i]})[0], 404)
        self.assertEqual(self.api.post("watched", {"ids": [self.eid, str(i)]})[0], 404)
        for action in ("favourite", "remove-root"):
            self.assertEqual(self.api.post(action, {"id": i})[0], 404)
        self.assertEqual(self.get("thumb", id=i)[0], 404)

    def test_an_owner_who_is_gone(self):
        here = [True]
        i = self.add(still=lambda: here[0])
        self.whole(i)
        here[0] = False
        self.assertEqual(self.get("episode", id=i)[0], 404)
        self.assertEqual(self.rem.list(5), [])
        self.assertEqual(list(self.rem.folder.iterdir()), [])

    def test_progress_is_kept_in_memory(self):
        i = self.add()
        self.whole(i)
        for position, watched in ((60, False), (950, True)):
            body = {"id": i, "position": position, "duration": 1000}
            self.assertEqual(
                self.api.post("progress", body)[1], {"ok": True, "saved": True, "watched": watched}
            )
            self.assertEqual(self.get("episode", id=i)[2]["position"], 0 if watched else 60)
        self.assertEqual(self.lib.continue_watching(5), [])

    def test_waits_for_the_whole_file(self):
        self.src.hold = 512 * 1024
        i = self.add()
        self.assertEqual(self.api.post("convert", {"id": i, "audio": "aac"})[1]["state"], "arriving")
        self.state(i, "playable")
        self.assertEqual(self.api.post("convert", {"id": i, "audio": "aac"})[1]["state"], "arriving")
        status, _, d = self.get("subs", id=i, track="s0")
        self.assertEqual((status, d["error"]), (400, "this video hasn't all arrived yet"))
        self.src.open.set()
        self.whole(i)
        self.lib.converter.streams = 0
        self.assertEqual(self.api.post("convert", {"id": i, "audio": "aac"})[1]["state"], "off")

    def test_over_http(self):
        self.src.hold = 512 * 1024
        i = self.add()
        self.state(i, "playable")
        server = serve(0, page(), {PREFIX: self.api})
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/api/video/stream?id={i}"
        req = urllib.request.Request(url, headers={"Range": f"bytes={2 * MB}-{2 * MB + 99_999}"})
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertEqual((r.status, r.headers["Cache-Control"]), (206, "no-store"))
            self.assertEqual(r.read(), self.src.data[2 * MB : 2 * MB + 100_000])


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class RealFfmpegTests(unittest.TestCase):
    def test_probed_with_holes_and_subtitles_when_whole(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("clip.mkv", "clip.mp4"):  # an MP4 of ffmpeg's has its index at the end
                extra = [
                    "-g",
                    "24",
                    "-b:v",
                    "6M",
                    "-x264-params",
                    "nal-hrd=cbr:force-cfr=1",
                    "-minrate",
                    "6M",
                ]
                extra += ["-maxrate", "6M", "-bufsize", "2M"]
                extra += ["-c:s", "mov_text"] if name.endswith("mp4") else []
                clip = make_clip(Path(d) / name, seconds=10, extra=extra)
                src = Source(clip.read_bytes())
                src.hold = 3 * MB
                lib = Library(
                    Path(d) / f"{name}.db", data_dir=Path(d) / f"{name}-data", remote_bytes=100 * MB
                )
                try:
                    with (
                        mock.patch.object(R, "HEAD", MB),
                        mock.patch.object(R, "TAIL", 256 * 1024),
                        mock.patch.object(R, "SPARE", 0),
                    ):
                        i = lib.remotes.add(0, lambda src=src, name=name: (src.url, name))
                        end = time.monotonic() + 20
                        while lib.episode(i)["live"]["state"] == "preparing" and time.monotonic() < end:
                            time.sleep(0.05)
                        ep = lib.episode(i)
                        self.assertEqual(ep["live"]["state"], "playable", ep["live"])
                        self.assertLess(ep["live"]["arrived"], ep["live"]["size"])
                        self.assertAlmostEqual(ep["duration"], 10, delta=0.5)
                        self.assertEqual((ep["video"]["codec"], len(ep["subs"])), ("h264", 1))
                        src.open.set()
                        while not lib.episode(i)["live"]["whole"] and time.monotonic() < end:
                            time.sleep(0.05)
                        self.assertIn(b"Hello", lib.subtitle(i, "s0"))
                        self.assertEqual(Path(ep["path"]).read_bytes(), clip.read_bytes())
                finally:
                    src.close()
                    lib.close()


if __name__ == "__main__":
    unittest.main()
