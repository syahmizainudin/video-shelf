"""The converter: jobs, limits and the cache, with a stand-in ffmpeg that waits to be told, plus one
real conversion (skipped without ffmpeg)."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import ClassVar
from unittest import mock

from cbzwebp.web import FileBody
from helpers import HAVE_FFMPEG, CountingProbe, make_clip, video

from videoshelf import convert as C
from videoshelf.library import Library
from videoshelf.web import VideoAPI

# Writes its output, reports half way, then waits for "<gate>/<original's name>": "ok" or "fail".
FAKE = """#!{python}
import pathlib, sys, time
src, out = sys.argv[sys.argv.index("-i") + 1], pathlib.Path(sys.argv[-1])
out.write_bytes(b"converted " + pathlib.Path(src).name.encode())
print("out_time_us=720000000", flush=True)
gate = pathlib.Path({gate!r}) / pathlib.Path(src).name
for _ in range(1000):
    if gate.exists():
        break
    time.sleep(0.02)
if gate.read_text() == "fail":
    print("first line", file=sys.stderr)
    sys.exit(f"{{src}} to {{out}}: broken")
"""


class ConvertBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.root, self.gate = self.dir / "lib", self.dir / "gate"
        self.gate.mkdir()
        for n in (1, 2, 3):
            video(self.root / "S" / f"S01E0{n}.ac3.mkv")
        ffmpeg = self.dir / "ffmpeg"
        ffmpeg.write_text(FAKE.format(python=sys.executable, gate=str(self.gate)))
        ffmpeg.chmod(0o755)
        self.lib = Library(self.dir / "video.db", ffmpeg=str(ffmpeg), probe=CountingProbe())
        self.lib.add_root(str(self.root))
        self.conv = self.lib.converter
        self.conv.ffprobe = str(self.dir / "no-ffprobe")  # the stand-in tests need no real one
        self.user, self.vis = 1, None
        self.api = VideoAPI(self.lib, user_of=lambda: self.user, visible=lambda: self.vis)
        self.ids = [e["id"] for e in self.lib.episodes_of(self.lib.series_list()[0]["id"])]
        patch = mock.patch.object(C, "TICK", 0.02)
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        self.lib.close()
        self.tmp.cleanup()

    def ask(self, n, **body):
        status, answer = self.api.post("convert", {"id": self.ids[n], "audio": "aac", **body})
        self.assertEqual(status, 200, answer)
        return answer

    def finish(self, n, how="ok"):
        tmp = self.gate / "tmp"
        tmp.write_text(how)
        os.replace(tmp, self.gate / f"S01E0{n + 1}.ac3.mkv")

    def until(self, check, what=""):
        end = time.monotonic() + 10
        while time.monotonic() < end:
            if check():
                return
            time.sleep(0.01)
        self.fail(f"never happened: {what}")

    def until_state(self, n, state, **body):
        self.until(lambda: self.ask(n, **body)["state"] == state, f"{n} {state}")

    def files(self):
        return sorted(p.name for p in self.conv.folder.iterdir()) if self.conv.folder.is_dir() else []


class JobTests(ConvertBase):
    def test_from_asking_to_playing(self):
        self.assertEqual(self.ask(0)["state"], "waiting")
        self.until(lambda: self.ask(0).get("progress") == 0.5, "half way")
        q = {"id": str(self.ids[0]), "audio": "aac"}
        self.assertEqual(self.api.get("converted", q)[0], 404)  # never a half-made file
        self.finish(0)
        self.until_state(0, "ready")
        status, headers, body = self.api.get("converted", q)
        self.assertEqual((status, headers["Content-Type"]), (200, "video/mp4"))
        self.assertIsInstance(body, FileBody)
        self.assertEqual(body.path.read_bytes(), b"converted S01E01.ac3.mkv")
        self.assertEqual(body.path.parent, self.lib.data_dir / "converted")
        self.assertEqual(len(list((self.root / "S").iterdir())), 3)  # nothing next to the videos

    def test_a_changed_original_is_converted_again(self):
        self.finish(0)
        self.until_state(0, "ready")
        video(self.root / "S" / "S01E01.ac3.mkv", b"video-longer-now")
        self.assertEqual(self.ask(0)["state"], "waiting")

    def test_a_failure_says_why_without_the_path_and_can_be_retried(self):
        self.finish(0, "fail")
        self.until_state(0, "failed")
        answer = self.ask(0)
        self.assertIn("S01E01.ac3.mkv to ", answer["error"])
        self.assertIn(": broken", answer["error"])
        self.assertNotIn(str(self.dir), answer["error"])
        self.assertEqual(self.files(), [])
        self.finish(0)
        self.assertEqual(self.ask(0)["state"], "failed")  # not tried again by itself
        self.assertEqual(self.ask(0, retry=True)["state"], "waiting")
        self.until_state(0, "ready")

    def test_a_cache_folder_that_cannot_be_used(self):
        self.conv.folder.parent.mkdir(parents=True, exist_ok=True)
        self.conv.folder.write_text("a file in its place")
        self.until_state(0, "failed")
        self.assertIn("can't use the folder", self.ask(0)["error"])
        self.assertNotIn(str(self.dir), self.ask(0)["error"])

    def test_no_ffmpeg(self):
        self.conv.ffmpeg = str(self.dir / "none")
        self.until_state(0, "failed")
        self.assertIn("cannot run", self.ask(0)["error"])

    def test_one_at_a_time(self):
        self.until_state(0, "running")
        self.ask(1)
        time.sleep(0.1)
        self.assertEqual(self.ask(1)["state"], "waiting")
        self.finish(0)
        self.until_state(1, "running")
        self.conv.streams = 2  # changed while running
        self.until_state(2, "running")
        self.assertEqual(self.ask(1)["state"], "running")

    def test_a_job_nobody_asks_about_stops(self):
        self.until_state(0, "running")
        self.ask(1)
        with mock.patch.object(C, "IDLE", 0.05):
            self.until(lambda: not self.conv._jobs, "jobs dropped")
        self.assertEqual(self.files(), [])
        self.until(lambda: self.conv._thread is None, "scheduler ended")
        self.finish(0)
        self.until_state(0, "ready")  # and starts again when asked

    def test_ahead_gives_way_to_somebody_waiting(self):
        self.until_state(1, "running", ahead=True)
        self.until_state(0, "running")
        self.assertEqual(self.ask(1, ahead=True)["state"], "waiting")
        self.finish(0)
        self.until_state(1, "running", ahead=True)

    def test_somebody_waiting_is_not_pushed_out(self):
        self.until_state(1, "running", ahead=True)
        self.ask(1)  # opened now, so it's no longer ahead of time
        self.ask(0)
        time.sleep(0.1)
        self.assertEqual(self.ask(1)["state"], "running")

    def test_close_stops_jobs_and_leaves_no_parts(self):
        self.until_state(0, "running")
        self.ask(1)  # waiting: must not start as the first one is stopped
        self.until(lambda: self.files(), "a part")
        proc = next(iter(self.conv._jobs.values())).proc
        self.lib.close()
        self.assertIsNotNone(proc.poll())
        self.assertEqual(self.files(), [])
        self.assertEqual(self.conv.request(self.fake_episode(), "aac")["state"], "off")

    def fake_episode(self):
        return {
            "id": 1,
            "path": str(self.root / "S" / "S01E01.ac3.mkv"),
            "video": {"codec": "h264"},
            "audio": [],
            "duration": 1,
        }

    def test_parts_from_a_killed_process_are_removed(self):
        self.conv.folder.mkdir(parents=True)
        (self.conv.folder / "9-9-9-aac.part.mp4").write_bytes(b"x")
        self.finish(0)
        self.until_state(0, "ready")
        self.assertEqual(len(self.files()), 1)

    def test_what_cannot_work_is_refused(self):
        for body in ({"audio": "mp3"}, {"audio": ""}, {"audio": "aac -y /etc/passwd"}):
            self.assertEqual(self.api.post("convert", {"id": self.ids[0], **body})[0], 400, body)
        self.assertEqual(self.api.post("convert", {"id": 999, "audio": "aac"})[0], 404)
        ep = self.fake_episode()
        with self.assertRaises(ValueError):
            self.conv.request(ep | {"video": {"codec": "mpeg4"}}, "aac")
        with self.assertRaises(ValueError):
            self.conv.request(ep | {"audio": [{"codec": "dts"}]}, "copy")
        (self.root / "S" / "S01E01.ac3.mkv").unlink()
        self.assertEqual(self.api.post("convert", {"id": self.ids[0], "audio": "aac"})[0], 404)

    def test_hidden_folders_and_permissions(self):
        self.finish(0)
        self.until_state(0, "ready")
        q = {"id": str(self.ids[0]), "audio": "aac"}
        self.vis = set()
        self.assertEqual(self.api.post("convert", {"id": self.ids[0], "audio": "aac"})[0], 404)
        self.assertEqual(self.api.get("converted", q)[0], 404)
        self.vis, self.api.can = None, lambda p: False
        self.assertEqual(self.api.post("convert", {"id": self.ids[0], "audio": "aac"})[0], 403)
        self.assertEqual(self.api.get("converted", q)[0], 403)


class GuestTests(ConvertBase):
    def test_guests_have_their_own_limit(self):
        self.conv.streams = 3
        self.user = None
        self.until_state(0, "running")
        self.ask(1)
        time.sleep(0.1)
        self.assertEqual(self.ask(1)["state"], "waiting")
        self.user = 1
        self.until_state(1, "running")  # a signed-in user wants it too

    def test_a_user_does_not_queue_behind_guests(self):
        self.user = None
        self.until_state(0, "running")
        self.ask(1)
        self.user = 1
        self.ask(2)  # asked last
        self.finish(0)
        self.until_state(2, "running")
        self.user = None
        self.assertEqual(self.ask(1)["state"], "waiting")

    def test_guests_can_be_kept_to_what_is_already_converted(self):
        self.conv.guest_streams = 0
        self.user = None
        self.assertEqual(self.ask(0)["state"], "off")
        self.user = 1
        self.finish(0)
        self.until_state(0, "ready")
        self.user = None
        self.assertEqual(self.ask(0)["state"], "ready")

    def test_a_guest_does_not_push_out_a_users_next_episode(self):
        self.until_state(1, "running", ahead=True)
        self.user = None
        self.ask(0)
        time.sleep(0.1)
        self.assertEqual(self.ask(0)["state"], "waiting")

    def test_converting_turned_off(self):
        self.conv.streams = 0
        self.assertEqual(self.ask(0)["state"], "off")


class PictureTests(ConvertBase):
    """A converted picture takes many minutes, so it has its own rules."""

    PIC: ClassVar = {"video": "h264"}

    def job(self, n):
        return self.conv._jobs[self.conv._out(self.lib.episode(self.ids[n]), "aac", "h264")[0]]

    def test_only_with_start(self):
        self.assertEqual(self.ask(0, start=False, **self.PIC), {"state": "none"})
        self.assertEqual(self.conv._jobs, {})
        self.until_state(0, "running", **self.PIC)
        self.assertEqual(self.ask(0, start=False, **self.PIC)["state"], "running")
        self.finish(0)
        self.until_state(0, "ready", start=False, **self.PIC)
        q = {"id": str(self.ids[0]), "audio": "aac"}
        self.assertEqual(self.api.get("converted", q | self.PIC)[0], 200)
        self.assertEqual(self.api.get("converted", q)[0], 404)  # another copy, not made

    def test_it_says_how_long(self):
        self.until_state(0, "running", **self.PIC)
        self.until(lambda: self.job(0).progress == 0.5, "half way")
        self.job(0).began -= 300
        self.assertAlmostEqual(self.ask(0, **self.PIC)["left"], 300, delta=2)
        self.until_state(1, "running")
        self.assertNotIn("left", self.ask(1))  # over in a moment anyway

    def test_it_never_holds_up_the_quick_ones(self):
        self.until_state(0, "running", **self.PIC)
        self.ask(1, **self.PIC)
        self.until_state(2, "running")
        self.assertEqual(self.ask(1, **self.PIC)["state"], "waiting")  # one picture at a time
        self.conv.streams = 3
        time.sleep(0.1)
        self.assertEqual(self.ask(1, **self.PIC)["state"], "waiting")

    def test_it_goes_on_when_nobody_asks(self):
        self.until_state(0, "running", **self.PIC)
        with mock.patch.object(C, "IDLE", 0.05):
            time.sleep(0.3)
            self.assertEqual(self.job(0).state, "running")
            self.finish(0)
            self.until(lambda: not self.conv._jobs, "finished")
        self.assertEqual(self.ask(0, start=False, **self.PIC)["state"], "ready")

    def test_left_alone_it_gives_way_to_somebody_waiting(self):
        self.until_state(0, "running", **self.PIC)
        self.ask(1, **self.PIC)
        time.sleep(0.1)
        self.assertEqual(self.job(0).state, "running")  # somebody is still there
        self.job(0).seen -= C.IDLE + 1
        self.until_state(1, "running", **self.PIC)

    def test_guests_only_watch(self):
        self.user = None
        self.assertIn("sign in", self.ask(0, **self.PIC)["error"])
        self.assertEqual(self.ask(0, ahead=True, **self.PIC)["state"], "off")
        self.user = 1
        self.until_state(0, "running", **self.PIC)
        self.user = None
        self.assertEqual(self.ask(0, **self.PIC)["state"], "running")
        self.finish(0)
        self.until_state(0, "ready", **self.PIC)

    def test_turned_off(self):
        self.until_state(0, "running", **self.PIC)
        self.ask(1, **self.PIC)
        self.conv.picture_height = 0  # while one runs and one waits
        self.until(
            lambda: self.conv._out(self.lib.episode(self.ids[0]), "aac", "h264")[0] not in self.conv._jobs,
            "stopped",
        )
        self.until_state(1, "failed", **self.PIC)
        self.assertEqual(self.ask(2, **self.PIC)["state"], "off")
        self.until_state(2, "running")  # sound still is converted
        self.assertFalse([f for f in self.files() if "h264" in f])

    def test_what_the_request_may_say(self):
        for bad in ("hevc", "", "h264 -y /etc/passwd", None):
            status, _ = self.api.post("convert", {"id": self.ids[0], "audio": "aac", "video": bad})
            self.assertEqual(status, 400, bad)

    def test_room_is_for_the_copy_not_the_original(self):
        self.conv.cache_bytes = 1000  # the original is a few bytes, 24 minutes of picture isn't
        self.until_state(0, "failed", **self.PIC)
        self.assertIn("0.7 GB", self.ask(0, **self.PIC)["error"])

    def test_hdr_is_looked_at_again_for_try_again(self):
        self.conv.cache_bytes = 1000
        with mock.patch.object(self.conv, "_is_hdr", return_value=True):
            self.until_state(0, "failed", **self.PIC)
            self.conv.cache_bytes = 1 << 40
            self.ask(0, retry=True, **self.PIC)
            self.until_state(0, "running", **self.PIC)
        self.assertTrue(self.job(0).hdr)

    def test_one_copy_whatever_the_browser_hears(self):
        ep = self.lib.episode(self.ids[0])
        for codec, sound in (("aac", "copy"), ("ac3", "aac"), ("flac", "aac"), ("opus", "aac")):
            ep["audio"][0]["codec"] = codec
            asked = ("copy", "aac")
            self.assertEqual(len({self.conv._out(ep, a, "h264")[0] for a in asked}), 1, codec)
            self.assertEqual({self.conv._sound(ep, a, "h264") for a in asked}, {sound}, codec)
            self.assertEqual(self.conv._sound(ep, "copy", "copy"), "copy")

    def test_the_command(self):
        self.until_state(0, "running", **self.PIC)
        cmd = " ".join(self.conv.command(self.job(0)))
        for part in ("format=yuv420p", "-profile:v high", "-maxrate 4000000"):
            self.assertIn(part, cmd)
        self.assertNotIn("tonemap", cmd)
        self.job(0).hdr = True
        self.assertIn("tonemap", " ".join(self.conv.command(self.job(0))))


class SeasonTests(ConvertBase):
    """Many pictures queued at once: made one after another, with nobody asking."""

    def setUp(self):
        super().setUp()
        self.series = self.lib.series_list()[0]["id"]

    def many(self, do="look", ids=None, status=200):
        ids = self.ids if ids is None else ids
        got, answer = self.api.post("convert-many", {"id": self.series, "ids": ids, "do": do})
        self.assertEqual(got, status, answer)
        return answer

    def states(self):
        return [self.many()["episodes"][str(i)]["state"] for i in self.ids]

    def test_made_in_order_with_nobody_asking(self):
        self.assertEqual(self.states(), ["none"] * 3)
        self.assertEqual(self.conv._jobs, {})  # looking starts nothing
        self.many("start")
        with mock.patch.object(C, "IDLE", 0.05):
            for n in range(3):
                want = ["ready"] * n + ["running"] + ["waiting"] * (2 - n)
                self.until(lambda want=want: self.states() == want, want)
                time.sleep(0.15)  # well past IDLE
                self.assertEqual(self.states(), want)
                self.finish(n)
            self.until(lambda: self.states() == ["ready"] * 3, "all made")
        self.until(lambda: not self.conv._jobs and self.conv._thread is None, "nothing left running")

    def test_gives_way_and_carries_on(self):
        self.many("start")
        self.until(lambda: self.states()[0] == "running", "the first")
        self.until_state(2, "running", video="h264")  # somebody opens the third
        self.assertEqual(self.states()[0], "waiting")
        self.finish(2)
        self.until(lambda: self.states() == ["running", "waiting", "ready"], "back to the first")

    def test_a_guest_doesnt_change_the_order(self):
        self.many("start")
        self.until(lambda: self.states()[0] == "running", "the first")
        self.user = None
        for start in (False, True):  # the player asks this for as long as it's open
            self.assertEqual(self.ask(2, start=start, video="h264")["state"], "waiting")
            time.sleep(0.15)
            self.user = 1
            self.assertEqual(self.states(), ["running", "waiting", "waiting"])
            self.user = None

    def test_a_late_failure_is_still_shown(self):
        self.many("start")
        self.until(lambda: self.states()[0] == "running", "the first")
        self.job_of(0).seen -= 2 * C.KEEP_FAILED  # queued days ago
        self.finish(0, "fail")
        self.until(lambda: self.states()[0] == "failed", "failed")
        time.sleep(0.1)
        self.assertEqual(self.states()[0], "failed")
        self.job_of(0).failed -= C.KEEP_FAILED + 1
        self.until(lambda: self.states()[0] == "none", "forgotten a day later")

    def job_of(self, n):
        return self.conv._jobs[self.conv._out(self.lib.episode(self.ids[n]), "aac", "h264")[0]]

    def test_stop_is_only_for_your_own(self):
        self.many("start")
        self.until(lambda: self.states()[0] == "running", "the first")
        self.user = 2
        self.many("start", self.ids[1:2])
        self.assertFalse(self.many()["episodes"][str(self.ids[0])]["mine"])
        self.assertTrue(self.many()["episodes"][str(self.ids[1])]["mine"])
        self.user = 1
        self.many("stop")
        self.until(lambda: self.states() == ["none", "running", "none"], "only the other user's is left")
        self.many("stop")  # not theirs
        self.assertEqual(self.states()[1], "running")
        self.user = 2
        self.many("stop")
        self.until(lambda: self.states() == ["none"] * 3, "stopped")
        self.assertEqual([f for f in self.files() if "h264" in f], [])

    def test_stop_leaves_one_somebody_waits_for(self):
        self.many("start")
        self.until_state(0, "running", video="h264")  # it is open in a player
        self.many("stop")
        time.sleep(0.1)
        self.assertEqual(self.states(), ["running", "none", "none"])

    def test_a_failure_doesnt_stop_the_rest_and_start_tries_again(self):
        self.finish(0, "fail")
        self.many("start")
        self.until(lambda: self.states() == ["failed", "running", "waiting"], "the next one")
        with mock.patch.object(C, "IDLE", 0.02):
            time.sleep(0.2)
            self.assertEqual(self.states()[0], "failed")  # still shown
        (self.gate / "S01E01.ac3.mkv").unlink(missing_ok=True)
        self.finish(0)
        self.many("start")
        self.finish(1)
        self.finish(2)
        self.until(lambda: self.states() == ["ready"] * 3, "all made")

    def test_it_never_removes_its_own_copies_for_room(self):
        self.many("start")
        self.until(lambda: self.states()[0] == "running", "the first")
        job = self.conv._jobs[self.conv._out(self.lib.episode(self.ids[2]), "aac", "h264")[0]]
        job.size, self.conv.cache_bytes = 500, 1000
        copies = {}
        for name, when in (("old", job.batch - 2000), ("mine", job.batch + 1)):
            copies[name] = self.conv.folder / f"{name}.mp4"
            copies[name].write_bytes(b"x" * 400)
            os.utime(copies[name], (when, when))
        with mock.patch.object(C, "IN_USE", -1000):  # none is in use
            self.assertTrue(self.conv._make_room(job, []))
            self.assertEqual([p.exists() for p in copies.values()], [False, True])
            job.size = 700
            with self.assertRaisesRegex(ValueError, "is full"):
                self.conv._make_room(job, [])
            self.assertTrue(copies["mine"].exists())
            job.ahead = False  # somebody waits for it: then the usual rule
            self.assertTrue(self.conv._make_room(job, []))
            self.assertFalse(copies["mine"].exists())

    def test_turned_off(self):
        self.conv.picture_height = 0
        self.assertFalse(self.many()["on"])
        self.assertIn("turned off", self.many("start", status=400)["error"])

    def test_who_and_what(self):
        self.many("everything", status=400)
        self.many("start", ids="all", status=400)
        self.many("start", ids=["1"], status=400)
        self.assertEqual(self.many("start", ids=[999])["episodes"], {})  # not of this series
        self.vis = set()
        self.many("start", status=404)
        self.vis, self.user = None, None
        for do in ("start", "stop", "look"):
            self.many(do, status=401)
        self.assertEqual(self.conv._jobs, {})


class CacheTests(ConvertBase):
    SIZE = len(b"video-bytes")

    def old(self, n, seconds=C.IN_USE + 60):
        out, _ = self.conv._out(self.lib.episode(self.ids[n]), "aac")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"x" * self.SIZE)
        os.utime(out, (time.time() - seconds,) * 2)
        return out

    def test_the_longest_unused_goes_first(self):
        a, b = self.old(0, 5000), self.old(1, 9000)
        self.conv.cache_bytes = 2 * self.SIZE
        self.until_state(2, "running")
        self.assertTrue(a.exists())
        self.assertFalse(b.exists())

    def test_a_copy_in_use_stays_and_the_new_one_waits(self):
        a = self.old(0)
        self.conv.cache_bytes = self.SIZE
        self.assertEqual(self.ask(0)["state"], "ready")  # the player's report counts as use
        self.until(lambda: "room" in self.ask(1).get("note", ""), "waiting for room")
        self.assertTrue(a.exists())
        os.utime(a, (1, 1))
        self.until_state(1, "running")

    def test_a_file_that_can_never_fit(self):
        a = self.old(0)
        self.conv.cache_bytes = self.SIZE - 1
        self.until_state(1, "failed")
        self.assertIn("space for converted files", self.ask(1)["error"])
        self.assertTrue(a.exists())  # nothing removed for nothing

    def test_a_full_disk(self):
        with mock.patch.object(C.shutil, "disk_usage", return_value=mock.Mock(free=3)):
            self.until_state(1, "failed")
        self.assertIn("free disk space", self.ask(1)["error"])


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class RealConvertTests(unittest.TestCase):
    def streams(self, path):
        done = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)],
            capture_output=True,
            check=True,
        )
        return json.loads(done.stdout)["streams"]

    def test_ac3_to_aac_keeps_the_picture(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "lib"
            make_clip(root / "Show" / "S01E01.mkv", extra=["-c:a", "ac3", "-ac", "6"])
            lib = Library(Path(tmp) / "video.db")
            self.addCleanup(lib.close)
            lib.add_root(str(root))
            ep = lib.episode(lib.episodes_of(1)[0]["id"])
            self.assertEqual(ep["audio"][0]["codec"], "ac3")
            for audio, codec, channels in (("aac", "aac", 2), ("copy", "ac3", 6)):
                end = time.monotonic() + 30
                while (got := lib.converter.request(ep, audio))["state"] != "ready":
                    self.assertNotEqual(got["state"], "failed", got)
                    self.assertLess(time.monotonic(), end)
                    time.sleep(0.05)
                out = lib.converter.file_of(ep, audio)
                v, a = self.streams(out)  # no subtitle or chapter track
                self.assertEqual((v["codec_name"], v["width"]), ("h264", 320))
                self.assertEqual((a["codec_name"], a["channels"]), (codec, channels))
                data = out.read_bytes()
                self.assertLess(data.index(b"moov"), data.index(b"mdat"))  # plays before it's all read

    def test_pictures_any_browser_plays(self):
        """10 bits, HDR, upright, very wide, odd sides and an old codec: all become 8-bit H.264 that fits."""
        x265 = ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le"]
        pq = "log-level=error:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "lib"
            for name, size, extra in (
                ("ten", "640x360", [*x265, "-x265-params", "log-level=error"]),
                ("hdr", "640x360", [*x265, "-x265-params", pq]),
                ("big", "1280x720", []),
                ("tall", "360x1000", []),
                ("wide", "1500x400", []),
                ("odd", "321x181", ["-pix_fmt", "yuv444p"]),
                ("old", "640x360", ["-c:v", "mpeg2video"]),
            ):
                make_clip(
                    root / "Show" / f"{name}.mkv",
                    1,
                    ["-vf", f"scale={size.replace('x', ':')},setsar=1", *extra],
                )
            lib = Library(Path(tmp) / "video.db", picture_height=480)
            self.addCleanup(lib.close)
            lib.add_root(str(root))
            want = {
                "ten": (640, 360),
                "hdr": (640, 360),
                "big": (854, 480),
                "tall": (308, 854),
                "wide": (854, 228),
                "odd": (320, 180),
                "old": (640, 360),
            }
            for ep in lib.episodes_of(1):
                name = Path(ep["path"]).stem
                with self.subTest(name):
                    end = time.monotonic() + 30
                    while (got := lib.converter.request(ep, "aac", picture="h264"))["state"] != "ready":
                        self.assertNotEqual(got["state"], "failed", got)
                        self.assertLess(time.monotonic(), end)
                        time.sleep(0.05)
                    v, a = self.streams(lib.converter.file_of(ep, "aac", "h264"))
                    self.assertEqual(
                        (v["codec_name"], v["profile"], v["pix_fmt"], a["codec_name"]),
                        ("h264", "High", "yuv420p", "aac"),
                    )
                    for side, asked in zip((v["width"], v["height"]), want[name], strict=True):
                        self.assertAlmostEqual(side, asked, delta=6)  # even sides, same shape
                    self.assertEqual(lib.converter._is_hdr(ep["path"]), name == "hdr")
                    if name == "big":
                        self.assertEqual((v["width"], v["height"]), (854, 480))
                    if name == "hdr":
                        self.assertEqual(v.get("color_transfer"), "bt709")

    def test_every_sound_the_page_copies_goes_in_an_mp4(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "lib"
            encoders = {"aac": "aac", "mp3": "libmp3lame", "opus": "libopus", "flac": "flac", "eac3": "eac3"}
            for name, encoder in encoders.items():
                make_clip(root / "Show" / f"{name}.mkv", 1, ["-c:a", encoder])
            lib = Library(Path(tmp) / "video.db")
            self.addCleanup(lib.close)
            lib.add_root(str(root))
            for ep in lib.episodes_of(1):
                codec = Path(ep["path"]).stem
                end = time.monotonic() + 30
                while (got := lib.converter.request(ep, "copy"))["state"] != "ready":
                    self.assertNotEqual(got["state"], "failed", got)
                    self.assertLess(time.monotonic(), end)
                    time.sleep(0.05)
                _, a = self.streams(lib.converter.file_of(ep, "copy"))
                self.assertEqual(a["codec_name"], codec)


if __name__ == "__main__":
    unittest.main()
