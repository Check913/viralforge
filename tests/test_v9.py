# -*- coding: utf-8 -*-
"""v9 unit tests (stdlib unittest, ZERO reseau) : cle de recherche des films.

Ce que ces tests verrouillent - nes du run tg-generate 48439909946, premiere
video envoyee sur Telegram, mais dont TOUTE la couche de recherche a renvoye
zero :

    [buzz] deep 'Falcon Rising (2014) Michael Jai White, ': 0 thread(s)
    [omni] .../falcon_rising_2014_michael_jai_white... KO (HTTP 404)
    [omni] dossier '...| Full Movie': phrases=0 contra=0.00 zones=none

Cause : le titre brut de l'upload YouTube (acteurs + "| Full Movie") etait
envoye tel quel a Wikidata / Wikipedia / Wikiquote / RT / Metacritic /
JustWatch / archive.org. Aucun de ces sites ne connait ce titre -> 404
partout, dossier vide, et la video finale n'a aucune replique ni polémique.

Run:  python -m unittest tests.test_v9 -v
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bot                      # noqa: E402
import vf_omni                  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

# Le titre exact qui a produit la video du run 48439909946.
PROD_TITLE = ("Falcon Rising (2014) Michael Jai White, "
              "Neal McDonough | Full Movie")


class TestSplitMovieTitle(unittest.TestCase):
    """Un titre d'upload doit devenir (titre du film, annee)."""

    def test_production_failure_case(self):
        self.assertEqual(vf_omni.split_movie_title(PROD_TITLE),
                         ("Falcon Rising", 2014))

    def test_pipe_and_official_noise(self):
        self.assertEqual(
            vf_omni.split_movie_title("Dune: Part Two | Official Trailer",
                                      2024),
            ("Dune: Part Two", 2024))

    def test_year_in_title_is_not_eaten(self):
        # "2049" est le titre, pas une annee d'upload.
        self.assertEqual(vf_omni.split_movie_title("Blade Runner 2049"),
                         ("Blade Runner 2049", None))

    def test_film_whose_title_is_a_year(self):
        self.assertEqual(vf_omni.split_movie_title("1917 (2019)"),
                         ("1917", 2019))

    def test_explicit_year_wins(self):
        self.assertEqual(vf_omni.split_movie_title("Pulp Fiction", 1994),
                         ("Pulp Fiction", 1994))

    def test_dash_suffix_noise(self):
        self.assertEqual(
            vf_omni.split_movie_title("Heat - Full Movie HD"),
            ("Heat", None))

    def test_clean_title_untouched(self):
        for name in ("Heat", "Dune: Part Two", "The Lego Movie",
                     "Spider-Man: No Way Home"):
            self.assertEqual(vf_omni.split_movie_title(name), (name, None),
                             name)

    def test_idempotent(self):
        once = vf_omni.split_movie_title(PROD_TITLE)
        self.assertEqual(vf_omni.split_movie_title(*once), once)

    def test_garbage_input(self):
        self.assertEqual(vf_omni.split_movie_title(None), ("", None))
        self.assertEqual(vf_omni.split_movie_title(""), ("", None))


class TestDossierUsesCleanKey(unittest.TestCase):
    """dossier() doit interroger les fournisseurs avec le titre PROPRE."""

    def test_providers_receive_clean_title(self):
        seen = {}

        def recorder(name, ret=None):
            def fn(title, *a, **kw):
                seen[name] = title
                return ret
            return fn

        patches = {
            "wikidata_movie": recorder("wikidata", None),
            "wikipedia_film": recorder("wikipedia", {}),
            "rt_scores": recorder("rt", None),
            "mc_scores": recorder("mc", None),
            "jw_offers": recorder("jw", None),
            "archive_feature": recorder("ia", None),
            "wikiquote_lines": recorder("wikiquote", []),
        }
        def fake_buzz(title, year=None, **kw):
            seen["buzz"] = title
            return {}

        with mock.patch.multiple(vf_omni, **patches), \
                mock.patch("vf_buzz.movie_deep_buzz", side_effect=fake_buzz), \
                mock.patch("vf_buzz.controversy_score", return_value=0.0), \
                mock.patch("vf_buzz.moment_hints", return_value={}):
            out = vf_omni.dossier(PROD_TITLE)

        self.assertEqual(out["title"], "Falcon Rising")
        self.assertEqual(out["year"], 2014)
        self.assertEqual(out["raw_title"], PROD_TITLE)
        for name in ("wikidata", "wikipedia", "rt", "mc", "jw", "ia",
                     "wikiquote", "buzz"):
            self.assertEqual(seen.get(name), "Falcon Rising", name)

    def test_dossier_without_year_still_clean(self):
        with mock.patch.multiple(
                vf_omni,
                wikidata_movie=lambda *a, **k: None,
                wikipedia_film=lambda *a, **k: {},
                rt_scores=lambda *a, **k: None,
                mc_scores=lambda *a, **k: None,
                jw_offers=lambda *a, **k: None,
                archive_feature=lambda *a, **k: None,
                wikiquote_lines=lambda *a, **k: []), \
                mock.patch("vf_buzz.movie_deep_buzz", return_value={}), \
                mock.patch("vf_buzz.controversy_score", return_value=0.0), \
                mock.patch("vf_buzz.moment_hints", return_value={}):
            out = vf_omni.dossier("Falcon Rising | Full Movie")
        self.assertEqual(out["title"], "Falcon Rising")
        self.assertIsNone(out["year"])


class TestWikiquotePageGuard(unittest.TestCase):
    """Wikiquote n'a pas de page pour la plupart des films : la recherche
    renvoie alors "Science fiction" ou "Dexter's Laboratory" et le parseur
    en tirait 80 fausses repliques (run 48439909946)."""

    def test_exact_page_accepted(self):
        self.assertTrue(vf_omni.page_matches("Falcon Rising", "Falcon Rising"))
        self.assertTrue(vf_omni.page_matches("Pulp Fiction", "Pulp Fiction"))

    def test_disambiguated_page_accepted(self):
        self.assertTrue(vf_omni.page_matches("Heat (1995 film)", "Heat"))
        self.assertTrue(vf_omni.page_matches("The Room (2003 film)",
                                             "The Room"))

    def test_unrelated_page_rejected(self):
        for page in ("Science fiction", "Dexter's Laboratory",
                     "The Incredible Hulk (film)", "Green Room (film)"):
            self.assertFalse(vf_omni.page_matches(page, "Falcon Rising"), page)
            self.assertFalse(vf_omni.page_matches(page, "The Room"), page)

    def test_bracket_residue_rejected(self):
        wt = ("== Quotes ==\n"
              "* \"Keep your friends close and your enemies closer.\"\n"
              "* \"a cerebral ] ] of ] and puncturing the limits of our ].\"\n")
        lines = vf_omni._parse_wikiquote(wt)
        self.assertEqual(len(lines), 1)
        self.assertIn("Keep your friends close", lines[0])

    def test_missing_page_yields_nothing(self):
        with mock.patch.object(vf_omni, "_wiki_page_titles",
                               return_value=["Falcon Rising",
                                             "Science fiction"]), \
                mock.patch.object(vf_omni, "_cached",
                                  side_effect=lambda k, t, f, guard=None: f()), \
                mock.patch.object(vf_omni, "_wiki_api",
                                  return_value={"parse": {"wikitext": ""}}):
            self.assertEqual(vf_omni.wikiquote_lines("Falcon Rising", 2014), [])


class TestAudienceBuzzUsesCleanKey(unittest.TestCase):
    """_audience_buzz (bot.py) doit nettoyer AVANT buzz et OMNI."""

    def test_buzz_and_omni_get_clean_title(self):
        calls = []

        def fake_buzz(title, year=None, **kw):
            calls.append(("buzz", title, year))
            return {"matches": 1, "controversy": 0.1, "quotes": [],
                    "moments": {}, "source": "test"}

        def fake_dossier(title, year=None, **kw):
            calls.append(("omni", title, year))
            return {"phrases": [], "controversy": 0.0, "moments": {}}

        with mock.patch("vf_buzz.movie_deep_buzz", side_effect=fake_buzz), \
                mock.patch("vf_omni.dossier", side_effect=fake_dossier):
            buzz = bot._audience_buzz({"title": PROD_TITLE, "year": None},
                                      {"reddit_buzz": True, "omni_enrich": True})

        self.assertIsInstance(buzz, dict)
        self.assertEqual([c[1] for c in calls], ["Falcon Rising", "Falcon Rising"])
        self.assertEqual([c[2] for c in calls], [2014, 2014])

    def test_never_raises_when_normaliser_breaks(self):
        with mock.patch("vf_omni.split_movie_title",
                        side_effect=RuntimeError("boom")), \
                mock.patch("vf_buzz.movie_deep_buzz", return_value=None):
            buzz = bot._audience_buzz({"title": PROD_TITLE},
                                      {"reddit_buzz": True,
                                       "omni_enrich": False})
        self.assertIsNone(buzz)


if __name__ == "__main__":
    unittest.main(verbosity=2)
