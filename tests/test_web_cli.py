import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from cbzwebp.web import FileBody, serve
from helpers import CountingProbe, video

from videoshelf import cli
from videoshelf.library import Library
from videoshelf.web import PREFIX, VideoAPI, page


class ApiBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "lib"
        video(self.root / "S" / "S01E01.mkv", b"video-0123456789")
        video(self.root / "S" / "S01E02.mkv")
        self.lib = Library(Path(self.tmp.name) / "video.db", probe=CountingProbe())
        self.lib.add_root(str(self.root))
        self.user, self.perms, self.vis = 0, {"video.watch", "video.manage"}, None
        self.api = VideoAPI(
            self.lib, user_of=lambda: self.user, can=lambda p: p in self.perms, visible=lambda: self.vis
        )
        self.sid = self.lib.series_list()[0]["id"]
        self.eid = self.lib.episodes_of(self.sid)[0]["id"]

    def tearDown(self):
        self.lib.close()
        self.tmp.cleanup()

    def get(self, action, **q):
        status, headers, body = self.api.get(action, {k: str(v) for k, v in q.items()})
        if isinstance(body, FileBody):
            return status, headers, body
        return status, headers, json.loads(body) if headers["Content-Type"] == "application/json" else body


class ApiTests(ApiBase):
    def test_lists_and_paths_only_for_managers(self):
        status, _, d = self.get("series")
        self.assertEqual(status, 200)
        self.assertIn("folder", d["series"][0])
        self.perms = {"video.watch"}
        _, _, d = self.get("series")
        self.assertNotIn("folder", d["series"][0])
        _, _, d = self.get("show", id=self.sid)
        self.assertNotIn("path", d["seasons"][0]["episodes"][0])
        _, _, d = self.get("episode", id=self.eid)
        self.assertNotIn("path", d)
        self.assertNotIn("video_roots", self.api.state())  # polled every second: no lists, no counts
        self.assertIsNone(self.api.state()["video_scan"])
        self.assertEqual(self.get("roots")[0], 403)
        self.perms = {"video.watch", "video.manage"}
        self.assertEqual([r["path"] for r in self.get("roots")[2]["roots"]], [str(self.root)])

    def test_stream_is_a_file_body_found_by_id(self):
        status, headers, body = self.get("stream", id=self.eid)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "video/x-matroska")
        self.assertIsInstance(body, FileBody)
        self.assertEqual(body.path, self.root / "S" / "S01E01.mkv")
        self.assertEqual(self.get("stream", id=999)[0], 404)
        self.assertEqual(self.get("stream", path="/etc/passwd")[0], 400)

    def test_assets_only_by_their_names(self):
        types = {"worker": "text/javascript", "glue": "text/javascript", "wasm": "application/wasm"}
        for name, ctype in {**types, "font": "font/woff2"}.items():
            status, headers, body = self.get("asset", name=name, v="1")
            self.assertEqual((status, headers["Content-Type"].split(";")[0]), (200, ctype))
            self.assertTrue(body.path.is_file())
        self.assertEqual(self.get("subs", id=self.eid, track="s0", picture="1")[0], 400)  # that one is text
        self.assertEqual(self.get("subs", id=self.eid, track="s99", picture="1")[0], 404)
        for name in ("THIRD_PARTY.txt", "../web.py", ""):
            self.assertEqual(self.get("asset", name=name)[0], 404)

    def test_without_watch_nothing(self):
        self.perms = set()
        for action in (
            "series",
            "show",
            "episode",
            "stream",
            "thumb",
            "poster",
            "subs",
            "fonts",
            "font",
            "asset",
        ):
            self.assertEqual(self.get(action, id=self.eid, name="wasm")[0], 403, action)
        self.assertEqual(self.api.post("progress", {"id": self.eid, "position": 5})[0], 403)
        self.assertEqual(self.api.state()["video_can"], {"watch": False, "manage": False, "guest": False})

    def test_manage_actions_need_manage(self):
        self.perms = {"video.watch"}
        for action, body in (("add-root", {"path": "/tmp"}), ("remove-root", {"id": 1}), ("scan", {})):
            self.assertEqual(self.api.post(action, body)[0], 403, action)

    def test_hidden_folders_are_not_found(self):
        self.vis = set()
        self.assertEqual(self.get("series")[2]["series"], [])
        for action in ("show", "episode", "stream", "thumb", "poster", "subs", "fonts", "font"):
            self.assertEqual(self.get(action, id=self.eid if action != "show" else self.sid)[0], 404, action)
        self.assertEqual(self.api.post("progress", {"id": self.eid, "position": 5})[0], 404)
        self.assertEqual(self.api.post("favourite", {"id": self.sid})[0], 404)

    def test_progress_watched_favourite(self):
        self.assertEqual(
            self.api.post("progress", {"id": self.eid, "position": 60, "duration": 1440})[1]["saved"], True
        )
        self.assertEqual(self.lib.episodes_of(self.sid, 0)[0]["position"], 60)
        ids = [e["id"] for e in self.lib.episodes_of(self.sid)]
        self.assertEqual(self.api.post("watched", {"ids": ids, "on": True})[1]["changed"], 2)
        self.assertEqual(self.api.post("favourite", {"id": self.sid, "on": True})[0], 200)
        self.assertEqual(self.api.post("watched", {"ids": "x"})[0], 400)
        self.assertEqual(self.api.post("nope", {})[0], 404)

    def test_a_guest_is_answered_but_nothing_is_saved(self):
        self.user = None
        for action, body in (
            ("progress", {"id": self.eid, "position": 60}),
            ("watched", {"ids": [self.eid]}),
            ("favourite", {"id": self.sid}),
        ):
            status, answer = self.api.post(action, body)
            self.assertEqual((status, answer["saved"]), (200, False), action)
        self.assertEqual(self.lib._q("SELECT count(*) FROM progress")[0][0], 0)
        self.assertEqual(self.lib._q("SELECT count(*) FROM series_users")[0][0], 0)
        self.assertEqual(self.get("series")[2]["continue"], [])
        self.assertTrue(self.api.state()["video_can"]["guest"])  # the page hides favourites and watched
        self.user = 0
        self.assertFalse(self.api.state()["video_can"]["guest"])

    def test_scan_runs_in_its_own_thread(self):
        video(self.root / "S" / "S01E03.mkv")
        self.assertEqual(self.api.post("scan", {})[1], {"scan": True})
        self.api._scan_thread.join(10)
        self.assertEqual(self.api.state()["video_scan"]["last"]["added"], 1)


class HttpTests(ApiBase):
    def setUp(self):
        super().setUp()
        self.server = serve(0, page(), {PREFIX: self.api})
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def test_range_requests(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{PREFIX}stream?id={self.eid}", headers={"Range": "bytes=6-9"}
        )
        with urllib.request.urlopen(req) as r:
            self.assertEqual(r.status, 206)
            self.assertEqual(r.read(), b"0123")
            self.assertEqual(r.headers["Content-Range"], "bytes 6-9/16")

    def test_page(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/") as r:
            html = r.read().decode()
        self.assertIn("<title>Video</title>", html)
        self.assertNotIn("<!--app-->", html)
        self.assertRegex(html, r'<meta name="assets" content="[0-9a-f]{12}">')
        self.assertNotIn("http://", html.replace("http://www.w3.org", ""))  # no outside requests

    def test_post_needs_json_and_origin(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{PREFIX}scan",
            data=b"{}",
            headers={"Content-Type": "application/json", "Origin": "http://evil.invalid"},
        )
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        self.assertEqual(e.exception.code, 403)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "v.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--db", self.db, *args])
        return code, out.getvalue(), err.getvalue()

    def test_needs_ffmpeg(self):
        code, _, err = self.run_cli("--ffprobe", "/nonexistent/ffprobe", "scan")
        self.assertEqual(code, 2)
        self.assertIn("needs /nonexistent/ffprobe", err)

    def test_roots_and_list_work_without_ffmpeg(self):
        with mock.patch.dict(os.environ, {"PATH": ""}):
            self.assertEqual(self.run_cli("roots")[1], "No folders yet: video-shelf add <folder>\n")
            self.assertEqual(self.run_cli("list")[1], "0 series.\n")

    def test_add_and_list(self):
        root = Path(self.tmp.name) / "lib"
        video(root / "Show" / "Show.S01E02.Title.mkv")
        with (
            mock.patch("videoshelf.cli.missing_tools", return_value=[]),
            mock.patch(
                "videoshelf.library.run_ffprobe",
                side_effect=lambda p, *_: {
                    "format": {},
                    "streams": [{"codec_type": "video", "codec_name": "h264"}],
                },
            ),
        ):
            code, out, _ = self.run_cli("add", str(root))
            self.assertEqual(code, 0, out)
            self.assertIn("1 series, 1 episode(s)", out)
            self.assertIn("S01E02     Title", self.run_cli("list")[1])
            code, _, err = self.run_cli("add", str(root / "missing"))
            self.assertEqual(code, 2)
            self.assertIn("not a folder", err)


if __name__ == "__main__":
    unittest.main()
