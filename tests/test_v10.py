# -*- coding: utf-8 -*-
"""v10 unit tests (stdlib unittest, ZERO reseau) : dialogue gate + ancrage.

Ce que ces tests verrouillent - nes du run tg-generate 48444211568, deuxieme
video envoyee sur Telegram, dont le montage portait :

    [asr] span merged: 175 words (partial total 175)   <- 5 spans, 0.09 mot/s
    [omni] dossier 'The Super Mario Galaxy Movie': phrases=80 ...
    [scenes] montage buzz: 0 ancre(s) de replique

Les 80 repliques Wikiquote etaient LEGITIMES ("I'm not in love with Peach!",
"Nice to meet you, Yoshi.") : la source "Full Movie 4K" n'a simplement aucun
dialogue, donc rien a ancrer. La video sortait muette, montee sur un upload
fabrique. Le gate rejette desormais cette source (contrat "REJECTED") pour
que auto_mode essaie le candidat suivant puis l'etage clips officiels.

Run:  python -m unittest tests.test_v10 -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bot  # noqa: E402
import vf_buzz  # noqa: E402


class DialogueGateTest(unittest.TestCase):
    def test_real_film_passes(self):
        # 2000 mots sur 1500 s = 1.33 mot/s : densite d'un vrai film.
        ok, why = bot._dialogue_gate(2000, 1500.0, min_spans=5)
        self.assertTrue(ok)
        self.assertIn("1.33", why)

    def test_fake_full_movie_rejected(self):
        # Mesure EXACTE du run 48444211568 : 175 mots, 5 spans de 300 s + 2x45.
        ok, why = bot._dialogue_gate(175, 1950.0, min_spans=5)
        self.assertFalse(ok)
        self.assertIn("sans dialogue", why)
        self.assertIn("0.09", why)

    def test_asr_failure_never_rejects(self):
        # Aucun span transcrit (panne modele/reseau) : on ne condamne pas.
        ok, why = bot._dialogue_gate(0, 0.0, min_spans=0)
        self.assertTrue(ok)
        self.assertIn("insuffisant", why)

    def test_short_sample_never_rejects(self):
        ok, why = bot._dialogue_gate(5, 90.0, min_spans=1)
        self.assertTrue(ok)
        self.assertIn("insuffisant", why)

    def test_gate_can_be_disabled(self):
        ok, why = bot._dialogue_gate(0, 1950.0, min_wps=0, min_spans=5)
        self.assertTrue(ok)
        self.assertIn("desactive", why)

    def test_threshold_boundary(self):
        ok, _why = bot._dialogue_gate(350, 1000.0, min_wps=0.35, min_spans=3)
        self.assertTrue(ok)                       # 0.350 n'est pas < 0.35
        ok, _why = bot._dialogue_gate(349, 1000.0, min_wps=0.35, min_spans=3)
        self.assertFalse(ok)                      # 0.349 < 0.35

    def test_garbage_inputs_do_not_raise(self):
        for words, covered in ((None, None), ("12", "600"), ("x", "y")):
            ok, why = bot._dialogue_gate(words, covered, min_spans=2)
            self.assertIsInstance(ok, bool)
            self.assertTrue(why)


class PhraseAnchorDiagnosticTest(unittest.TestCase):
    def _transcript(self, said):
        words = []
        t = 0.0
        for w in said.split():
            words.append({"word": w, "start": round(t, 2), "end": round(t + 0.4, 2)})
            t += 0.4
        return {"words": words}

    def test_exact_quote_anchors(self):
        tr = self._transcript("well i am your father and you are my son")
        got = vf_buzz.phrase_anchors(tr, ["I am your father"])
        self.assertEqual(len(got), 1)
        self.assertGreaterEqual(got[0]["ratio"], 0.99)

    def test_unrelated_quote_yields_nothing(self):
        tr = self._transcript("well i am your father and you are my son")
        got = vf_buzz.phrase_anchors(tr, ["Nice to meet you, Yoshi."])
        self.assertEqual(got, [])

    def test_empty_transcript_is_not_an_exception(self):
        self.assertEqual(vf_buzz.phrase_anchors({}, ["I am your father"]), [])
        self.assertEqual(vf_buzz.phrase_anchors(None, None), [])


if __name__ == "__main__":
    unittest.main()
