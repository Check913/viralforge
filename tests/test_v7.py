# -*- coding: utf-8 -*-
"""v7 unit tests (stdlib unittest, ZERO network): couche OMNI "scrape tout".

Ce que ces tests verrouillent (contrats utilises par la production) :
  - le HTML d'article est nettoye (CSS, [edit], notes) et decoupe en sections
    SANS le titre duplique, Plot entier compris ;
  - le mapping role -> section choisit Plot / Reception / Controversy / Box
    office sur le vrai balisage MediaWiki ;
  - Wikiquote : indications de jeu retirees, lignes de credit et sections
    Taglines/Cast/External links ignorees, repliques dedupliquees et gardees
    ENTIERES (une phrase complete s'ancre, un fragment de 4 mots non) ;
  - merge_buzz : dedup des repliques, SOMME des zones, max de polemique,
    metadonnees omni exposees a vf_scenes ;
  - discovery_titles propage l'annee (le release gate en depend) ;
  - JustWatch : seuls les NOMS de plateformes connus sont retenus et l'URL
    finale (apres redirection -slug-annee) est conservee ;
  - archive.org : formats video tries par hauteur, non-video ignores ;
  - un 429 est attendu puis rejoue (et jamais mis en cache partiel) ;
  - la config livre bien 4K (2160) et les options omni actives.

Run:  python -m unittest tests.test_v7 -v
"""
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import vf_config                 # noqa: E402
import vf_omni as O              # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def _no_cache(key, ttl, producer, guard=None):
    """Court-circuite le cache disque : les tests ne touchent jamais data/."""
    return producer()


class TextCleanup(unittest.TestCase):
    def test_css_edit_and_footnotes_removed(self):
        raw = ('<style>.mw-parser-output{color:red}</style>'
               '<p>Plot<span class="mw-editsection">[ edit ]</span> '
               'Paul rides the worm<sup>[1]</sup>.</p>')
        out = O._text(raw)
        self.assertNotIn("mw-parser-output", out)
        self.assertNotIn("edit", out.lower())
        self.assertNotIn("[", out)
        self.assertEqual(out, "Plot Paul rides the worm.")


class Sections(unittest.TestCase):
    HTML = (
        '<h2 id="Plot">Plot</h2><p>Paul Atreides unites with the Fremen and '
        'seeks revenge against the conspirators who destroyed his family.</p>'
        '<h3 id="Box_office">Box office</h3><p>The film grossed 714 million '
        'dollars worldwide against a 190 million dollar budget.</p>'
        '<h2 id="Reception">Reception</h2>'
        '<h3 id="Critical_response">Critical response</h3>'
        '<p>Critics praised the visuals; some viewers called the ending '
        'divisive and complained about the abrupt cut.</p>'
        '<h2 id="Controversy">Controversy</h2><p>A casting choice sparked a '
        'backlash and a heated debate about the source material.</p>'
    )

    def test_heading_label_not_duplicated(self):
        found = O._split_sections(self.HTML)
        self.assertTrue(found["plot"].startswith("Paul Atreides"))
        self.assertNotIn("Plot Plot", found["plot"])

    def test_h3_sections_are_separate(self):
        found = O._split_sections(self.HTML)
        self.assertIn("box office", found)
        self.assertIn("714 million", found["box office"])

    def test_role_mapping(self):
        with mock.patch.object(O, "_cached", _no_cache), \
                mock.patch.object(O, "_wiki_page_titles",
                                  lambda *a, **k: ["Dune: Part Two"]), \
                mock.patch.object(O, "_wiki_fulltext",
                                  lambda host, page: (self.HTML,
                                                      "Dune: Part Two")):
            film = O.wikipedia_film("Dune: Part Two", 2024)
        self.assertEqual(film["page"], "Dune: Part Two")
        self.assertIn("Fremen", film["plot"])
        self.assertIn("714 million", film["box office"])
        self.assertIn("divisive", film["reception"])   # repli critical response
        self.assertIn("backlash", film["controversy"])
        self.assertEqual(film["sections"]["controversy"], "controversy")


class Wikiquote(unittest.TestCase):
    WIKITEXT = """
{{center|''The future is written in blood and sand.''}}
== Paul Atreides ==
* ''[to Gurney]'' Long live the fighters of the desert.
* I am Paul Muad'dib Atreides, Duke of Arrakis, and I will lead you.
* I am Paul Muad'dib Atreides, Duke of Arrakis, and I will lead you.
: Written by Denis Villeneuve and Jon Spaihts.
== Taglines ==
* The future is written in blood and sand.
== External links ==
* https://example.com/dune
"""

    def test_parse_keeps_whole_lines_and_strips_noise(self):
        lines = O._parse_wikiquote(self.WIKITEXT)
        self.assertEqual(len(lines), 2)          # dedup + credits/taglines out
        self.assertEqual(lines[0], "Long live the fighters of the desert.")
        self.assertTrue(lines[1].startswith("I am Paul"))
        self.assertFalse(any("Villeneuve" in ln for ln in lines))
        self.assertFalse(any("future is written" in ln for ln in lines))

    def test_long_quote_is_chunked_under_cap(self):
        body = " ".join(["word%d" % i for i in range(40)])
        chunks = O._split_quote(body, cap=28)
        self.assertEqual(len(chunks), 2)
        self.assertTrue(all(len(c.split()) <= 28 for c in chunks))

    def test_short_page_is_not_cached(self):
        """4 repliques minimum : une page pauvre ne doit pas figer le film."""
        with mock.patch.object(O, "_cached", _no_cache), \
                mock.patch.object(O, "_wiki_page_titles", lambda *a, **k: ["X"]), \
                mock.patch.object(O, "_wiki_api",
                                  lambda *a, **k: {"parse": {"wikitext":
                                                             "* Too short."}}):
            self.assertEqual(O.wikiquote_lines("X"), [])


class MergeBuzz(unittest.TestCase):
    def test_dedupe_sum_and_max(self):
        buzz = {"quotes": ["I am Paul, Duke of Arrakis."], "controversy": 0.4,
                "moments": {"ending": 1}}
        omni = {"phrases": ["I am Paul Duke of Arrakis",     # dedup (ponctuation)
                            "The spice must flow, always."],
                "controversy": 0.9, "moments": {"ending": 2, "opening": 1},
                "wikipedia": {"page": "Dune: Part Two"},
                "scores": {"rt": {"audience": 95}},
                "offers": {"providers": ["Netflix"]},
                "footage": [{"height": 240}]}
        out = O.merge_buzz(buzz, omni)
        self.assertEqual(out["quotes"], ["I am Paul, Duke of Arrakis.",
                                         "The spice must flow, always."])
        self.assertEqual(out["moments"], {"ending": 3, "opening": 1})
        self.assertEqual(out["controversy"], 0.9)
        self.assertEqual(out["omni"]["offers"], ["Netflix"])
        self.assertEqual(out["omni"]["public_domain_footage"], 1)
        self.assertEqual(out["omni"]["wikipedia"], "Dune: Part Two")

    def test_none_buzz_still_works(self):
        out = O.merge_buzz(None, {"phrases": ["A line that is long enough."]})
        self.assertEqual(out["quotes"], ["A line that is long enough."])
        self.assertEqual(out["moments"], {})
        self.assertEqual(out["controversy"], 0.0)


class Discovery(unittest.TestCase):
    def test_year_is_propagated(self):
        with mock.patch.object(O, "wikipedia_film_list",
                               lambda year: ["Some 2026 Film"]), \
                mock.patch.object(O, "jw_popular",
                                  lambda *a, **k: [{"title": "Dune: Part Two 2024"},
                                                   {"title": "Flowervale Street"}]):
            rows = O.discovery_titles(10)
        by_title = {r["title"]: r for r in rows}
        self.assertEqual(by_title["Some 2026 Film"]["year"], "2026")
        self.assertEqual(by_title["Dune: Part Two 2024"]["year"], "2024")
        self.assertEqual(by_title["Flowervale Street"]["year"], "")
        self.assertEqual(by_title["Dune: Part Two 2024"]["from"], "justwatch")


class JustWatch(unittest.TestCase):
    PAGE = ('<img alt="Dune: Part Two" src="x"><img alt="Amazon Video">'
            '<img alt="Netflix"><img alt="Timothee Chalamet">'
            '<img alt="Apple TV">')

    def test_only_known_providers_and_final_url(self):
        def fake_http(url, data=None, timeout=30, retries=2, accept=None,
                      meta=None):
            if meta is not None:
                meta["url"] = url + "-2023"
            return self.PAGE

        with mock.patch.object(O, "_cached", _no_cache), \
                mock.patch.object(O, "_http", fake_http):
            offers = O.jw_offers("Dune: Part Two")
        self.assertEqual(offers["providers"], ["Amazon Video", "Netflix",
                                               "Apple TV"])
        self.assertTrue(offers["url"].endswith("dune-part-two-2023"))


class Archive(unittest.TestCase):
    def test_formats_sorted_and_filtered(self):
        docs = {"response": {"docs": [{"identifier": "nosferatu1922",
                                       "title": "Nosferatu", "year": 1922}]}}
        meta = {"files": [{"name": "nosferatu_240p.mp4", "height": "240",
                           "size": "1000"},
                          {"name": "nosferatu_1080p.mp4", "height": "1080",
                           "size": "9000"},
                          {"name": "thumb.jpg", "height": "0", "size": "10"}]}

        def fake_json(url, timeout=30):
            return docs if "advancedsearch" in url else meta

        with mock.patch.object(O, "_cached", _no_cache), \
                mock.patch.object(O, "_json", fake_json):
            rows = O.archive_feature("Nosferatu", 1922, 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["height"], 1080)
        self.assertIn("nosferatu_1080p.mp4", rows[0]["url"])


class RateLimit(unittest.TestCase):
    class _Resp:
        headers = {}

        def __init__(self, body):
            self._body = body

        def read(self):
            return self._body

        def geturl(self):
            return "https://example.test/final"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def test_429_is_waited_then_replayed(self):
        err = urllib.error.HTTPError("https://example.test", 429, "Too Many",
                                     {"Retry-After": "0"}, None)
        calls = {"n": 0}

        def fake_urlopen(req, timeout=30):
            calls["n"] += 1
            if calls["n"] == 1:
                raise err
            return self._Resp(b"ok")

        with mock.patch.object(O.urllib.request, "urlopen", fake_urlopen), \
                mock.patch.object(O.time, "sleep"), \
                mock.patch.dict(O._COOLDOWN, {}, clear=True):
            out = O._http("https://example.test/x")
        self.assertEqual(out, "ok")
        self.assertEqual(calls["n"], 2)
        self.assertNotIn("example.test", O._COOLDOWN)

    def test_partial_result_is_not_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            calls = {"n": 0}

            def producer():
                calls["n"] += 1
                return {"plot": "something"}

            with mock.patch.object(O, "_CACHE_DIR", cache), \
                    mock.patch.object(O, "_CACHE_V", "test-v7"):
                O._cached("k", 60, producer, guard=lambda d: False)
                O._cached("k", 60, producer, guard=lambda d: False)
                self.assertEqual(calls["n"], 2)
                O._cached("k", 60, producer, guard=lambda d: True)
                O._cached("k", 60, producer, guard=lambda d: True)
                self.assertEqual(calls["n"], 3)


class Config(unittest.TestCase):
    def test_4k_and_omni_are_effective(self):
        cfg = vf_config.load_config(ROOT)
        movies = cfg["movies"]
        # le TOML ecrasait le defaut 2160 avec 1080 : le Short 9:16 perdait
        # la moitie de sa resolution utile.
        self.assertEqual(movies["height"], 2160)
        self.assertTrue(movies["omni_enrich"])
        self.assertTrue(movies["omni_discovery"])

    def test_bot_wires_omni_into_buzz(self):
        src = (ROOT / "bot.py").read_text(encoding="utf-8")
        self.assertIn("vf_omni.dossier", src)
        self.assertIn("vf_omni.merge_buzz", src)

    def test_movies_wires_omni_discovery(self):
        src = (ROOT / "vf_movies.py").read_text(encoding="utf-8")
        self.assertIn("vf_omni.discovery_titles", src)


if __name__ == "__main__":
    unittest.main()
