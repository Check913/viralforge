# -*- coding: utf-8 -*-
"""v6 unit tests (stdlib unittest, no network): buzz/polemique US, ancrage des
repliques dans la scene, echelle de qualite 4K.

Ce que ces tests verrouillent (contrats utilises par la production) :
  - une discussion polemique score plus haut qu'une discussion neutre ;
  - l'extraction de repliques rejette le bruit des commentaires (listes de
    noms de casting, "who's here after...", "subscribe") ;
  - une replique citee sur Reddit devient un timestamp EXACT dans le film ;
  - la fenetre placee sur cette replique l'AMENE (38 % avant, comme les pics
    de Most Replayed) ;
  - un titre de fil s'apparie au film le PLUS LONG (jamais le generique) ;
  - la zone du debat (fin / ouverture / credits) pese dans le score ;
  - l'echelle de formats vise le 4K puis retombe proprement sur 1080p.

Run:  python -m unittest tests.test_v6 -v
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import vf_buzz as B              # noqa: E402
import vf_download as DL        # noqa: E402
import vf_movies as MOV         # noqa: E402
import vf_scenes as SCN         # noqa: E402


def _transcript(text, step=0.5):
    """Transcript Whisper synthetique (mots horodates)."""
    return {"words": [{"start": i * step, "end": i * step + 0.4, "word": w}
                      for i, w in enumerate(text.split())]}


class Controversy(unittest.TestCase):
    def test_backlash_beats_neutral(self):
        hot = B.controversy_score(["massive backlash", "viewers walked out",
                                   "calls for a boycott"])
        cool = B.controversy_score(["great movie", "loved it"])
        self.assertGreater(hot, 0.5)
        self.assertEqual(cool, 0.0)
        self.assertLessEqual(hot, 1.0)

    def test_empty_text_is_zero(self):
        self.assertEqual(B.controversy_score([]), 0.0)
        self.assertEqual(B.controversy_score([""]), 0.0)

    def test_moment_hints_detect_ending(self):
        hints = B.moment_hints(["the ending of this movie is a mess",
                                "the final scene ruined it for me"])
        self.assertEqual(hints.get("ending"), 1.0)
        self.assertNotIn("opening", hints)


class Quotes(unittest.TestCase):
    def test_real_line_kept_cast_list_rejected(self):
        got = B._quotes_from([
            '"I am your father"',
            '"JOSEPH ADAM SCHLATTER"',          # liste de noms de casting
            '"who is here after the trailer"',  # bruit social
        ])
        self.assertIn("I am your father", got)
        self.assertFalse(any("JOSEPH" in q for q in got))
        self.assertFalse(any("trailer" in q.lower() for q in got))

    def test_short_and_url_quotes_rejected(self):
        got = B._quotes_from(['"too short"', '"see https://x.example/a b c d"'])
        self.assertEqual(got, [])


class Anchoring(unittest.TestCase):
    def test_quote_maps_to_exact_timestamp(self):
        tr = _transcript("i am your father and you are my son")
        anchors = B.phrase_anchors(tr, ["you are my son"])
        self.assertEqual(len(anchors), 1)
        # "you" est le 6e mot -> 5 intervalles de 0.5 s
        self.assertAlmostEqual(anchors[0]["start"], 2.5, places=2)
        self.assertEqual(anchors[0]["ratio"], 1.0)

    def test_fuzzy_quote_tolerated_but_garbage_rejected(self):
        tr = _transcript("i am your father and you are my son")
        loose = B.phrase_anchors(tr, ["you are our son"])      # 3/4 = 0.75
        self.assertEqual(len(loose), 1)
        self.assertEqual(B.phrase_anchors(tr, ["totally different words"]), [])

    def test_window_leads_the_moment(self):
        win = B.anchor_windows([{"start": 100.0, "end": 106.0,
                                 "phrase": "x", "ratio": 1.0}], window_len=45.0)
        self.assertAlmostEqual(win[0]["start"], 82.9, places=1)
        self.assertAlmostEqual(win[0]["end"], 127.9, places=1)

    def test_window_clamped_to_runtime(self):
        win = B.anchor_windows([{"start": 290.0, "end": 295.0,
                                 "phrase": "x", "ratio": 1.0}],
                               window_len=45.0, dur=300.0)
        self.assertEqual(win[0]["start"], 255.0)

    def test_empty_transcript_is_safe(self):
        self.assertEqual(B.phrase_anchors({}, ["i am your father"]), [])
        self.assertEqual(B.phrase_anchors(_transcript(""), ["a b c"]), [])


class MovieMatching(unittest.TestCase):
    def test_longest_title_wins(self):
        keys = ["dune", "dune part two", "the batman"]
        self.assertEqual(MOV._match_thread("Dune Part Two ending explained",
                                           keys), "dune part two")
        self.assertEqual(MOV._match_thread("Dune review after rewatch", keys),
                         "dune")
        self.assertEqual(MOV._match_thread("Unrelated box office thread", keys),
                         "")

    def test_short_keys_never_match(self):
        self.assertEqual(MOV._match_thread("Up is a great film", ["up"]), "")


class DiscoveryBuzz(unittest.TestCase):
    """vf_movies.from_reddit est le pont decouverte <- buzz : il doit etre
    fail-open (Reddit injoignable = liste vide, jamais une exception qui tue
    la production) et transparent quand le balayage reussit."""

    def test_fail_open_when_buzz_raises(self):
        with mock.patch.object(B, "from_reddit",
                              side_effect=RuntimeError("403 blocked")):
            self.assertEqual(MOV.from_reddit(), [])

    def test_threads_passed_through(self):
        threads = [{"title": "Dune Part Two backlash", "score": 900,
                    "comments": 400, "sub": "movies",
                    "permalink": "/r/movies/x", "text": "", "created": 0.0,
                    "weight": 3.0}]
        with mock.patch.object(B, "from_reddit", return_value=threads):
            self.assertIs(MOV.from_reddit(), threads)


class SceneBuzzWeights(unittest.TestCase):
    def test_zone_bonus_ending(self):
        self.assertEqual(SCN._zone_bonus(950.0, 1000.0, {"ending": 1.0}),
                         SCN._ZONE_BONUS)
        self.assertEqual(SCN._zone_bonus(100.0, 1000.0, {"ending": 1.0}), 0.0)
        self.assertEqual(SCN._zone_bonus(950.0, 1000.0, {}), 0.0)

    def test_zone_bonus_scales_with_weight(self):
        half = SCN._zone_bonus(950.0, 1000.0, {"ending": 0.5})
        self.assertAlmostEqual(half, SCN._ZONE_BONUS * 0.5, places=3)

    def test_anchor_overlap(self):
        anchors = [{"start": 100.0, "end": 106.0, "phrase": "x", "ratio": 1.0}]
        bonus, phrase, ratio = SCN._anchor_overlap(95.0, 140.0, anchors)
        self.assertEqual(bonus, SCN._ANCHOR_BONUS)
        self.assertEqual(phrase, "x")
        self.assertEqual(ratio, 1.0)
        self.assertEqual(SCN._anchor_overlap(0.0, 40.0, anchors)[0], 0.0)

    def test_buzz_anchors_uses_quotes_only(self):
        tr = _transcript("i am your father and you are my son")
        self.assertEqual(len(SCN.buzz_anchors(tr, {"quotes": ["you are my son"]})), 1)
        self.assertEqual(SCN.buzz_anchors(tr, {}), [])
        self.assertEqual(SCN.buzz_anchors(tr, None), [])


class QualityLadder(unittest.TestCase):
    def test_4k_first_with_size_cap(self):
        fmt = DL._fmt(2160)
        self.assertIn("[height<=2160]", fmt)
        self.assertIn("filesize<7000M", fmt)
        self.assertIn("[height<=1080]", fmt)      # repli present
        self.assertTrue(fmt.startswith("bv*[height<=2160]"))

    def test_1080_cap_has_no_4k(self):
        fmt = DL._fmt(1080)
        self.assertNotIn("2160", fmt)
        self.assertIn("[height<=1080]", fmt)

    def test_low_cap_never_goes_up(self):
        fmt = DL._fmt(480)
        self.assertNotIn("1080", fmt)
        self.assertNotIn("2160", fmt)


class Cache(unittest.TestCase):
    def test_cache_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            B._save_cache({"dune": {"ts": 1.0, "data": {"quotes": []}}}, tmp)
            self.assertIn("dune", B._load_cache(tmp))

    def test_missing_cache_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(B._load_cache(tmp), {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
