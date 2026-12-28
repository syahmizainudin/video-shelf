import tempfile
import unittest
from pathlib import Path

from videoshelf import nfo
from videoshelf.names import parse, season_of_dir, tidy
from videoshelf.probe import ProbeError, audio_codec_string, container_kind, summarize, video_codec_string


class NameTests(unittest.TestCase):
    def check(self, stem, **want):
        got = parse(stem)
        for k, v in want.items():
            self.assertEqual(got[k], v, f"{stem}: {k} = {got[k]!r}, want {v!r}")

    def test_season_and_episode(self):
        self.check("Show.Name.S01E02.720p.WEB.x264", season=1, episode=2, show="Show Name", title="")
        self.check("show s1e2", season=1, episode=2)
        self.check("Show.S02.E10.1080p", season=2, episode=10)
        self.check("Show 1x05 Title", season=1, episode=5, title="Title")

    def test_two_episodes_in_one_file(self):
        self.check("Show - S01E01-E02 - Pilot [1080p]", episode=1, episode_end=2, title="Pilot")
        self.check("Show - S01E03E04", episode=3, episode_end=4)

    def test_a_resolution_is_never_an_episode(self):
        self.check("Show S01E01 720p", episode=1, episode_end=None)
        self.check("Show S01E01 - 1080p", episode=1, episode_end=None)

    def test_dates(self):
        self.check(
            "The Daily 2024.05.01 Guest", season=None, episode=None, air_date="2024-05-01", title="Guest"
        )

    def test_anime_absolute_numbers(self):
        self.check("[SubsPlease] Frieren - 02 (1080p) [ABCD1234]", season=None, episode=2, show="Frieren")
        self.check("[Group] Show Name - 102v2 [1080p]", episode=102, show="Show Name")
        self.check("Show Episode 5", episode=5)
        self.check("Show.Ep.07.1080p", episode=7, show="Show")

    def test_brackets_never_give_numbers(self):
        self.check("[1080p] Show [2019]", episode=None, season=None)

    def test_nothing_matches(self):
        self.check("Random Movie", episode=None, season=None, show="Random Movie")

    def test_season_folders(self):
        self.assertEqual(season_of_dir("Season 01"), 1)
        self.assertEqual(season_of_dir("S2"), 2)
        self.assertEqual(season_of_dir("Series 3"), 3)
        self.assertEqual(season_of_dir("Specials"), 0)
        self.assertIsNone(season_of_dir("Extras x"))
        self.assertIsNone(season_of_dir("Show"))

    def test_tidy(self):
        self.assertEqual(tidy("My.Show.Name"), "My Show Name")
        self.assertEqual(tidy("[Grp] My Show (2020)"), "My Show")


def stream(**kw):
    return {
        "codec_type": "video",
        "codec_name": "h264",
        "profile": "High",
        "level": 40,
        "pix_fmt": "yuv420p",
        **kw,
    }


class ProbeTests(unittest.TestCase):
    def test_codec_strings(self):
        self.assertEqual(video_codec_string(stream()), "avc1.640028")
        self.assertEqual(
            video_codec_string(stream(profile="High 10", level=41, pix_fmt="yuv420p10le")), "avc1.6E0029"
        )
        self.assertEqual(video_codec_string(stream(profile="Constrained Baseline", level=30)), "avc1.42E01E")
        self.assertEqual(
            video_codec_string(
                stream(codec_name="hevc", profile="Main 10", level=120, pix_fmt="yuv420p10le")
            ),
            "hvc1.2.4.L120.B0",
        )
        self.assertEqual(
            video_codec_string(stream(codec_name="hevc", profile="Main", level=93)), "hvc1.1.6.L93.B0"
        )
        self.assertEqual(
            video_codec_string(stream(codec_name="vp9", profile="Profile 0", level=-99)), "vp09.00.10.08"
        )
        self.assertEqual(
            video_codec_string(stream(codec_name="av1", profile="Main", pix_fmt="yuv420p10le")),
            "av01.0.08M.10",
        )
        self.assertIsNone(video_codec_string(stream(codec_name="msmpeg4v3")))
        self.assertEqual(audio_codec_string({"codec_name": "aac", "profile": "LC"}), "mp4a.40.2")
        self.assertEqual(audio_codec_string({"codec_name": "aac", "profile": "HE-AAC"}), "mp4a.40.5")
        self.assertEqual(audio_codec_string({"codec_name": "ac3"}), "ac-3")
        self.assertIsNone(audio_codec_string({"codec_name": "pcm_s16le"}))

    def test_summarize(self):
        raw = {
            "format": {"format_name": "matroska,webm", "duration": "1420.5"},
            "streams": [
                stream(codec_name="mjpeg", disposition={"attached_pic": 1}),
                stream(width=1920, height=1080),
                {
                    "codec_type": "audio",
                    "codec_name": "eac3",
                    "channels": 6,
                    "tags": {"language": "jpn"},
                    "disposition": {"default": 1},
                },
                {"codec_type": "subtitle", "codec_name": "ass", "tags": {"title": "Full", "language": "eng"}},
                {"codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "disposition": {"forced": 1}},
            ],
        }
        s = summarize(raw)
        self.assertEqual(s["video"]["width"], 1920)  # the cover picture isn't the video
        self.assertEqual(s["duration"], 1420.5)
        self.assertEqual(s["audio"][0]["mime"], "ec-3")
        self.assertTrue(s["audio"][0]["default"])
        self.assertEqual([x["text"] for x in s["subs"]], [True, False])
        self.assertTrue(s["subs"][1]["forced"])

    def test_no_video_is_refused(self):
        with self.assertRaises(ProbeError):
            summarize({"format": {}, "streams": [{"codec_type": "audio", "codec_name": "mp3"}]})

    def test_container_kind(self):
        self.assertEqual(container_kind("matroska,webm", ".mkv"), "matroska")
        self.assertEqual(container_kind("matroska,webm", ".WEBM"), "webm")
        self.assertEqual(container_kind("mov,mp4,m4a,3gp,3g2,mj2", ".mp4"), "mp4")
        self.assertEqual(container_kind("avi", ".avi"), "other")


class NfoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_show(self):
        (self.dir / "tvshow.nfo").write_text(
            "<?xml version='1.0'?><tvshow><title>Show</title><premiered>2019-04-05</premiered><plot>P</plot>"
            "<genre>Drama</genre><genre>Comedy</genre></tvshow>\nhttps://example.invalid/tv/1\n"
        )
        self.assertEqual(
            nfo.read_show(self.dir),
            {"title": "Show", "year": 2019, "plot": "P", "genres": ["Drama", "Comedy"], "ids": {}},
        )

    def test_episode(self):
        p = self.dir / "e.nfo"
        p.write_text(
            "<episodedetails><title>T</title><season>2</season><episode>x</episode></episodedetails>"
        )
        self.assertEqual(nfo.read_episode(p), {"title": "T", "plot": "", "aired": "", "season": 2})

    def test_entities_and_doctypes_are_refused(self):
        (self.dir / "tvshow.nfo").write_text(
            '<?xml version="1.0"?><!DOCTYPE t [<!ENTITY a "aaaa">]><tvshow><title>&a;</title></tvshow>'
        )
        self.assertEqual(nfo.read_show(self.dir), {})

    def test_too_big_or_broken_gives_nothing(self):
        (self.dir / "tvshow.nfo").write_text("<tvshow><title>" + "x" * nfo.NFO_MAX + "</title></tvshow>")
        self.assertEqual(nfo.read_show(self.dir), {})
        (self.dir / "tvshow.nfo").write_text("<tvshow><title>unclosed</tvshow>")
        self.assertEqual(nfo.read_show(self.dir), {})
        self.assertEqual(nfo.read_episode(self.dir / "missing.nfo"), {})


if __name__ == "__main__":
    unittest.main()
