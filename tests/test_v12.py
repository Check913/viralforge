# -*- coding: utf-8 -*-
"""v12 - reference cut rhythm + dialogue-first mix.

Locks the measured causes of the user's complaint on run 48556610140:
  1. "ya meme pas une reele scene"      -> the edit opened on 1.0-1.6 s cuts
     while the reference holds 76 % of its runtime in 8 scenes (cuts.json);
  2. "on n'entend pas la voix"          -> song bed at 0.85 vs movie audio at
     0.95: measured below, the OLD chain left the song only 1.3 dB under the
     dialogue, i.e. masked;
  3. "les transitions sont mal faites"  -> a 0.35 s BLACK separator mid-Short
     and a white flash on EVERY outro cut (a strobe, not an edit).

The mix is verified by RENDERING the real filter lines from
vf_edit._montage_audio_filters on a speech-shaped bus and a loud music master,
then decomposing the measured energy (amix normalize=0 is a linear sum, so the
song contribution is exactly mix_power - voice_power).
"""
import math
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import vf_edit as ED
import vf_scenes as SCN

FFMPEG = shutil.which("ffmpeg")


def _run(cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace",
                          stdin=subprocess.DEVNULL)


def _mean_db(path):
    r = _run([FFMPEG, "-hide_banner", "-i", str(path), "-af", "volumedetect",
              "-f", "null", "-"])
    for line in r.stderr.splitlines():
        if "mean_volume:" in line:
            return float(line.split("mean_volume:")[1].split("dB")[0])
    raise AssertionError("no mean_volume for %s" % path)


def _separation_db(mix_db, voice_db):
    """How far the SONG sits under the voice, from two linear mixes."""
    p_mix, p_voice = 10 ** (mix_db / 10.0), 10 ** (voice_db / 10.0)
    p_song = max(p_mix - p_voice, 1e-12)
    return 10.0 * math.log10(p_voice / p_song)


class TestReferenceRhythm(unittest.TestCase):
    def test_measured_reference_shots_sum_to_the_master(self):
        self.assertAlmostEqual(sum(SCN.REF_SHOT_SECONDS), 50.317, places=2)

    def test_held_scenes_dominate_like_the_reference(self):
        # 8 held scenes = 39.55 s of the 50.32 s master -> 78.6 %
        held = sum(SCN.REF_SHOT_SECONDS[:8])
        self.assertGreater(held / sum(SCN.REF_SHOT_SECONDS), 0.75)

    def test_plan_is_held_scene_first(self):
        # The REAL plan (per-role display lists applied), not the declared
        # default of each tuple - that is what the renderer zips onto picks.
        slots = SCN.montage_plan_slots()
        total = sum(d for _r, d, _s in slots)
        # "Held" is the reference's own definition: a shot of 2.5 s or more.
        # In REF_SHOT_SECONDS the 8 held scenes are 39.55 of 50.32 s (78.6 %).
        held = sum(d for _r, d, _s in slots if d >= 2.5)
        self.assertGreaterEqual(held / total, 0.75,
                                "long scenes must carry the first act")
        # +3.0 s end card -> the delivered Short must land on the 50.35 s
        # reference (run 48617123943 shipped 32.4 s and still said "ok").
        self.assertGreaterEqual(total + 3.0, 47.4)
        self.assertLessEqual(total + 3.0, 53.4)
        hook = [d for r, d, _s in slots if r == "hook"][0]
        self.assertGreaterEqual(hook, 3.5, "opener must be a held image")
        self.assertTrue([d for r, d, _s in slots if r == "outro"])
        self.assertTrue(all(d <= 1.0 for r, d, _s in slots if r == "outro"),
                        "outro stays rapid-fire")
        self.assertGreaterEqual(len(slots), 16, "too few shots to read as a montage")
        self.assertLessEqual(len(slots), 24)

    def test_no_black_separator_mid_short(self):
        self.assertEqual(SCN._BLACK_SEP, 0.0,
                         "reference is hard cuts end to end")

    def test_flash_only_on_the_closing_cuts(self):
        self.assertEqual(SCN._FLASH_LAST_N, 3)


class TestClipToEdit(unittest.TestCase):
    """The 2026-12 format request: ONE scene + a beat drop, voices cut.

    0-3 s hook / ~39 s CONTINUOUS scene (dead air removed) / last 5 s drop
    with 4-6 rapid cuts, the film's voices muted and the track at full level.
    """

    def test_plan_is_hook_scene_drop(self):
        slots = SCN.montage_plan_slots("clip_to_edit")
        roles = [r for r, _d, _s in slots]
        self.assertEqual(roles.count("hook"), 1)
        self.assertEqual(roles.count("scene"), 1)
        self.assertEqual(roles.count("drop"), 5, "4-6 rapid cuts at the end")
        hook = [d for r, d, _s in slots if r == "hook"][0]
        self.assertLessEqual(hook, 3.0, "hook must land inside the first 3 s")
        scene = [d for r, d, _s in slots if r == "scene"][0]
        self.assertGreaterEqual(scene, 30.0, "the scene is ONE long passage")
        self.assertTrue(all(d <= 1.0 for r, d, _s in slots if r == "drop"),
                        "the drop is rapid-fire")
        total = sum(d for _r, d, _s in slots)
        self.assertGreaterEqual(total + 3.0, 47.4)
        self.assertLessEqual(total + 3.0, 53.4)

    def test_reference_arc_is_untouched(self):
        self.assertEqual(SCN.montage_format(None), "reference")
        self.assertEqual(SCN.montage_format(""), "reference")
        self.assertEqual(SCN.montage_format("nonsense"), "reference")
        self.assertEqual(SCN.montage_format("CLIP_TO_EDIT"), "clip_to_edit")
        roles = [r for r, _d, _s in SCN.montage_plan_slots()]
        self.assertIn("feature", roles)
        self.assertNotIn("scene", roles)

    @unittest.skipUnless(FFMPEG, "ffmpeg required")
    def test_scene_keep_ranges_removes_dead_air_without_shortening(self):
        # 60 s of tone with two 2 s holes: 0-10 / 12-30 / 32-60.
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "scene.wav"
            made = _run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
                         "-f", "lavfi", "-i",
                         "sine=frequency=440:sample_rate=48000:duration=60",
                         "-af", "volume=volume=0:enable='between(t,10,12)"
                                "+between(t,30,32)'",
                         "-ac", "2", str(src)])
            self.assertEqual(made.returncode, 0, made.stderr[-800:])
            pieces, kept = SCN._scene_keep_ranges(str(src), 0.4, 20.0, 60.0)
            self.assertEqual(len(pieces), 2, pieces)
            self.assertAlmostEqual(kept, 20.0, delta=0.4)
            self.assertGreaterEqual(pieces[1][0] - pieces[0][1], 1.8,
                                    "the 2 s silence must be cut, not played")
            self.assertAlmostEqual(pieces[0][0], 0.4, places=2)

    @unittest.skipUnless(FFMPEG, "ffmpeg required")
    def test_drop_mutes_the_film_voice_and_lifts_the_beat(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            voice, music, silent = td / "v.wav", td / "m.wav", td / "s.wav"
            for path, src in ((voice, "sine=frequency=500:duration=8"),
                              (music, "sine=frequency=200:duration=8"),
                              (silent, "anullsrc=channel_layout=stereo:"
                                       "sample_rate=48000")):
                made = _run([FFMPEG, "-y", "-hide_banner", "-loglevel",
                             "error", "-f", "lavfi", "-i", src, "-t", "8",
                             "-ac", "2", str(path)])
                self.assertEqual(made.returncode, 0, made.stderr[-800:])

            def render(v, m, tag):
                out = td / ("mix_%s.wav" % tag)
                graph = ";".join(ED._montage_audio_filters(
                    0.30, norm=False, drop_t=4.0))
                r = _run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
                          "-i", str(v), "-i", str(m), "-filter_complex",
                          graph, "-map", "[mix]", "-t", "8", str(out)])
                self.assertEqual(r.returncode, 0, r.stderr[-800:])
                return out

            def mean_db(path, ss, dur):
                r = _run([FFMPEG, "-hide_banner", "-ss", "%.2f" % ss,
                          "-t", "%.2f" % dur, "-i", str(path),
                          "-af", "volumedetect", "-f", "null", "-"])
                for line in r.stderr.splitlines():
                    if "mean_volume:" in line:
                        return float(line.split("mean_volume:")[1]
                                     .split("dB")[0])
                raise AssertionError("no mean_volume for %s" % path)

            voice_mix = render(voice, silent, "voice")
            before = mean_db(voice_mix, 0.5, 3.0)
            after = mean_db(voice_mix, 4.5, 3.0)
            self.assertGreater(before, -30.0, "the scene must be audible")
            self.assertLess(after, before - 40.0,
                            "the film's voices must be CUT at the drop")

            music_mix = render(silent, music, "music")
            bed = mean_db(music_mix, 0.5, 3.0)
            beat = mean_db(music_mix, 4.5, 3.0)
            self.assertGreater(beat, bed + 15.0,
                               "the beat must take over at the drop")


class TestDialogueFirstMix(unittest.TestCase):
    """Render the real chain: voice bus vs voice+music bus."""

    @classmethod
    def setUpClass(cls):
        if not FFMPEG:
            raise unittest.SkipTest("ffmpeg missing")
        cls.tmp = Path(tempfile.mkdtemp(prefix="vf12_"))
        cls.voice = cls.tmp / "voice.wav"
        cls.music = cls.tmp / "music.wav"
        cls.silence = cls.tmp / "silence.wav"
        raw = cls.tmp / "raw.wav"
        _run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
              "-i", "anoisesrc=c=pink:r=48000:a=0.06", "-t", "6.0",
              "-ar", "48000", "-ac", "2", str(raw)])
        if not raw.exists():
            raise unittest.SkipTest("ffmpeg lavfi unavailable")
        # speech-shaped bus pulled up to a realistic in-mix level
        gain = -24.0 - _mean_db(raw)
        _run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-i", str(raw),
              "-af", "highpass=f=250,lowpass=f=3400,volume=%.2fdB" % gain,
              str(cls.voice)])
        # loud modern trending master (~ -11 LUFS): 12.6 dB ABOVE the dialogue
        _run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
              "-i", "anoisesrc=c=white:r=48000:a=0.35", "-t", "6.0",
              "-ar", "48000", "-ac", "2", str(cls.music)])
        _run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
              "-i", "anullsrc=r=48000:cl=stereo", "-t", "6.0", str(cls.silence)])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _render(self, dialogue, music, lines, tag):
        out = self.tmp / ("%s.wav" % tag)
        r = _run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
                  "-i", str(dialogue), "-i", str(music),
                  "-filter_complex", ";".join(lines),
                  "-map", "[mix]", "-t", "6.0", str(out)])
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        return out

    def test_new_chain_keeps_the_song_far_under_the_voice(self):
        new = ED._montage_audio_filters(norm=False)
        voice_only = self._render(self.voice, self.silence, new, "n_v")
        mix = self._render(self.voice, self.music, new, "n_mix")
        sep = _separation_db(_mean_db(mix), _mean_db(voice_only))
        # measured 10.2 dB with a -11 LUFS master (was 1.3 dB in the old chain)
        self.assertGreater(sep, 8.0,
                           "song only %.1f dB under the dialogue" % sep)

    def test_old_chain_is_measurably_worse(self):
        old = [
            "[1:a]aresample=48000,volume=0.85[mm]",
            "[0:a]asplit[ma][msc]",
            "[msc]volume=0.95[msc2]",
            "[mm][msc2]sidechaincompress=threshold=0.012:ratio=9:"
            "attack=6:release=280:makeup=1.0[duck]",
            "[ma]volume=0.95[ma2]",
            "[ma2][duck]amix=inputs=2:duration=first:normalize=0[mix]",
        ]
        new = ED._montage_audio_filters(norm=False)
        old_sep = _separation_db(
            _mean_db(self._render(self.voice, self.music, old, "o_mix")),
            _mean_db(self._render(self.voice, self.silence, old, "o_v")))
        new_sep = _separation_db(
            _mean_db(self._render(self.voice, self.music, new, "n2_mix")),
            _mean_db(self._render(self.voice, self.silence, new, "n2_v")))
        self.assertGreater(new_sep, old_sep + 5.0,
                           "old %.1f dB vs new %.1f dB" % (old_sep, new_sep))

    def test_bed_level_and_chain_are_what_they_claim(self):
        self.assertLessEqual(ED.MONTAGE_MUSIC_BED, 0.35)
        lines = ";".join(ED._montage_audio_filters())
        self.assertIn("acompressor", lines)
        self.assertIn("sidechaincompress", lines)
        self.assertIn("alimiter", lines)
        self.assertIn("loudnorm=I=-14", lines)


class TestOverlaySeverity(unittest.TestCase):
    """Run 48556610140 lost 18/18 slots to a binary overlay veto.

    The per-window re-check flagged candidates on ONE or TWO zones of a
    letterboxed frame (detector noise) and the plan threw the whole role
    away ("candidate pool exhausted"). It must now return a severity the
    caller can grade, and still fail closed on a real burned logo.
    """

    def test_unreadable_source_fails_closed(self):
        import vf_scrape as SC
        bad, zones, sev = SC.check_overlay_window_detail(
            "Z:/does/not/exist.mp4", 0.0, 2.0)
        self.assertTrue(bad)
        self.assertIsInstance(zones, list)
        self.assertEqual(sev, 1.0)

    def _video(self, td, name, logo):
        import vf_scrape as SC  # noqa: F401  (documents the module under test)
        from PIL import Image, ImageDraw
        src = td / name
        # cellauto: every pixel changes over time, so a static-edge
        # detector has nothing to latch on. testsrc2 is half static colour
        # bars and legitimately looks like a burned overlay.
        # mandelbrot fills the frame and moves everywhere: measured clean
        # (sev 0.0000) where cellauto leaves static bands and testsrc2 is
        # half static bars. Never ends, so the OUTPUT -t below bounds it.
        cmd = [FFMPEG, "-y", "-v", "error", "-f", "lavfi",
               "-i", "mandelbrot=s=640x360:r=30"]
        if logo:
            png = td / (name + "_logo.png")
            im = Image.new("L", (160, 48), 255)
            ImageDraw.Draw(im).text((6, 6), "VFF LIVE", fill=0)
            im.save(png)
            cmd += ["-loop", "1", "-t", "3", "-i", str(png),
                    "-filter_complex", "[0:v][1:v]overlay=12:12[v]",
                    "-map", "[v]"]
        else:
            cmd += ["-map", "0:v"]
        cmd += ["-t", "3", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)]
        subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL)
        return src

    def test_moving_footage_is_clean(self):
        import vf_scrape as SC
        if not FFMPEG:
            self.skipTest("ffmpeg absent")
        with tempfile.TemporaryDirectory() as td:
            src = self._video(Path(td), "clean.mp4", logo=False)
            bad, zones, sev = SC.check_overlay_window_detail(
                str(src), 0.2, 2.8, sample_n=4)
            self.assertFalse(bad, "false positive on moving footage: %s" % zones)
            self.assertEqual(sev, 0.0)

    def test_burned_logo_is_graded_not_just_flagged(self):
        import vf_scrape as SC
        if not FFMPEG:
            self.skipTest("ffmpeg absent")
        with tempfile.TemporaryDirectory() as td:
            src = self._video(Path(td), "burned.mp4", logo=True)
            bad, zones, sev = SC.check_overlay_window_detail(
                str(src), 0.2, 2.8, sample_n=4)
            self.assertTrue(bad, "burned logo missed")
            self.assertIn("cell-00", zones)
            self.assertGreater(sev, 0.002)
            self.assertLessEqual(sev, 1.0)


class TestBotWiring(unittest.TestCase):
    def test_movie_path_builds_dialogue_words(self):
        src = (Path(__file__).resolve().parent.parent / "bot.py").read_text(
            encoding="utf-8")
        self.assertIn("_montage_dialogue_words(", src)
        self.assertIn("cap_words = montage_cap_words", src)
        self.assertNotIn("cap_words = []          # HOOK-ONLY", src)

    def test_clip_tier_is_not_judged_by_the_full_film_gate(self):
        # run 48588964637: the fallback "clips" tier downloaded 410/113/147 s
        # sources and rejected every one as "not a FULL movie", so the run
        # ended with zero renders. The gate must follow the tier.
        import bot
        mv = {"full_movie_source": True, "full_min_duration": 2400.0}
        self.assertTrue(bot._is_full_movie_source(mv, None))   # manual run
        self.assertTrue(bot._is_full_movie_source(mv, "full"))
        self.assertFalse(bot._is_full_movie_source(mv, "clip"))
        self.assertFalse(bot._is_full_movie_source(mv, "scene"))
        self.assertFalse(bot._is_full_movie_source(
            {"full_movie_source": False}, "full"))

    def test_speech_roles_match_the_caption_mapper(self):
        # montage_words() only emits words for these roles - the ASR helper
        # must transcribe exactly the same set or captions stay empty.
        import bot
        self.assertEqual(set(bot._MONTAGE_SPEECH_ROLES),
                         {"hook", "feature", "peak", "scene"})


class StyleReportTest(unittest.TestCase):
    """[style] must PROVE the format, not print n/a for axes it decided."""

    FACTS = {"cuts_total": 21, "opening_hold_s": 3.75, "tail_shot_s": 0.35,
             "hook_until_s": 8.4, "watermark_corner": "top-left",
             "watermark_margin_y": 18, "beat_sync": "section",
             "beat_err": 0.0}
    ACTUAL = {"aspect": "1:1", "width": 1080, "height": 1080, "fps": 60.0,
              "lufs": -9.7, "true_peak": 0.9, "lra": 6.3, "duration_s": 50.4,
              "saturation": 35.9, "black_p2": 16.6, "has_audio": True}

    def test_declared_axes_are_measured_not_na(self):
        import vf_style as ST
        rows = {r["axis"]: r for r in
                ST.variance_report(self.ACTUAL, facts=self.FACTS)}
        for axis in ("cuts_total", "opening_hold_s", "tail_shot_s",
                     "hook_until_s", "watermark_corner",
                     "watermark_margin_y", "beat_sync"):
            self.assertEqual(rows[axis]["verdict"], "ok", axis)
            self.assertIsNotNone(rows[axis]["actual"], axis)

    def test_observable_axes_come_from_the_file(self):
        import vf_style as ST
        rows = {r["axis"]: r for r in ST.variance_report(self.ACTUAL, facts={})}
        for axis in ("saturation", "black_p2", "true_peak", "lra",
                     "duration_s"):
            self.assertEqual(rows[axis]["verdict"], "ok", axis)
            self.assertEqual(rows[axis]["actual"], self.ACTUAL[axis])

    def test_duration_is_judged_against_the_reference_not_the_shorts_limit(self):
        # 22-60 s "ok" let a 32.4 s delivery pass as a 50.35 s reference.
        import vf_style as ST
        for dur, want in ((50.4, "ok"), (48.6, "ok"), (52.2, "ok"),
                          (47.0, "off"), (52.6, "off")):
            actual = dict(self.ACTUAL, duration_s=dur)
            rows = {r["axis"]: r for r in ST.variance_report(actual, facts={})}
            self.assertEqual(rows["duration_s"]["verdict"], want, dur)
            self.assertIn("drift", rows["duration_s"]["note"])

    def test_measured_mode_is_a_constant_gain_without_loudnorm(self):
        import vf_style as ST
        g = ST.loudness_graph(-9.7, 0.9, 6.3, 48000, measured_i=-22.4)
        self.assertNotIn("loudnorm", g)
        self.assertIn("volume=12.70dB", g)      # -9.7 - (-22.4)
        self.assertIn("alimiter", g)
        self.assertIn("level=disabled", g)
        self.assertIn("limit=1.000", g)         # 0.9 dBTP is capped at 0
        g = ST.loudness_graph(-9.7, -1.0, 6.3, 48000, measured_i=-20.0)
        self.assertIn("volume=10.30dB", g)
        self.assertIn("limit=0.891", g)         # -1 dBTP = 0.891 linear

    def test_shaping_threshold_follows_the_programme_level(self):
        # A fixed -30 dBFS threshold barely touches a -26 LUFS mix and
        # crushes a -14 one; the threshold must ride the measured level.
        import vf_style as ST
        g1 = ST.build_shaping(-26.5)
        g2 = ST.build_shaping(-14.0)
        self.assertIn("threshold=-30.0dB", g1)
        self.assertIn("threshold=-17.5dB", g2)
        self.assertIn("ratio=2.50", g1)
        self.assertEqual(ST.build_shaping(None), "")

    def test_missing_facts_stay_na_with_a_reason(self):
        import vf_style as ST
        rows = {r["axis"]: r for r in ST.variance_report({}, facts={})}
        for axis in ("cuts_total", "hook_until_s", "watermark_corner",
                     "beat_sync"):
            self.assertEqual(rows[axis]["verdict"], "n/a", axis)
            self.assertTrue(rows[axis]["note"], axis)

    def test_square_graph_crops_above_the_master_watermark(self):
        import vf_style as ST
        g = ST.square_graph(1080, 1920, 60.0)
        self.assertIn("crop=1080:1080:0:420", g)   # centre of a 9:16 master
        self.assertIn("scale=1080:1080", g)
        # the crop starts BELOW the top-right mark (y=286 in a 1920 master),
        # so the style pass has to re-burn the brand on the square
        self.assertGreater(420, 286)

    def _corner_luma(self, path, side=80, at=18):
        p = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1",
             "-vf", "crop=%d:%d:%d:%d,format=gray" % (side, side, at, at),
             "-f", "rawvideo", "pipe:1"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, check=True)
        data = p.stdout or b""
        return (sum(data) / float(len(data))) if data else -1.0

    def test_style_pass_reburns_the_watermark_on_the_square(self):
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg absent")
        import vf_style as ST
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            src = td / "src.mp4"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                            "-i", "color=c=black:s=270x480:d=1:r=30",
                            "-f", "lavfi", "-i", "sine=f=440:d=1",
                            "-shortest", "-c:v", "libx264", "-pix_fmt",
                            "yuv420p", "-c:a", "aac", str(src)], check=True,
                           stdin=subprocess.DEVNULL)
            brand = td / "brand.png"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                            "-i", "color=c=white:s=60x30:d=1", "-frames:v", "1",
                            str(brand)], check=True, stdin=subprocess.DEVNULL)
            plain, burned = td / "plain.mp4", td / "burned.mp4"
            ST.apply_profile(src, plain, width=270, height=270, fps=30)
            ST.apply_profile(src, burned, width=270, height=270, fps=30,
                             brand_png=brand)
            for out in (plain, burned):
                info = ST.C.ffprobe(str(out))
                self.assertEqual((info.get("width"), info.get("height")),
                                 (270, 270), out.name)
            # the 1:1 crop dropped the master's mark: re-burned must show
            self.assertGreater(self._corner_luma(burned),
                               self._corner_luma(plain) + 20.0)


if __name__ == "__main__":
    unittest.main()
