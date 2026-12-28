import json
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import CountingProbe, video
from standin import JPEG, TOKEN, StandIn, anime, tv

from videoshelf import lookup
from videoshelf.library import Library
from videoshelf.lookup import Closed, LookupFailed, Paused, Services, choose, plain, queries, score
from videoshelf.web import VideoAPI


def cand(*names, year=None, **more):
    return {"names": list(names), "year": year, **more}


class MatchTests(unittest.TestCase):
    def test_scores(self):
        self.assertEqual(score("show name", None, cand("Show: Name!")), 1.0)
        self.assertEqual(score("Pokémon & Co", None, cand("pokemon and co")), 1.0)
        for theirs in ("Sword Art Online II", "Sword Art Online 2", "Sword Art Online 2nd Season"):
            self.assertLess(score("Sword Art Online", None, cand(theirs)), lookup.CLEAR, theirs)
        self.assertLess(
            score("A Rather Long Show Title 2", None, cand("A Rather Long Show Title")), lookup.CLEAR
        )
        self.assertLess(score("Show", 2019, cand("Show", year=2001)), lookup.CLEAR)
        self.assertGreater(score("Show", 2019, cand("Show", year=2020)), lookup.CLEAR)

    def test_only_a_clear_match_is_taken(self):
        old, new = cand("Fruits Basket", year=2001), cand("Fruits Basket", year=2019)
        self.assertEqual(choose("Fruits Basket", None, [old, new]), ("unsure", None))
        self.assertEqual(choose("Fruits Basket", 2019, [old, new]), ("clear", new))
        film = cand("Fruits Basket", aside=True)
        self.assertEqual(choose("Fruits Basket", None, [film, new]), ("clear", new))
        self.assertEqual(choose("Fruits Basket", None, [cand("Something Else")]), ("none", None))
        self.assertEqual(choose("x", None, []), ("none", None))

    def test_an_alternative_name_is_only_a_hint(self):
        """As AniList answers "Demon Slayer": another series lists it as a synonym."""
        wrong = cand("Onigiri", synonyms=["Demon Slayer"], year=2016)
        right = cand("Demon Slayer: Kimetsu no Yaiba", "Kimetsu no Yaiba", year=2019)
        self.assertEqual(choose("Demon Slayer", None, [wrong, right]), ("unsure", None))
        self.assertEqual(choose("Kimetsu no Yaiba", None, [wrong, right]), ("clear", right))

    def test_a_year_in_their_name_is_not_part_of_it(self):
        """As AniList answers: the 2001 series has the bare name, the remake has its year in it."""
        old, new = cand("Fruits Basket", year=2001), cand("Fruits Basket (2019)", year=2019)
        self.assertEqual(choose("Fruits Basket", None, [old, new]), ("unsure", None))
        self.assertEqual(choose("Fruits Basket", 2019, [old, new]), ("clear", new))
        self.assertEqual(choose("Fruits Basket", 2001, [old, new]), ("clear", old))
        self.assertEqual(score("(2019)", None, cand("(2019)")), 1.0)

    def test_a_year_at_the_end_may_be_the_title(self):
        self.assertEqual(queries("Space 1999", None), [("Space 1999", None), ("Space", 1999)])
        self.assertEqual(queries("1923", None), [("1923", None)])

    def test_plain_text(self):
        self.assertEqual(plain("A <b>b</b><br>\n<br/>c ~!x\ny!~&lt;script&gt;"), "A b\n\nc <script>")
        self.assertEqual(plain(None), "")


class Base(unittest.TestCase):
    MODE = "both"

    def setUp(self):
        self.web = StandIn()
        self.addCleanup(self.web.close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "lib"
        self.root.mkdir()
        self.lib = self.open()
        self.addCleanup(lambda: self.lib.close())

    def open(self, mode=None, key=TOKEN):
        lib = Library(
            Path(self.tmp.name) / "video.db", probe=CountingProbe(), lookup=mode or self.MODE, tmdb_key=key
        )
        lib.lookup.kick = lambda: None  # each test runs the worker's round itself
        return lib

    def add(self, *files):
        for f in files:
            video(self.root / f)
        if self.lib.roots():
            self.lib.scan()
        else:
            self.lib.add_root(str(self.root))

    def one(self):
        [s] = self.lib.series_list()
        return s

    def paths(self):
        return [r["path"] for r in self.web.requests]


class LookupTests(Base):
    def test_fills_what_the_files_do_not_say(self):
        self.web.tv = [tv(7, "Harbour Lights", 2015, original="Hafenlichter")]
        self.add("harbour.lights (2015)/S01E01.mkv", "harbour.lights (2015)/S02E03.Own.Title.mkv")
        self.lib.lookup.run()
        s = self.one()
        self.assertEqual(s["title"], "harbour lights")  # never renamed
        self.assertEqual(
            (s["original"], s["year"], s["plot"], s["genres"]),
            ("Hafenlichter", 2015, "All about Harbour Lights.", ["Drama"]),
        )
        self.assertEqual(s["credit"], {"provider": "tmdb", "url": "https://www.themoviedb.org/tv/7"})
        eps = self.lib.episodes_of(s["id"])
        self.assertEqual(
            [(e["title"], e["plot"]) for e in eps], [("T1x1", "Plot 1x1"), ("Own Title", "Plot 2x3")]
        )
        self.assertEqual(self.lib.episode(eps[0]["id"])["title"], "T1x1")
        self.assertEqual(self.lib.poster(s["id"]), (JPEG, "image/jpeg"))
        # A scan writes the series anew from the files; what was looked up stays.
        self.lib.scan()
        self.assertEqual(self.one()["plot"], "All about Harbour Lights.")
        n = len(self.web.requests)
        self.lib.lookup.run()  # nothing is due
        self.assertEqual(len(self.web.requests), n)

    def test_what_is_sent(self):
        self.web.anime = [anime(1, "Some Show", 2020)]
        self.add("Secret Place/x.mkv", "[Grp] Some Show - 01.mkv")
        self.lib.lookup.run()
        everything = json.dumps([{**r, "body": r["body"].decode()} for r in self.web.requests])
        self.assertNotIn(self.tmp.name, everything)
        self.assertNotIn("Grp", everything)
        self.assertNotIn(".mkv", everything)
        for r in self.web.requests:
            self.assertRegex(r["headers"]["User-Agent"], r"^video-shelf/[\d.]+$")
            self.assertNotIn(TOKEN, r["path"])
            self.assertEqual("Authorization" in r["headers"], r["path"].startswith("/3/"))
        sent = [json.loads(r["body"]) for r in self.web.requests if r["body"]]
        self.assertEqual(
            [b["variables"] for b in sent], [{"search": "Some Show"}, {"search": "Secret Place"}]
        )

    def test_local_details_and_poster_win(self):
        self.web.tv = [tv(7, "Show", 2015)]
        self.add("Show/S01E01.mkv")
        (self.root / "Show" / "tvshow.nfo").write_text(
            "<tvshow><title>Show</title><year>2014</year><plot>Mine</plot><genre>Own</genre></tvshow>"
        )
        (self.root / "Show" / "poster.jpg").write_bytes(JPEG + b"own")
        self.lib.scan()
        self.lib.lookup.run()
        s = self.one()
        self.assertEqual((s["year"], s["plot"], s["genres"]), (2014, "Mine", ["Own"]))
        self.assertEqual(self.lib.poster(s["id"])[0], JPEG + b"own")

    def test_ids_from_the_nfo_search_nothing(self):
        self.web.tv = [tv(7, "Quite Another Name", 1990)]
        for i, tag in enumerate(
            (
                '<uniqueid type="tmdb">7</uniqueid>',
                "<tmdbid>7</tmdbid>",
                '<uniqueid type="tvdb">97</uniqueid>',
            )
        ):
            video(self.root / f"S{i}" / "S01E01.mkv")
            (self.root / f"S{i}" / "tvshow.nfo").write_text(f"<tvshow>{tag}</tvshow>")
        self.add()
        self.lib.lookup.run()
        self.assertEqual([s["original"] for s in self.lib.series_list()], ["Quite Another Name"] * 3)
        self.assertFalse([p for p in self.paths() if "search" in p])
        self.assertEqual(len([p for p in self.paths() if "/find/97?external_source=tvdb_id" in p]), 1)

    def test_an_id_added_later_replaces_a_searched_match(self):
        self.web.tv = [tv(7, "Show", 2015), tv(8, "Right One", 2016)]
        self.add("Show/S01E01.mkv")
        self.lib.lookup.run()
        (self.root / "Show" / "tvshow.nfo").write_text("<tvshow><tmdbid>8</tmdbid></tvshow>")
        self.lib.scan()
        self.lib.lookup.run()
        self.assertEqual(self.one()["original"], "Right One")
        self.assertEqual(self.lib.lookup.due(), [])

    def test_unsure_waits_for_a_manager(self):
        self.web.anime = [anime(1, "Fruits Basket", 2001), anime(2, "Fruits Basket", 2019)]
        self.web.tv = [tv(7, "Fruits Basket", 2019)]
        self.add("[Grp] Fruits Basket - 01.mkv")
        self.lib.lookup.run()
        s = self.one()
        self.assertEqual((s["lookup"]["status"], s["credit"]), ("unsure", None))
        self.assertFalse([p for p in self.paths() if p.startswith("/3/")])  # a near miss isn't sent on
        self.assertEqual(self.lib.lookup.due(), [])
        found = self.lib.lookup.search(s["id"], "")
        self.assertEqual([(r["ref"], r["year"]) for r in found["results"]], [("1", 2001), ("2", 2019)])
        self.assertEqual(self.lib.lookup.pick(s["id"], "anilist", "2"), "Fruits Basket")
        s = self.one()
        self.assertEqual((s["year"], s["lookup"]["picked"]), (2019, True))
        self.assertEqual(s["plot"], "Bold heroes.\n\nThen  & more.")
        self.assertEqual(s["credit"]["url"], "https://anilist.co/anime/2")  # never the address they send

    def test_adult_entries_are_left_out(self):
        self.web.anime = [anime(1, "Show", 2001, adult=True)]
        self.add("[G] Show - 01.mkv")
        self.lib.lookup.run()
        self.assertEqual(self.one()["lookup"]["status"], "none")
        self.assertIn("isAdult: false", self.web.requests[0]["body"].decode())

    def test_who_is_asked_first(self):
        self.add("[G] Anime - 01.mkv", "Drama/S01E01.mkv")
        by = {s["title"]: s["id"] for s in self.lib.series_list()}
        self.assertEqual(self.lib.lookup.order(by["Anime"])[0], "anilist")
        with mock.patch.object(
            self.lib, "_q", return_value=[{"path": "/x/a.mkv", "probe": '{"audio":[{"lang":"eng"}]}'}]
        ):
            self.assertEqual(self.lib.lookup.order(by["Drama"])[0], "tmdb")
        self.lib.close()
        self.lib = self.open("both", key="")
        self.assertEqual(self.lib.lookup.on, ("anilist",))  # no token: TMDB is off

    def test_a_pick_stays_and_clear_means_no(self):
        self.web.tv = [tv(7, "Show", 2015), tv(8, "Other", 2016)]
        self.add("Show/S01E01.mkv")
        sid = self.one()["id"]
        self.lib.lookup.pick(sid, "tmdb", "8")
        with mock.patch.object(lookup.time, "time", return_value=time.time() + 31 * lookup.DAY):
            self.assertEqual(self.lib.lookup.due(), [sid])
            self.lib.lookup.run()
        self.assertEqual(self.one()["original"], "Other")
        self.lib.lookup.clear(sid)
        s = self.one()
        self.assertEqual((s["credit"], s["plot"], s["lookup"]["status"]), (None, "", "off"))
        self.assertEqual(list(self.lib.lookup.folder.iterdir()), [])
        with mock.patch.object(lookup.time, "time", return_value=time.time() + 400 * lookup.DAY):
            self.assertEqual(self.lib.lookup.due(), [])
        self.lib.lookup.refresh(sid)  # asked for: from the start
        self.assertEqual(self.one()["original"], "Show")

    def test_cleared_or_picked_while_the_worker_was_asking(self):
        self.web.tv = [tv(7, "Show", 2015), tv(8, "Other", 2016)]
        self.add("Show/S01E01.mkv")
        sid = self.one()["id"]
        details = self.lib.lookup.services.details

        def during(act):
            def run(*a):
                got = details(*a)
                self.lib.lookup.services.details = details
                act()
                return got

            self.lib.lookup.services.details = run
            self.lib.lookup.look(sid)

        during(lambda: self.lib.lookup.clear(sid))
        self.assertEqual(self.one()["lookup"]["status"], "off")
        with self.lib._lock:
            self.lib._db.execute("DELETE FROM lookups")
        during(lambda: self.lib.lookup.pick(sid, "tmdb", "8"))
        self.assertEqual(self.one()["original"], "Other")

    def test_a_service_turned_off_is_never_asked(self):
        self.web.tv = [tv(7, "Show", 2015)]
        self.add("Show/S01E01.mkv")
        sid = self.one()["id"]
        self.lib.lookup.pick(sid, "tmdb", "7")
        self.lib.close()
        self.lib = self.open("anilist")
        self.web.requests.clear()
        self.lib.lookup.refresh(sid)
        for ask in (lambda s: s.search("tmdb", "x"), lambda s: s.picture("tmdb", self.web.base + "/pic/a")):
            with self.assertRaisesRegex(LookupFailed, "TMDB is turned off"):
                ask(self.lib.lookup.services)
        self.assertEqual(self.web.requests, [])
        self.assertEqual((self.one()["plot"], self.one()["lookup"]["picked"]), ("All about Show.", True))

    def test_a_failed_pick_keeps_the_old_match(self):
        self.web.tv = [tv(7, "Show", 2015)]
        self.add("Show/S01E01.mkv")
        self.lib.lookup.run()
        with self.assertRaisesRegex(LookupFailed, "TMDB answered 404"):
            self.lib.lookup.pick(self.one()["id"], "tmdb", "99")
        self.assertEqual(self.one()["credit"]["url"], "https://www.themoviedb.org/tv/7")

    def test_episodes_numbered_straight_through(self):
        self.web.tv = [tv(7, "Show", 2015, seasons=((0, 9), (1, 2), (2, 3), (3, 5)))]
        self.add(*(f"[G] Show - {n:02}.mkv" for n in (1, 3, 5)))
        self.lib.lookup.run()
        self.assertEqual(
            [e["title"] for e in self.lib.episodes_of(self.one()["id"])], ["T1x1", "T2x1", "T2x3"]
        )
        self.assertFalse([p for p in self.paths() if p.endswith("/season/3")])  # not needed

    def test_a_new_season_is_asked_for(self):
        self.web.tv = [tv(7, "Show", 2015)]
        self.add("Show/S01E01.mkv")
        self.lib.lookup.run()
        self.add("Show/S02E01.mkv")
        self.assertEqual(self.lib.lookup.due(), [self.one()["id"]])
        self.lib.lookup.run()
        self.assertEqual(self.lib.episodes_of(self.one()["id"])[1]["title"], "T2x1")
        self.add("Show/S09E01.mkv")  # one TMDB doesn't know is asked about once
        self.lib.lookup.run()
        self.assertEqual(self.lib.lookup.due(), [])

    def test_old_details_go_and_a_pick_is_remembered(self):
        self.web.tv = [tv(7, "Show", 2015), tv(8, "Other", 2016)]
        self.add("Show/S01E01.mkv", "Other/S01E01.mkv")
        ids = {s["title"]: s["id"] for s in self.lib.series_list()}
        self.lib.lookup.pick(ids["Other"], "tmdb", "8")
        self.lib.lookup.run()
        with self.lib._lock:
            self.lib._db.execute("UPDATE lookups SET fetched_at = fetched_at - ?", (lookup.KEEP + 60,))
        self.lib.close()
        self.lib = self.open("off")
        self.assertEqual([s["plot"] for s in self.lib.series_list()], ["", ""])
        self.assertEqual(list(self.lib.lookup.folder.iterdir()), [])
        rows = self.lib._q("SELECT series_id, ref, picked FROM lookups")
        self.assertEqual([tuple(r) for r in rows], [(ids["Other"], "8", 1)])
        self.lib.close()
        self.lib = self.open()
        self.lib.lookup.run()
        self.assertEqual({s["original"] for s in self.lib.series_list()}, {"Show", "Other"})

    def test_off_asks_nothing_and_keeps_showing(self):
        self.web.tv = [tv(7, "Show", 2015)]
        self.add("Show/S01E01.mkv")
        self.lib.lookup.run()
        n = len(self.web.requests)
        self.lib.close()
        self.lib = self.open("off")
        del self.lib.lookup.kick
        self.lib.scan()
        self.assertIsNone(self.lib.lookup._thread)
        self.assertEqual((len(self.web.requests), self.one()["plot"]), (n, "All about Show."))
        with self.assertRaisesRegex(ValueError, "off"):
            self.lib.lookup.search(self.one()["id"], "x")

    def test_pictures(self):
        self.web.tv = [tv(7, "Show", 2015)]
        self.web.picture = b"<svg onload=alert(1)>"
        self.add("Show/S01E01.mkv")
        self.lib.lookup.run()
        self.assertEqual((self.one()["poster_v"], self.one()["plot"]), ("", "All about Show."))
        self.assertEqual(self.lib.lookup.due(), [])
        self.web.picture = JPEG
        self.lib.lookup.refresh(self.one()["id"])
        self.lib.clear_cache()  # the picture is fetched again, and so is only that series
        self.assertEqual(self.lib.lookup.due(), [self.one()["id"]])

    def test_a_picture_that_fails_is_tried_tomorrow(self):
        self.web.tv = [tv(7, "Show", 2015)]
        self.add("Show/S01E01.mkv")
        read = Services._read

        def broken(self, provider, req, limit, picture=False):
            if picture:
                raise LookupFailed("no")
            return read(self, provider, req, limit)

        with mock.patch.object(Services, "_read", broken):
            self.lib.lookup.run()
        self.assertEqual((self.one()["plot"], self.lib.lookup.due()), ("All about Show.", []))
        with mock.patch.object(lookup.time, "time", return_value=time.time() + lookup.DAY + 60):
            self.assertEqual(self.lib.lookup.due(), [self.one()["id"]])


class ServiceTests(Base):
    MODE = "tmdb"

    def ask(self):
        return self.lib.lookup.services.search("tmdb", "x")

    def test_own_hosts_only(self):
        with mock.patch.object(lookup, "own_picture", self.web.patches[3].temp_original):
            for good in ("https://image.tmdb.org/t/p/w500/a.jpg", "https://s4.anilist.co/file/a.png"):
                self.assertTrue(lookup.own_picture(good), good)
            for bad in (
                "http://image.tmdb.org/a.jpg",
                "https://image.tmdb.org.evil.invalid/a.jpg",
                "https://evilanilist.co/a.jpg",
                "https://image.tmdb.org:8443/a.jpg",
                "https://image.tmdb.org:x/a.jpg",
                "https://u@image.tmdb.org/a.jpg",
                "https://127.0.0.1/a.jpg",
                "file:///etc/passwd",
            ):
                self.assertFalse(lookup.own_picture(bad), bad)

    def test_told_to_wait(self):
        self.web.answers = [(429, {"Retry-After": "30"}, b"{}")]
        with self.assertRaises(Paused) as e:
            self.ask()
        self.assertEqual(e.exception.seconds, 30)
        with self.assertRaisesRegex(Paused, "asked us to wait"):
            self.ask()  # not even sent
        self.assertEqual(len(self.web.requests), 1)
        self.assertEqual(self.lib.lookup.state()["problems"], ["TMDB asked us to wait"])

    def test_refusals_pause_and_never_name_the_key(self):
        for status, seconds in ((401, lookup.DAY), (403, 3600), (503, 900)):
            self.lib.lookup.services._paused.clear()
            self.web.answers = [(status, {}, b"{}")]
            with self.assertRaises(Paused) as e:
                self.ask()
            self.assertEqual(e.exception.seconds, seconds)
            self.assertNotIn(TOKEN, str(e.exception))

    def test_no_redirect_is_followed(self):
        self.web.answers = [(302, {"Location": self.web.base + "/3/elsewhere"}, b"")]
        with self.assertRaisesRegex(LookupFailed, "302"):
            self.ask()
        self.assertEqual(len(self.web.requests), 1)

    def test_nonsense_answers(self):
        for body in (
            b"not json",
            b"[]",
            b'{"results": 5}',
            b'{"results": [null, 3, {"id": "x"}]}',
            b"[" * 100000,
        ):
            self.web.answers = [(200, {}, body)]
            try:
                self.assertEqual(self.ask(), [])
            except LookupFailed as e:
                self.assertNotIn("not json", str(e))
        with mock.patch.object(lookup, "JSON_MAX", 10):
            self.web.answers = [(200, {}, b"x" * 11)]
            with self.assertRaisesRegex(LookupFailed, "too much"):
                self.ask()

    def test_a_failed_series_keeps_its_details(self):
        self.web.tv = [tv(7, "Show", 2015)]
        self.add("Show/S01E01.mkv")
        self.lib.lookup.run()
        self.web.answers = [(500, {}, b"")]
        self.lib.lookup.refresh(self.one()["id"])
        s = self.one()
        self.assertEqual((s["lookup"]["status"], s["lookup"]["note"]), ("error", "TMDB answered 500"))
        self.assertEqual(s["plot"], "All about Show.")
        self.assertEqual(self.lib.lookup.due(), [])

    def test_the_wrong_kind_of_key(self):
        with self.assertRaisesRegex(ValueError, "Read Access Token") as e:
            Services("0123456789abcdef" * 2)
        self.assertNotIn("0123456789abcdef", str(e.exception))
        with self.assertRaises(ValueError):
            Services("two\nlines")

    def test_requests_are_spaced_and_closing_ends_the_wait(self):
        s = self.lib.lookup.services
        with mock.patch.object(lookup, "GAP", {"tmdb": 0.15}):
            t = time.monotonic()
            for _ in range(3):
                s._turn("tmdb")
            self.assertGreaterEqual(time.monotonic() - t, 0.29)
        with mock.patch.object(lookup, "GAP", {"tmdb": 60}):
            s._turn("tmdb")
            out = []

            def wait():
                try:
                    s._turn("tmdb")
                except Closed:
                    out.append("closed")

            th = threading.Thread(target=wait)
            th.start()
            time.sleep(0.05)
            self.lib.lookup.close()
            th.join(2)
            self.assertEqual(out, ["closed"])

    def test_the_worker_runs_after_a_scan_and_stops(self):
        del self.lib.lookup.kick
        self.web.tv = [tv(7, "Show", 2015)]
        self.add("Show/S01E01.mkv")
        end = time.monotonic() + 5
        while not self.one()["plot"] and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(self.one()["plot"], "All about Show.")
        th = self.lib.lookup._thread
        self.lib.close()
        th.join(2)
        self.assertFalse(th.is_alive())
        self.lib = self.open()


class ApiTests(Base):
    def setUp(self):
        super().setUp()
        self.web.tv = [tv(7, "Show", 2015), tv(8, "Show", 2020)]
        self.add("Show/S01E01.mkv")
        self.lib.lookup.run()
        self.sid = self.one()["id"]
        self.user, self.perms, self.vis = 0, {"video.watch", "video.manage"}, None
        self.api = VideoAPI(
            self.lib, user_of=lambda: self.user, can=lambda p: p in self.perms, visible=lambda: self.vis
        )

    def show(self):
        return json.loads(self.api.get("show", {"id": str(self.sid)})[2])

    def test_only_managers(self):
        self.assertEqual(self.show()["lookup"]["status"], "unsure")
        self.assertEqual(self.api.state()["video_lookup"]["on"], ["anilist", "tmdb"])
        self.perms = {"video.watch"}
        n = len(self.web.requests)
        for action in ("search", "set", "clear", "refresh"):
            body = {"id": self.sid, "provider": "tmdb", "ref": "7"}
            self.assertEqual(self.api.post(f"lookup-{action}", body)[0], 403)
        self.assertNotIn("lookup", self.show())
        self.assertNotIn("lookup", json.loads(self.api.get("series", {})[2])["series"][0])
        self.assertIsNone(self.api.state()["video_lookup"])
        self.assertEqual(len(self.web.requests), n)

    def test_actions(self):
        status, d = self.api.post("lookup-search", {"id": self.sid, "q": "show", "provider": "tmdb"})
        self.assertEqual((status, {r["ref"] for r in d["results"]}), (200, {"7", "8"}))
        self.assertEqual(
            self.api.post("lookup-set", {"id": self.sid, "provider": "tmdb", "ref": 8}),
            (200, {"ok": True, "title": "Show"}),
        )
        self.assertEqual((self.show()["year"], self.show()["credit"]["provider"]), (2020, "tmdb"))
        self.assertEqual(self.api.post("lookup-clear", {"id": self.sid})[0], 200)
        self.assertIsNone(self.show()["credit"])
        self.assertEqual(self.api.post("lookup-refresh", {"id": self.sid})[0], 200)
        for bad in ({"provider": "tmdb", "ref": "../7"}, {"provider": "x", "ref": "7"}, {}):
            self.assertIn(self.api.post("lookup-set", {"id": self.sid, **bad})[0], (400, 404), bad)
        self.vis = set()
        self.assertEqual(self.api.post("lookup-refresh", {"id": self.sid})[0], 404)

    def test_busy_is_said_in_words(self):
        self.web.answers = [(429, {"Retry-After": "120"}, b"")]
        status, d = self.api.post("lookup-search", {"id": self.sid, "provider": "tmdb"})
        self.assertEqual((status, d["error"]), (503, "TMDB asked us to wait: try again in about 2 minutes"))

    def test_the_key_is_nowhere(self):
        everything = json.dumps(self.api.state()) + json.dumps(self.show()) + repr(vars(self.lib.lookup))
        db = (Path(self.tmp.name) / "video.db").read_bytes()
        self.assertNotIn(TOKEN, everything)
        self.assertNotIn(TOKEN.encode(), db)

    def test_the_page_has_the_logo(self):
        from videoshelf.web import page

        html = page().decode()
        self.assertRegex(html, re.compile(r'<template id="tmdb"><svg .*</svg></template>', re.S))


if __name__ == "__main__":
    unittest.main()
