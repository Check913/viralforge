# -*- coding: utf-8 -*-
"""v11 unit tests (stdlib unittest, ZERO reseau, ZERO ffmpeg) : reference style.

Ce que ces tests verrouillent, et pourquoi chacun existe :

1. Les valeurs du profil sont celles MESUREES sur la video de reference, pas des
   chiffres ronds choisis pour faire joli. Si quelqu'un "arrondit" -9.68 en -14
   (la norme plateforme), le test casse.
2. `loudnorm` REFUSE un true peak hors de [-9, 0]. Le profil vise +0.9 dBTP :
   passer 0.9 directement au filtre fait echouer ffmpeg avec
   "Value 0.900000 for parameter 'TP' out of range" (constate en execution).
   Le graphe doit donc plafonner a 0, baisser la cible integree d'autant, puis
   re-appliquer le exces en gain. C'est le bug le plus couteux du module.
3. Le recadrage 1:1 doit etre un VRAI crop (pas un scale qui ecrase l'image) :
   un 1080x1920 -> 1080x1080 coupe 420 px en haut et en bas.
4. Les axes que la passe ne peut pas observer sont declares "n/a" avec la
   raison, jamais "ok" par omission.

Run:  python -m unittest tests.test_v11 -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import vf_style  # noqa: E402


class TestMeasuredProfile(unittest.TestCase):
    def test_frame_is_the_measured_square_60fps(self):
        f = vf_style.REFERENCE["frame"]
        self.assertEqual((f["width"], f["height"], f["aspect"]), (1080, 1080, "1:1"))
        self.assertEqual(f["fps"], 60.0)

    def test_loudness_is_the_measured_master_not_the_platform_norm(self):
        a = vf_style.REFERENCE["audio"]
        self.assertAlmostEqual(a["lufs"], -9.7, places=1)
        self.assertGreater(a["true_peak"], 0.0)      # it clips, on purpose
        self.assertAlmostEqual(a["lra"], 6.3, places=1)
        self.assertNotEqual(a["lufs"], -14.0)

    def test_text_layer(self):
        t = vf_style.REFERENCE["text"]
        self.assertEqual(t["hook_text"], "ONLY MEN CAN DO THIS")
        self.assertAlmostEqual(t["hook_until_s"], 8.4, places=2)
        self.assertFalse(t["burned_dialogue_subs"])
        self.assertTrue(t["watermark_persistent"])
        self.assertEqual(t["watermark_corner"], "top-left")

    def test_beat_sync_is_section_level(self):
        t = vf_style.REFERENCE["timing"]
        self.assertFalse(t["beat_sync_rigid"])
        self.assertAlmostEqual(t["beat_bpm"], 156.58, places=2)

    def test_film_identity_declares_its_unverified_proof(self):
        self.assertEqual(vf_style.REFERENCE["film"]["title"], "Hope")
        self.assertIn("UNVERIFIED", vf_style.REFERENCE["film"]["frame_proof"])


class TestVarianceMatrix(unittest.TestCase):
    def test_every_axis_has_reference_range_and_reason(self):
        self.assertGreaterEqual(len(vf_style.VARIANCES), 15)
        for axis, row in vf_style.VARIANCES.items():
            self.assertEqual(len(row), 3, axis)
            ref, rng, why = row
            self.assertIsInstance(rng, tuple, axis)
            self.assertGreaterEqual(len(rng), 2, axis)
            self.assertTrue(str(why).strip(), axis)

    def test_reference_value_sits_inside_its_own_genre_range(self):
        # a matrix whose reference is outside the tolerated range is a bug:
        # every render would be flagged as an outlier.
        for axis, (ref, rng, _why) in vf_style.VARIANCES.items():
            if not isinstance(ref, (int, float)) or isinstance(ref, bool):
                continue
            lo, hi = min(rng), max(rng)
            self.assertGreaterEqual(ref, lo, "%s: %s < %s" % (axis, ref, lo))
            self.assertLessEqual(ref, hi, "%s: %s > %s" % (axis, ref, hi))

    def test_matrix_export_is_serialisable(self):
        m = vf_style.variance_matrix()
        self.assertEqual(set(m), set(vf_style.VARIANCES))
        for axis, row in m.items():
            self.assertEqual(set(row), {"reference", "range", "why"}, axis)
            self.assertIsInstance(row["range"], list)


class TestProfileMerge(unittest.TestCase):
    def test_without_config_returns_a_copy(self):
        p = vf_style.profile()
        p["frame"]["width"] = 720
        self.assertEqual(vf_style.REFERENCE["frame"]["width"], 1080)

    def test_ref_style_section_overrides_deeply(self):
        cfg = {"ref_style": {"frame": {"width": 720}, "audio": {"lufs": -14.0}}}
        p = vf_style.profile(cfg)
        self.assertEqual(p["frame"]["width"], 720)
        self.assertEqual(p["frame"]["height"], 1080)   # untouched sibling
        self.assertEqual(p["audio"]["lufs"], -14.0)
        self.assertEqual(p["audio"]["true_peak"], 0.9)  # untouched sibling

    def test_bad_section_is_ignored(self):
        self.assertEqual(vf_style.profile({"ref_style": "nope"})["frame"]["width"], 1080)


class TestSquareGraph(unittest.TestCase):
    def test_vertical_master_keeps_full_width_and_centres_vertically(self):
        g = vf_style.square_graph(1080, 1920, 60)
        self.assertIn("crop=1080:1080:0:420", g)
        self.assertIn("scale=1080:1080", g)
        self.assertIn("setsar=1", g)
        self.assertIn("fps=60", g)
        self.assertTrue(g.endswith("format=yuv420p"))

    def test_wide_source_keeps_full_height(self):
        # 2560x1440 -> 1440 square, 1120 px of horizontal freedom
        self.assertIn("crop=1440:1440:560:0", vf_style.square_graph(2560, 1440, 30))

    def test_square_source_needs_no_pan(self):
        self.assertIn("crop=1080:1080:0:0", vf_style.square_graph(1080, 1080, 60))

    def test_pan_is_clamped_inside_the_frame(self):
        self.assertIn("crop=1080:1080:0:840",
                      vf_style.square_graph(1080, 1920, 60, x_center=9.0))
        self.assertIn("crop=1080:1080:0:0",
                      vf_style.square_graph(1080, 1920, 60, x_center=-9.0))


class TestLoudnessGraph(unittest.TestCase):
    def test_over_zero_true_peak_is_never_handed_to_loudnorm(self):
        # THE regression: loudnorm rejects TP > 0 ("out of range [-9 - 0]").
        g = vf_style.loudness_graph(-9.7, 0.9, 6.3)
        self.assertIn("loudnorm=I=-10.6:TP=0.0:LRA=6.3", g)
        self.assertIn("volume=0.90dB", g)
        self.assertNotIn("TP=0.9", g)

    def test_negative_true_peak_is_passed_through_unchanged(self):
        g = vf_style.loudness_graph(-14.0, -1.5, 11.0)
        self.assertIn("loudnorm=I=-14.0:TP=-1.5:LRA=11.0", g)
        self.assertNotIn("volume=", g)

    def test_true_peak_below_the_filter_floor_is_clamped(self):
        g = vf_style.loudness_graph(-9.7, -20.0, 6.3)
        self.assertIn("TP=-9.0", g)

    def test_exact_zero_needs_no_extra_gain(self):
        g = vf_style.loudness_graph(-9.7, 0.0, 6.3)
        self.assertIn("TP=0.0", g)
        self.assertNotIn("volume=", g)


class TestVarianceReport(unittest.TestCase):
    def _actual(self, **kw):
        base = {"width": 1080, "height": 1080, "aspect": "1:1", "fps": 60.0,
                "duration_s": 50.4, "has_audio": True, "lufs": -9.8,
                "true_peak": 0.8, "lra": 5.5}
        base.update(kw)
        return base

    def test_matching_file_scores_ok_on_every_observable_axis(self):
        rows = {r["axis"]: r for r in vf_style.variance_report(self._actual())}
        for axis in ("aspect", "frame", "fps", "lufs"):
            self.assertEqual(rows[axis]["verdict"], "ok", axis)

    def test_wrong_geometry_and_loudness_are_flagged(self):
        rows = {r["axis"]: r for r in vf_style.variance_report(
            self._actual(width=1080, height=1920, aspect="9:16", fps=30.0, lufs=-14.2))}
        for axis in ("aspect", "frame", "fps", "lufs"):
            self.assertEqual(rows[axis]["verdict"], "off", axis)

    def test_unobservable_axes_are_declared_na_with_a_reason(self):
        rows = {r["axis"]: r for r in vf_style.variance_report(self._actual())}
        for axis in ("cuts_total", "hook_until_s", "watermark_corner", "beat_sync"):
            self.assertEqual(rows[axis]["verdict"], "n/a", axis)
            self.assertTrue(rows[axis]["note"].strip(), axis)

    def test_missing_audio_is_reported_honestly(self):
        rows = {r["axis"]: r for r in vf_style.variance_report(
            self._actual(lufs=None, has_audio=False))}
        self.assertEqual(rows["lufs"]["verdict"], "off")
        self.assertIn("no audio stream", rows["lufs"]["note"])

    def test_unmeasurable_loudness_is_not_called_a_missing_stream(self):
        rows = {r["axis"]: r for r in vf_style.variance_report(
            self._actual(lufs=None, has_audio=True))}
        self.assertIn("not measurable", rows["lufs"]["note"])


class TestAspect(unittest.TestCase):
    def test_reduces_to_the_simplest_ratio(self):
        self.assertEqual(vf_style._aspect(1080, 1080), "1:1")
        self.assertEqual(vf_style._aspect(1080, 1920), "9:16")
        self.assertEqual(vf_style._aspect(1920, 1080), "16:9")

    def test_degenerate_input_never_raises(self):
        self.assertEqual(vf_style._aspect(0, 0), "?")
        self.assertEqual(vf_style._aspect(None, 1080), "?")


if __name__ == "__main__":
    unittest.main(verbosity=2)
