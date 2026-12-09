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


if __name__ == "__main__":
    unittest.main()
