import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import pgs
from helpers import HAVE_FFMPEG, JPEG, CountingProbe, fake_probe, make_clip, video

from videoshelf import library
from videoshelf.library import Library

ASS = """[Script Info]
ScriptType: v4.00+

[V4+ Styles]
Format: Name, Fontname, Fontsize
Style: Default,Fancy,40

[Events]
Format: Layer, Start, End, Style, Text
Dialogue: 0,0:00:00.00,0:00:01.00,Default,{\\pos(10,20)}Hi
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "lib"
        self.root.mkdir()
        self.probe = CountingProbe()
        self.lib = Library(Path(self.tmp.name) / "db" / "video.db", probe=self.probe)

    def tearDown(self):
        self.lib.close()
        self.tmp.cleanup()

    def titles(self):
        return {s["title"]: s for s in self.lib.series_list()}


class ScanTests(Base):
    def test_layout_seasons_and_loose_files(self):
        show = self.root / "My Show"
        video(show / "Season 01" / "My.Show.S01E02.mkv")
        video(show / "Season 01" / "My.Show.S01E01.Pilot.mkv")
        video(show / "Season 2" / "Episode 03.mkv")  # the folder gives the season
        video(show / "Specials" / "My.Show.S01E99.mkv")  # Specials wins over the name
        video(self.root / "[Grp] Anime - 01 [1080p].mkv")
        video(self.root / "[Grp] Anime - 02 [1080p].mkv")
        video(self.root / "[Grp] Other - 01.mp4")
        counts = self.lib.add_root(str(self.root))
        self.assertEqual((counts["series"], counts["episodes"]), (3, 7))
        t = self.titles()
        self.assertEqual(set(t), {"My Show", "Anime", "Other"})
        eps = self.lib.episodes_of(t["My Show"]["id"])
        self.assertEqual([(e["season"], e["episode"]) for e in eps], [(1, 1), (1, 2), (2, 3), (0, 99)])
        self.assertEqual(eps[0]["title"], "Pilot")
        self.assertEqual([e["episode"] for e in self.lib.episodes_of(t["Anime"]["id"])], [1, 2])

    def test_unreadable_files_are_skipped_and_counted(self):
        video(self.root / "S" / "S01E01.mkv", b"not a video")
        video(self.root / "S" / "S01E02.mkv")
        (self.root / "S" / "notes.txt").write_text("x")
        self.lib.add_root(str(self.root))
        self.assertEqual(self.lib.scan_status["last"]["unreadable"], 1)
        self.assertEqual(self.titles()["S"]["episodes"], 1)

    def test_only_changed_files_are_probed_again(self):
        a = video(self.root / "S" / "S01E01.mkv")
        video(self.root / "S" / "S01E02.mkv")
        self.lib.add_root(str(self.root))
        self.assertEqual(len(self.probe.calls), 2)
        self.lib.scan()
        self.assertEqual(len(self.probe.calls), 2)
        a.write_bytes(b"video-changed!")
        counts = self.lib.scan()
        self.assertEqual(self.probe.calls[-1], "S01E01.mkv")
        self.assertEqual(counts["updated"], 1)

    def test_missing_keeps_progress_and_comes_back(self):
        a = video(self.root / "S" / "S01E01.mkv")
        self.lib.add_root(str(self.root))
        ep = self.lib.episodes_of(self.titles()["S"]["id"])[0]
        self.lib.set_progress(7, ep["id"], 100, 1440)
        a.rename(a.with_suffix(".bak"))
        self.assertEqual(self.lib.scan()["missing"], 1)
        self.assertEqual(self.lib.series_list(), [])
        a.with_suffix(".bak").rename(a)
        self.lib.scan()
        self.assertEqual(self.lib.episodes_of(self.titles()["S"]["id"], 7)[0]["position"], 100)

    def test_remove_root_keeps_progress(self):
        video(self.root / "S" / "S01E01.mkv")
        root = self.lib.add_root(str(self.root))
        ep = self.lib.episodes_of(self.titles()["S"]["id"])[0]
        self.lib.set_watched(1, [ep["id"]], True)
        self.assertTrue(self.lib.remove_root(root["id"]))
        self.assertEqual(self.lib.series_list(), [])
        self.lib.add_root(str(self.root))
        self.assertTrue(self.lib.episodes_of(self.titles()["S"]["id"], 1)[0]["watched"])

    def test_overlapping_folders_are_refused(self):
        (self.root / "inner").mkdir()
        self.lib.add_root(str(self.root))
        with self.assertRaises(ValueError):
            self.lib.add_root(str(self.root / "inner"))
        with self.assertRaises(ValueError):
            self.lib.add_root(str(self.root / "nope"))

    def test_symlinks_out_of_the_folder_are_not_followed(self):
        outside = Path(self.tmp.name) / "outside"
        video(outside / "S01E01.mkv")
        (self.root / "Linked").symlink_to(outside)
        os.symlink(outside / "S01E01.mkv", self.root / "S01E09.mkv")
        video(self.root / "Real" / "S01E01.mkv")
        self.lib.add_root(str(self.root))
        self.assertEqual(set(self.titles()), {"Real"})

    def test_samples_and_hidden_files_are_skipped(self):
        video(self.root / "S" / "S01E01.mkv")
        video(self.root / "S" / "S01E01-sample.mkv")
        video(self.root / "S" / "Sample" / "x.mkv")
        video(self.root / "S" / ".S01E02.mkv")
        self.lib.add_root(str(self.root))
        self.assertEqual(self.titles()["S"]["episodes"], 1)

    def test_nfo_and_sidecars(self):
        show = self.root / "Folder Name"
        video(show / "S01E01.mkv")
        (show / "S01E01.en.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n")
        (show / "S01E01.pt-BR.forced.ass").write_text("[Script Info]\n")
        (show / "S01E01-thumb.jpg").write_bytes(JPEG)
        (show / "poster.jpg").write_bytes(JPEG)
        (show / "tvshow.nfo").write_text("<tvshow><title>Real Title</title><year>2001</year></tvshow>")
        (show / "S01E01.nfo").write_text(
            "<episodedetails><title>From NFO</title><episode>4</episode></episodedetails>"
        )
        self.lib.add_root(str(self.root))
        s = self.titles()["Real Title"]
        self.assertEqual(s["year"], 2001)
        e = self.lib.episodes_of(s["id"])[0]
        self.assertEqual((e["title"], e["episode"]), ("From NFO", 4))
        self.assertEqual(
            [(t["track"], t["lang"], t["forced"]) for t in e["subs"]],
            [("x0", "en", False), ("x1", "pt-br", True), ("s0", "eng", False)],
        )
        self.assertEqual(self.lib.thumb(e["id"]), (JPEG, "image/jpeg"))
        self.assertEqual(self.lib.poster(s["id"]), (JPEG, "image/jpeg"))

    def test_a_fake_picture_is_not_served(self):
        show = self.root / "S"
        video(show / "S01E01.mkv")
        (show / "poster.jpg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
        (show / "S01E01.jpg").write_text("<svg/>")
        self.lib.ffmpeg = "/nonexistent/ffmpeg"  # no fallback frame either
        self.lib.add_root(str(self.root))
        s = self.titles()["S"]
        self.assertIsNone(self.lib.poster(s["id"]))

    def test_scan_file(self):
        video(self.root / "S" / "S01E01.mkv")
        self.lib.add_root(str(self.root))
        new = video(self.root / "S" / "S01E02.mkv")
        elsewhere = video(Path(self.tmp.name) / "else" / "S01E03.mkv")
        self.assertEqual(self.lib.scan_file(elsewhere)["added"], 0)
        self.assertEqual(self.lib.scan_file(new)["added"], 1)
        self.assertEqual(self.titles()["S"]["episodes"], 2)


class ProgressTests(Base):
    def setUp(self):
        super().setUp()
        for n in range(1, 4):
            video(self.root / "S" / f"S01E0{n}.mkv")
        self.lib.add_root(str(self.root))
        self.sid = self.titles()["S"]["id"]
        self.ids = [e["id"] for e in self.lib.episodes_of(self.sid)]

    def test_watched_past_ninety_percent(self):
        self.assertFalse(self.lib.set_progress(1, self.ids[0], 600, 1440)["watched"])
        self.assertTrue(self.lib.set_progress(1, self.ids[0], 1300, 1440)["watched"])
        e = self.lib.episodes_of(self.sid, 1)[0]
        self.assertEqual((e["watched"], e["position"]), (True, 0))
        self.lib.set_progress(1, self.ids[0], 30, 1440)  # rewatching never unwatches
        self.assertTrue(self.lib.episodes_of(self.sid, 1)[0]["watched"])

    def test_progress_is_per_user(self):
        self.lib.set_progress(1, self.ids[1], 60, 1440)
        self.assertEqual(self.lib.episodes_of(self.sid, 1)[1]["position"], 60)
        self.assertEqual(self.lib.episodes_of(self.sid, 2)[1]["position"], 0)

    def test_continue_watching(self):
        self.assertEqual(self.lib.continue_watching(1), [])
        self.assertEqual(self.lib.show(self.sid, 1)["next"], self.ids[0])
        self.lib.set_progress(1, self.ids[0], 100, 1440)
        self.assertEqual(self.lib.continue_watching(1)[0]["episode"]["id"], self.ids[0])
        self.lib.set_watched(1, [self.ids[0]], True)
        self.assertEqual(self.lib.continue_watching(1)[0]["episode"]["id"], self.ids[1])
        self.lib.set_watched(1, self.ids, True)
        self.assertEqual(self.lib.continue_watching(1), [])  # finished
        self.assertEqual(self.lib.continue_watching(None), [])

    def test_next_and_previous(self):
        e = self.lib.episode(self.ids[1])
        self.assertEqual((e["prev_id"], e["next_id"]), (self.ids[0], self.ids[2]))

    def test_favourites(self):
        self.lib.set_favourite(1, self.sid, True)
        self.assertTrue(self.lib.series_list(1)[0]["favourite"])
        self.assertFalse(self.lib.series_list(2)[0]["favourite"])
        with self.assertRaises(KeyError):
            self.lib.set_favourite(1, 999, True)

    def test_visible_folders(self):
        root_id = self.lib.roots()[0]["id"]
        self.assertEqual(len(self.lib.series_list(visible={root_id})), 1)
        self.assertEqual(self.lib.series_list(visible=set()), [])
        with self.assertRaises(KeyError):
            self.lib.episode(self.ids[0], visible=set())
        with self.assertRaises(KeyError):
            self.lib.show(self.sid, visible={root_id + 1})


class ScanStatusTests(Base):
    def test_root_ids(self):
        self.assertEqual(self.lib.root_ids(), set())
        root = self.lib.add_root(str(self.root))
        self.assertEqual(self.lib.root_ids(), {root["id"]})
        self.assertEqual(self.lib.roots(counts=False), [{"id": root["id"], "path": str(self.root)}])

    def test_one_new_file_leaves_the_last_full_scan_shown(self):
        video(self.root / "S" / "S01E01.mkv")
        self.lib.add_root(str(self.root))
        last = dict(self.lib.scan_status)
        self.assertEqual(self.lib.scan_file(video(self.root / "S" / "S01E02.mkv"))["added"], 1)
        self.assertEqual(self.lib.scan_status, last)
        self.assertEqual(self.lib.scan_file(self.root / "S" / "notes.txt")["added"], 0)  # not a video

    def test_close_stops_a_running_scan(self):
        for n in range(1, 6):
            video(self.root / "S" / f"S01E0{n}.mkv")
        root = self.lib.add_root(str(self.root), scan=False)
        probed = []

        def slow_probe(path):
            probed.append(path)
            if len(probed) == 2:
                self.lib._closed = True  # as close() does, from another thread
            return fake_probe(path)

        self.lib._probe = slow_probe
        self.lib.scan(root["id"])
        self.assertEqual(len(probed), 2)
        self.lib._closed = False
        self.assertEqual(self.lib.series_list(), [])  # nothing half-stored


class FfmpegSlotTests(Base):
    def test_a_season_page_runs_at_most_two_ffmpegs_at_once(self):
        for n in range(1, 9):
            video(self.root / "S" / f"S01E0{n}.mkv")
        self.lib.add_root(str(self.root))
        ids = [e["id"] for e in self.lib.episodes_of(self.titles()["S"]["id"])]
        running, most, calls, lock = [0], [0], [0], threading.Lock()

        def fake_run(cmd, **kw):
            with lock:
                running[0] += 1
                calls[0] += 1
                most[0] = max(most[0], running[0])
            time.sleep(0.05)
            Path(cmd[-1]).write_bytes(JPEG)
            with lock:
                running[0] -= 1

        got = []
        with mock.patch("videoshelf.library.subprocess.run", fake_run):
            # Each thumbnail asked for twice at once, as a page and a poster can.
            threads = [threading.Thread(target=lambda i=i: got.append(self.lib.thumb(i))) for i in ids + ids]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(len(got), 16)
        self.assertTrue(all(g and g[1] == "image/jpeg" for g in got))
        self.assertLessEqual(most[0], 2)
        self.assertEqual(calls[0], 8)  # one ffmpeg per episode: a request that waited uses the result


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg and ffprobe")
class RealFfmpegTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "lib"
        make_clip(self.root / "Show" / "Show.S01E01.mkv")
        self.lib = Library(Path(self.tmp.name) / "video.db")
        self.lib.add_root(str(self.root))
        self.ep = self.lib.episodes_of(self.lib.series_list()[0]["id"])[0]

    def tearDown(self):
        self.lib.close()
        self.tmp.cleanup()

    def test_probe(self):
        self.assertEqual(self.ep["container"], "matroska")
        self.assertEqual(self.ep["video"]["codec"], "h264")
        self.assertTrue(self.ep["video"]["mime"].startswith("avc1."))
        self.assertEqual(self.ep["audio"][0]["mime"], "mp4a.40.2")
        self.assertAlmostEqual(self.ep["duration"], 2, delta=0.2)

    def test_thumbnail_is_made_once_in_the_data_folder(self):
        _, kind = self.lib.thumb(self.ep["id"])
        self.assertEqual(kind, "image/jpeg")
        made = list((self.lib.data_dir / "thumbs").iterdir())
        self.assertEqual(len(made), 1)
        self.assertEqual(sorted(p.name for p in (self.root / "Show").iterdir()), ["Show.S01E01.mkv"])

    def test_embedded_subtitles_as_webvtt(self):
        vtt = self.lib.subtitle(self.ep["id"], "s0")
        self.assertTrue(vtt.startswith(b"WEBVTT"))
        self.assertIn(b"Hello", vtt)
        with self.assertRaises(KeyError):
            self.lib.subtitle(self.ep["id"], "s9")

    def test_picture_tracks_are_copied_out_once(self):
        sup = Path(self.tmp.name) / "s.sup"
        sup.write_bytes(pgs.KINDS["plain"]())
        for n in (1, 2):
            path = self.root / "Pictures" / f"Pictures.S01E0{n}.mkv"
            make_clip(path, seconds=n)
            both = path.with_name("both.mkv")
            cmd = ["ffmpeg", "-v", "error", "-copyts", "-i", str(path), "-i", str(sup), "-map", "0"]
            subprocess.run([*cmd, "-map", "1", "-c", "copy", str(both)], check=True)
            both.replace(path)
        self.lib.scan()
        show = next(s for s in self.lib.series_list() if s["title"] == "Pictures")
        one, two = (e["id"] for e in self.lib.episodes_of(show["id"]))
        tracks = self.lib.episode(one)["subs"]
        self.assertEqual([(t["text"], t["picture"]) for t in tracks], [(True, False), (False, True)])
        out = self.lib.pictures(one, "s1")
        data = out.read_bytes()
        self.assertEqual(data[:2], b"PG")
        # still at 1 second (ffmpeg counts from the first sound sample, 23 ms before the picture)
        self.assertAlmostEqual(int.from_bytes(data[2:6], "big") / 90000, 1, delta=0.05)
        self.assertEqual(len(data), sup.stat().st_size)
        with mock.patch.object(library.subprocess, "run", side_effect=AssertionError("made again")):
            self.assertEqual(self.lib.pictures(one, "s1"), out)
        for track, error in (("s0", ValueError), ("s9", KeyError)):
            with self.assertRaises(error):
                self.lib.pictures(one, track)
        with self.assertRaises(ValueError):
            self.lib.subtitle(one, "s1")
        with self.assertRaises(KeyError):
            self.lib.pictures(one, "s1", visible=set())
        os.utime(out, (1, 1))
        with mock.patch.object(library, "PICTURES_KEPT", sup.stat().st_size + 10):
            kept = self.lib.pictures(two, "s1")  # room for one: the one unused for longest goes
        self.assertEqual(sorted((self.lib.data_dir / "subs").glob("*.sup")), [kept])
        with mock.patch.object(self.lib, "ffmpeg", "/bin/false"), self.assertRaises(ValueError):
            self.lib.pictures(one, "s1")
        self.assertEqual([p for p in (self.lib.data_dir / "subs").iterdir() if p.suffix == ".tmp"], [])

    def test_styled_track_and_attached_fonts(self):
        tmp = Path(self.tmp.name)
        font, note = tmp / "Font.ttf", tmp / "note.txt"
        font.write_bytes(b"\x00\x01\x00\x00" + b"glyphs" * 50)
        note.write_text("not a font")
        extra = ["-attach", str(font), "-metadata:s:t:0", "mimetype=font/ttf"]
        extra += ["-metadata:s:t:0", f"filename={tmp / 'evil.ttf'}"]
        extra += ["-attach", str(note), "-metadata:s:t:1", "mimetype=font/ttf"]
        extra += ["-attach", str(font), "-metadata:s:t:2", "mimetype=font/ttf"]  # the same one twice
        for n in (1, 2):
            path = self.root / "Fonts" / f"Fonts.S01E0{n}.mkv"
            make_clip(path, seconds=n, extra=extra)
            path.with_suffix(".en.ass").write_text(ASS)
        self.lib.scan()
        show = next(s for s in self.lib.series_list() if s["title"] == "Fonts")
        eps = [e["id"] for e in self.lib.episodes_of(show["id"])]
        tracks = {t["track"]: t for t in self.lib.episode(eps[0])["subs"]}
        self.assertEqual([tracks["x0"]["styled"], tracks["s0"]["styled"]], [True, False])

        styled = self.lib.subtitle(eps[0], "x0", styled=True).decode()
        self.assertIn("Style: Default,Fancy,40", styled)
        self.assertIn("{\\pos(10,20)}Hi", styled)
        self.assertIn(b"WEBVTT", self.lib.subtitle(eps[0], "x0"))  # and still as plain text
        with self.assertRaises(ValueError):
            self.lib.subtitle(eps[0], "s0", styled=True)  # SRT has no styles

        names = self.lib.fonts(eps[0])
        self.assertEqual(len(names), 1)  # the text file isn't a font, the copy is the same font
        self.assertEqual(self.lib.font(eps[0], names[0]).read_bytes(), font.read_bytes())
        self.assertEqual(self.lib.fonts(eps[1]), names)
        kept = sorted(p.name for p in (self.lib.data_dir / "fonts").iterdir())
        self.assertEqual([n for n in kept if n.endswith(".font")], [f"{names[0]}.font"])  # one file for both
        self.assertEqual(len(kept), 3)  # and the two listings: nothing left from taking them out
        self.assertEqual(list(tmp.rglob("evil.ttf")), [])

        with mock.patch.object(library, "attachment_sizes", side_effect=AssertionError("asked again")):
            self.assertEqual(self.lib.fonts(eps[0]), names)
        self.lib.font(eps[0], names[0]).unlink()
        self.assertEqual(self.lib.fonts(eps[0]), names)  # gone from the cache: taken out again
        with mock.patch.object(library, "FONT_MAX", 10):
            self.lib.clear_cache()
            self.assertEqual(self.lib.fonts(eps[0]), [])
        for bad in ("../video.db", "", "0" * 64):
            with self.assertRaises(KeyError):
                self.lib.font(eps[0], bad)

    def test_fake_probe_matches_real_shape(self):
        real = self.lib._probe(self.root / "Show" / "Show.S01E01.mkv")
        p = self.root / "x.mkv"
        p.write_bytes(b"video")
        self.assertEqual(set(fake_probe(p)), set(real))
        self.assertEqual(set(fake_probe(p)["video"]), set(real["video"]))


if __name__ == "__main__":
    unittest.main()
