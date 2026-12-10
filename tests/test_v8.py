# -*- coding: utf-8 -*-
"""v8 unit tests (stdlib unittest, ZERO reseau) : verrou anti-NameError.

Ce que ces tests verrouillent - tous nes du run tg-generate 48432828739 qui a
brule 33 min de CI pour finir sur `NameError: name 'buzz' is not defined` :

  - le depot entier passe vf_lint (aucun nom lu qui n'existe nulle part) :
    c'est la classe de bug exacte qui a tue le run, invisible autrement car
    le chemin fautif exige un film, un transcript et un montage ;
  - run_pipeline_movie calcule `buzz` AVANT de le passer a vf_scenes ;
  - run_pipeline (mode education) n'utilise plus de variables du mode film
    (`movie`, `mv` du dossier film) et initialise explicitement les deux noms
    de montage qu'il lisait jusqu'ici sans les lier ;
  - _audience_buzz est totalement fail-open (Reddit/OMNI morts -> None) et
    fusionne bien le dossier OMNI quand il repond.

Run:  python -m unittest tests.test_v8 -v
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bot                      # noqa: E402
import vf_lint                  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class TestNoUndefinedNames(unittest.TestCase):
    """vf_lint : le controle qui aurait attrape le NameError en 12 secondes."""

    def test_repo_has_no_undefined_name(self):
        files = [ROOT / "bot.py"] + sorted(ROOT.glob("vf_*.py"))
        self.assertGreater(len(files), 10)
        problems = []
        for path in files:
            for line, func, name in vf_lint.audit(path):
                problems.append("%s:%d [%s] %s" % (path.name, line, func, name))
        self.assertEqual(problems, [],
                         "noms indefinis (NameError garanti a l'execution) : "
                         + "; ".join(problems))

    def test_detector_catches_the_real_bug(self):
        """Auto-test : sans la correction, `buzz` serait signale."""
        src = (
            "def other():\n"
            "    buzz = None\n"
            "    return buzz\n"
            "\n"
            "def movie_pipeline():\n"
            "    return buzz\n"
        )
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.py"
            path.write_text(src, encoding="utf-8")
            found = [(fn, name) for _, fn, name in vf_lint.audit(path)]
        self.assertIn(("movie_pipeline", "buzz"), found)


class TestPipelinesDefineBuzz(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = (ROOT / "bot.py").read_text(encoding="utf-8")

    def _slice(self, start, end):
        a = self.src.index(start)
        b = self.src.index(end, a)
        return self.src[a:b]

    def test_movie_pipeline_computes_buzz_before_use(self):
        body = self._slice("def run_pipeline_movie(", "def auto_mode_movies(")
        self.assertIn("buzz = _audience_buzz(", body)
        self.assertLess(body.index("buzz = _audience_buzz("), body.index("buzz=buzz"),
                        "buzz doit etre calcule avant le plan de montage")

    def test_education_pipeline_has_no_movie_only_names(self):
        body = self._slice("def run_pipeline(", "def run_pipeline_movie(")
        self.assertIn("buzz = None", body)
        # les deux noms de montage sont LUS plus bas : ils doivent etre lies
        self.assertIn("montage_shots, montage_cap_words = [], []", body)
        # plus aucune reference au dossier film (movie/mv) dans l'education :
        for usage in ("movie.get(", "_audience_buzz(movie"):
            self.assertNotIn(usage, body)


class TestAudienceBuzz(unittest.TestCase):
    def test_fail_open_when_every_provider_dies(self):
        with mock.patch("vf_buzz.movie_deep_buzz", side_effect=RuntimeError("403")), \
                mock.patch("vf_omni.dossier", side_effect=RuntimeError("429")):
            self.assertIsNone(bot._audience_buzz({"title": "X", "year": 2024}, {}))

    def test_buzz_alone_is_returned_untouched(self):
        fake = {"matches": 3, "controversy": 0.4, "quotes": ["a"],
                "moments": {"ending": 1}}
        with mock.patch("vf_buzz.movie_deep_buzz", return_value=fake), \
                mock.patch("vf_omni.dossier", return_value=None):
            out = bot._audience_buzz({"title": "X", "year": 2024}, {})
        self.assertEqual(out, fake)

    def test_omni_is_merged_into_buzz(self):
        merged = {"quotes": ["q"], "controversy": 0.9, "moments": ["ending"],
                  "omni": {"offers": ["Plex (sub)"]}}
        with mock.patch("vf_buzz.movie_deep_buzz", return_value=None), \
                mock.patch("vf_omni.dossier", return_value={"wikiquote": {}}), \
                mock.patch("vf_omni.merge_buzz", return_value=merged) as mb:
            out = bot._audience_buzz({"title": "X", "year": 2024}, {})
        mb.assert_called_once()
        self.assertEqual(out, merged)

    def test_omni_merge_failure_keeps_reddit_buzz(self):
        fake = {"matches": 2, "controversy": 0.1, "quotes": [], "moments": {}}
        with mock.patch("vf_buzz.movie_deep_buzz", return_value=fake), \
                mock.patch("vf_omni.dossier", return_value={"wikipedia": {}}), \
                mock.patch("vf_omni.merge_buzz", side_effect=RuntimeError("boom")):
            out = bot._audience_buzz({"title": "X", "year": 2024}, {})
        self.assertEqual(out, fake)

    def test_switches_off_cleanly(self):
        with mock.patch("vf_buzz.movie_deep_buzz") as mdb, \
                mock.patch("vf_omni.dossier") as dos:
            out = bot._audience_buzz({"title": "X"},
                                     {"reddit_buzz": False, "omni_enrich": False})
        mdb.assert_not_called()
        dos.assert_not_called()
        self.assertIsNone(out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
