# -*- coding: utf-8 -*-
"""v5 unit tests (stdlib unittest, no network): release gate, same-movie
collapse, per-movie cooldown, AI-slop title filters, v5 packaging contract.

Run:  python -m unittest tests.test_v5 -v
"""
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import vf_movies as MOV            # noqa: E402
import vf_meta as M                # noqa: E402
import vf_scrape as SC             # noqa: E402
import vf_scenes as SCN            # noqa: E402


class ReleaseGate(unittest.TestCase):
    def test_unreleased_future_year_dropped(self):
        m = {"title": "Toy Story 5", "year": "2030", "sources": ["bom", "news"]}
        self.assertFalse(MOV._is_released(m))

    def test_past_year_kept(self):
        m = {"title": "Dune", "year": "2024", "sources": ["bom"]}
        self.assertTrue(MOV._is_released(m))

    def test_current_year_without_corroboration_dropped(self):
        m = {"title": "Current Film", "year": "2026", "sources": ["tmdb"]}
        self.assertFalse(MOV._is_released(m))

    def test_current_year_with_bom_kept(self):
        m = {"title": "Current Film", "year": "2026", "sources": ["bom"],
             "bom_rank": 2}
        self.assertTrue(MOV._is_released(m))

    def test_future_explicit_release_date_dropped(self):
        m = {"title": "Coming Film", "release_date": "2027-06-18",
             "sources": ["tmdb"]}
        self.assertFalse(MOV._is_released(m))

    def test_no_year_without_bom_dropped(self):
        m = {"title": "Some Film", "sources": ["trends"]}
        self.assertFalse(MOV._is_released(m))


class SameMovieCollapse(unittest.TestCase):
    def test_moonwalker_variants_collapse(self):
        # production bug: 5 'Moonwalker' videos in ~34 h
        self.assertTrue(MOV._same_movie("Moonwalker",
                                        "Michael Jackson - Moonwalker"))

    def test_substring_franchise_collapse(self):
        self.assertTrue(MOV._same_movie("Spider-Man",
                                        "Spider-Man: Brand New Day"))

    def test_different_movies_kept_apart(self):
        self.assertFalse(MOV._same_movie("Dune", "The Shawshank Redemption"))


class Cooldown(unittest.TestCase):
    def test_recorded_movie_skipped_from_batch(self):
        import tempfile as tf
        tmp = Path(tf.mkdtemp())
        (tmp / "data").mkdir()
        (tmp / "data" / "movie_cursor.json").write_text(
            json.dumps({"cursor": 0}), encoding="utf-8")
        # BOTH persistent paths are injected: next_batch must never touch the
        # repo's data/ (the rotation cursor there is production state)
        orig_runs, orig_cursor = MOV._runs_path, MOV._cursor_path
        MOV._runs_path = lambda root=None: tmp / "data" / "movie_runs.json"
        MOV._cursor_path = lambda root=None: tmp / "data" / "movie_cursor.json"
        try:
            MOV.record_movie_run("Film A", root=tmp)
            ms = [{"title": "Film A"}, {"title": "Film B"}, {"title": "Film C"}]
            batch = [m["title"] for m in
                     MOV.next_batch(ms, n=2, cooldown_hours=20.0)]
            # cursor pinned at 0 -> deterministic rotation order
            self.assertEqual(batch, ["Film B", "Film C"])
            # same-movie variants cannot dodge the cooldown either
            self.assertFalse(any(MOV._same_movie(t, "Film A") for t in batch))
            # no repo-state side effect: the cursor advanced ONLY in tmp
            self.assertEqual(
                json.loads((tmp / "data" / "movie_cursor.json")
                           .read_text(encoding="utf-8"))["cursor"], 2)
        finally:
            MOV._runs_path, MOV._cursor_path = orig_runs, orig_cursor


class AiSlopFilters(unittest.TestCase):
    def test_narrative_motion_studio_full_rejected(self):
        # the exact production fake: 'Resident Evil (2026)... | Narrative
        # Motion Studio' passed the old filters and got published
        t = "Resident Evil (2026) Exclusive Full Movie | Narrative Motion Studio"
        self.assertIsNotNone(SC._FULL_REJECT_TITLE.search(t))

    def test_common_ai_slop_titles_rejected(self):
        for t in ("A.I. Generated Full Movie 2026",
                  "Inception - AI Film (Concept Trailer)",
                  "Avengers Doomsday Full Movie Made By Sora",
                  "The Matrix Fan Film 4K"):
            self.assertIsNotNone(SC._FULL_REJECT_TITLE.search(t), t)
            self.assertIsNotNone(SC.MOVIE_REJECT_TITLE.search(t), t)

    def test_real_titles_not_rejected(self):
        # 'A.I. Rising' (real film): the dotted 'a.i.' is NOT followed by a
        # generation keyword -> survives. Tier-accurate assertions: 'Full
        # Movie' titles are judged by the FULL tier, clip titles by the CLIP
        # tier (a 'full movie' title is CORRECTLY rejected as a clip).
        for t in ("A.I. Rising (2018) Full Movie",
                  "Dune Part Two 2024 Full Movie - Paul Atreides"):
            self.assertIsNone(SC._FULL_REJECT_TITLE.search(t), t)
        for t in ("A.I. Rising Official Clip (2018)",
                  "Dune Part Two Official Clip - Paul Atreides"):
            self.assertIsNone(SC.MOVIE_REJECT_TITLE.search(t), t)


class PackagingV5(unittest.TestCase):
    def _validated(self, pack):
        return M.validate_package(pack["title"], pack["description"],
                                  pack["tags"], pack["comment"], pack["hook"])

    def test_heuristic_package_passes_quality_gate(self):
        # bot.py appends 'Source video:' before validating -> mirror that
        pack = M._movie_packaging_heuristic("Dune", "the sandworm attack", 45.0)
        desc = pack["description"] + "\n\nSource video: \"Dune 4K\" (Studio)"
        self.assertEqual(self._validated(dict(pack, description=desc)), [])

    def test_title_rotation_varies(self):
        titles = {M._movie_packaging_heuristic(t, "", 45.0)["title"]
                  for t in ("Dune", "Moonwalker", "Sinners", "F1",
                            "Weapons", "Superman")}
        self.assertGreater(len(titles), 1, "6 movies must not share one shape")

    def test_polarized_comment_pool(self):
        pack = M._movie_packaging_heuristic("Moonwalker", "", 45.0)
        # mirror the quality-gate normalization: strip trailing emojis/space,
        # THEN the comment must end cleanly on ?/! (bot.py passes the raw one)
        c = re.sub(r"[\U0001F000-\U0001FAFF\u2190-\u21FF\u2600-\u27BF\uFE0F\u200D\s!]+$",
                   "", pack["comment"].strip())
        self.assertTrue(c.endswith(("?", "!")), pack["comment"])
        self.assertLessEqual(len(pack["comment"]), 160)

    def test_movie_pack_subscribe_and_franchise_hashtag(self):
        # v5.1-viralite: the SUBSCRIBE ask lives in the description (it costs
        # no on-video retention) + a SPECIFIC franchise hashtag beats generic
        # ones (2026 research; #TheHoliday-style, <=5 hashtags total).
        pack = M._movie_packaging_heuristic("The Holiday", "the ending", 26.0)
        self.assertIn("#theholiday", pack["description"])
        self.assertIn("Subscribe", pack["description"])
        self.assertLessEqual(len(re.findall(r"#\w+", pack["description"])), 5)

    def test_single_word_franchise_tag_included(self):
        # 'Dune' (4 chars, single word) used to be dropped from the tag list
        # (old rule: >=6 chars AND multi-word) - it is a major search keyword.
        pack = M._movie_packaging_heuristic("Dune", "sandworm attack", 26.0)
        self.assertIn("dune", [t.strip() for t in pack["tags"].split(",")])
        self.assertIn("#dune", pack["description"])

    def test_outro_card_renders_with_cta_param(self):
        # the end card accepts an optional CTA override and renders fine
        import vf_edit as ED
        import tempfile as tf
        out = Path(tf.mkdtemp()) / "card.png"
        ED.render_outro_card("THE HOLIDAY", out, "fonts")
        self.assertTrue(out.exists() and out.stat().st_size > 10000)


class ReplayCurve(unittest.TestCase):
    """v5.1: _replay_curve maps yt-dlp Most-Replayed points per second."""

    def test_empty_and_none_return_none(self):
        self.assertIsNone(SCN._replay_curve(100.0, []))
        self.assertIsNone(SCN._replay_curve(100.0, None))

    def test_point_maps_inside_interval_only(self):
        rc = SCN._replay_curve(100.0, [{"start_time": 10.0, "end_time": 12.0,
                                        "value": 0.8}])
        self.assertEqual(rc[11], 0.8)      # inside [10, 12]
        self.assertEqual(rc[9], 0.0)       # before
        self.assertEqual(rc[13], 0.0)      # after (end exclusive)

    def test_malformed_entries_skipped(self):
        rc = SCN._replay_curve(60.0, [
            {"x": 1},
            {"start_time": 5, "end_time": 1, "value": 0.9},   # b <= a
            {"start_time": 20, "end_time": 22, "value": "bad"}])
        self.assertIsNone(rc)

    def test_highest_value_wins_on_overlap(self):
        rc = SCN._replay_curve(60.0, [
            {"start_time": 0, "end_time": 30, "value": 0.2},
            {"start_time": 10, "end_time": 20, "value": 0.9}])
        self.assertEqual(rc[15], 0.9)
        self.assertEqual(rc[5], 0.2)


class YearPolicy(unittest.TestCase):
    """v5.1: old movies dropped, fresh hits boosted (the 'toujours de vieux
    films' complaint)."""

    def test_old_dropped_recent_boosted(self):
        this = MOV.time.gmtime().tm_year
        ranked = [
            {"title": "Ancient", "year": str(this - 20), "score": 50.0},
            {"title": "Hot", "year": str(this), "score": 50.0},
            {"title": "Recent", "year": str(this - 3), "score": 50.0},
            {"title": "Unknown", "score": 50.0},
        ]
        kept, dropped = MOV._apply_year_policy(ranked, 2015)
        self.assertEqual(dropped, ["Ancient"])
        by = {e["title"]: e for e in kept}
        self.assertEqual(by["Hot"]["recency"], "hot")
        self.assertEqual(by["Hot"]["score"], 68.0)
        self.assertEqual(by["Recent"]["recency"], "recent")
        self.assertEqual(by["Recent"]["score"], 60.0)
        self.assertNotIn("recency", by["Unknown"])

    def test_zero_floor_keeps_everything(self):
        kept, dropped = MOV._apply_year_policy(
            [{"title": "X", "year": "1994"}], 0)
        self.assertEqual(dropped, [])
        self.assertEqual(len(kept), 1)

    def test_drop_only_mode_no_double_boost(self):
        # cache path: a v5.1 cache was already boosted at discovery -
        # boost=False must ONLY drop old entries, never boost again.
        this = MOV.time.gmtime().tm_year
        kept, dropped = MOV._apply_year_policy(
            [{"title": "Old", "year": "2006", "score": 10.0},
             {"title": "Fresh", "year": str(this), "score": 50.0}],
            2015, boost=False)
        self.assertEqual(dropped, ["Old"])
        self.assertEqual(kept[0]["score"], 50.0)      # unchanged
        self.assertNotIn("recency", kept[0])          # no boost applied


class CacheYearPolicy(unittest.TestCase):
    """v5.1: discover_cached must apply the year policy too - a pre-v5.1
    cache re-served 'The Holiday' (2006) at 16:06 after the fix landed."""

    def test_cache_drops_old_films(self):
        import tempfile as tf
        import time as _t
        tmp = Path(tf.mkdtemp())
        this = _t.gmtime().tm_year
        cache = {"ts": _t.time(), "region": "US", "generated_at": "now",
                 "movies": [
                     {"title": "The Holiday", "year": "2006",
                      "score": 10.0, "sources": ["tmdb"]},
                     # past year -> the RELEASE gate keeps it (tmdb-only is
                     # only rejected for the CURRENT year); the drop must
                     # come from the YEAR policy alone.
                     {"title": "Recent Hit", "year": str(this - 3),
                      "score": 20.0, "sources": ["tmdb"]}]}
        d = tmp / "data"
        d.mkdir()
        (d / "trending_movies.json").write_text(
            json.dumps(cache), encoding="utf-8")
        kept = MOV.discover_cached(root=tmp)
        titles = [m["title"] for m in kept]
        self.assertNotIn("The Holiday", titles)
        self.assertIn("Recent Hit", titles)


class PlaylistAutoCreate(unittest.TestCase):
    """v5.1-viralite: the playlist is CREATED when missing (CI never creates
    it in Studio -> with an empty config the playlist lever was silently
    dead: 'playlist not found - create it in Studio')."""

    class _Req:
        def __init__(self, data): self._d = data
        def execute(self): return self._d

    def _fake_yt(self, state):
        this = self
        class PL:
            def list(self, **kw):
                return this._Req({"items": list(state["existing"])})
            def insert(self, part=None, body=None):
                state["created"] += 1
                state["title"] = body["snippet"]["title"]
                return this._Req({"id": "PL_NEW"})
        class IT:
            def insert(self, part=None, body=None):
                state["added"] += 1
                state["plid"] = body["snippet"]["playlistId"]
                return this._Req({"id": "ITEM"})
        class YT:
            def playlists(self): return PL()
            def playlistItems(self): return IT()
        return YT()

    def test_missing_playlist_is_created_then_used(self):
        import vf_upload as U
        state = {"existing": [], "created": 0, "added": 0,
                 "title": None, "plid": None}
        plid = U.add_to_playlist(self._fake_yt(state), "vid123",
                                 "Iconic Movie Scenes")
        self.assertEqual(plid, "PL_NEW")
        self.assertEqual(state["created"], 1)
        self.assertEqual(state["title"], "Iconic Movie Scenes")
        self.assertEqual(state["added"], 1)
        self.assertEqual(state["plid"], "PL_NEW")

    def test_existing_playlist_not_recreated(self):
        import vf_upload as U
        state = {"existing": [{"id": "PL_OLD",
                               "snippet": {"title": "Iconic Movie Scenes"}}],
                 "created": 0, "added": 0, "title": None, "plid": None}
        plid = U.add_to_playlist(self._fake_yt(state), "vid456",
                                 "Iconic Movie Scenes")
        self.assertEqual(plid, "PL_OLD")
        self.assertEqual(state["created"], 0)
        self.assertEqual(state["added"], 1)


class FullQueriesYear(unittest.TestCase):
    """v5.1: the discovery year pins the actual film in full-movie queries."""

    def test_year_pinned_queries(self):
        qs = MOV.full_movie_queries("Dune", "2024")
        self.assertEqual(qs[0], "Dune 2024 full movie")
        self.assertIn("Dune 2024 full movie english", qs)
        self.assertIn("Dune full movie", qs)

    def test_no_year_unchanged(self):
        self.assertEqual(
            MOV.full_movie_queries("Dune", None),
            ["Dune full movie english", "Dune full movie",
             "Dune free full movie"])


if __name__ == "__main__":
    unittest.main()
