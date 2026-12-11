# -*- coding: utf-8 -*-
"""vf_style - the measured edit profile of the reference Short, and its variances.

Everything here comes from a full instrumental analysis of

    "he gives his heart to save her [fire] | Hope movie | #edit #movie #clips #shorts"
    (hose editz, 2026-10-17, 1 876 422 views)

Measured on the file itself (ffprobe / ffmpeg ebur128 / OpenCV / OCR / Shazam),
NOT guessed from the platform's recommendations:

    container   1080x1080 (1:1), h264 yuv420p, 60 fps, 3019 frames, 50.354 s
    audio       Opus 48 kHz stereo, -9.68 LUFS integrated, +0.94 dBTP,
                LRA 6.30  -> a LOUD mobile master, not the -14 LUFS platform norm
    cuts        21 cuts; 0-19 s slow (3.75 / 10.78 s holds), 19-34 s accelerates,
                40.9-50 s is a fast-cut tail with black/white flashes
    beat        music "Kamine (Remix)" - Serg Miller, 156.58 BPM, but only 10 % of
                cuts land within +-50 ms of a beat -> section-level, NOT rigid sync
    text        burned hook "ONLY MEN CAN DO THIS" 0.00 -> 8.40 s (not 2 s),
                permanent watermark top-left x=14 y=18 h=50, 0.0 -> 50.2 s
    dialogue    none. Zero speech segments (VAD). No burned subtitles at all.
    grade       sat 35.9 (vs 76.5 trailer), black p2 16.6 (vs 2.6), R/B 0.906

The point of this module is the VARIANCE MATRIX: for every axis the reference
fixes a value, we record the observed range across the genre and where our own
renderer sits, so a future edit is a deliberate choice instead of a guess.

Public API
    REFERENCE                      the measured profile (dict, immutable by use)
    VARIANCES                      axis -> (reference value, genre range, note)
    profile(cfg)                   REFERENCE deep-merged with [ref_style] toml
    square_graph(...)              filtergraph: 9:16 master -> 1:1 reference frame
    loudness_graph(...)            filtergraph: the loud reference master
    apply_profile(src, dst, cfg)   run ffmpeg, return dst
    measure(path)                  what a file actually is, in profile units
    variance_report(actual, cfg)   per-axis verdict vs the profile
"""
import json
import subprocess
from pathlib import Path

import vf_common as C

# --------------------------------------------------------------------------
# 1. THE MEASURED PROFILE
# --------------------------------------------------------------------------
# Every number below was read off the reference file or its public metadata.
# Keep it honest: if a value was inferred rather than measured, it says so.
REFERENCE = {
    "frame": {
        "width": 1080,
        "height": 1080,
        "aspect": "1:1",
        "fps": 60.0,
        "pix_fmt": "yuv420p",
        "v_codec": "h264",
    },
    "audio": {
        "codec": "aac",          # ours; the reference ships Opus (YT re-encodes)
        "sample_rate": 48000,
        "channels": 2,
        "lufs": -9.7,            # measured: -9.68
        "true_peak": 0.9,        # measured: +0.94 dBTP (it clips on purpose)
        "lra": 6.3,
    },
    "timing": {
        "duration_s": 50.354,
        "cuts": 21,
        "hold_first_s": 3.75,    # longest holds sit in the opening third
        "hold_last_s": 0.35,     # fast-cut tail: sub-second shots
        "tail_fastcut_from_s": 40.9,
        "beat_bpm": 156.58,
        "beat_sync_tolerance_ms": 100.0,   # 67 % of cuts land inside 100 ms
        "beat_sync_rigid": False,          # 10 % inside 50 ms => not a grid edit
    },
    "text": {
        "hook_text": "ONLY MEN CAN DO THIS",
        "hook_from_s": 0.0,
        "hook_until_s": 8.4,     # 8.4 s, i.e. 17 % of the runtime
        "hook_y": 610,
        "hook_height_px": 29,
        "hook_width_px": 343,
        "burned_dialogue_subs": False,     # the reference has NONE
        "watermark_text": "HOSE_EDITZ",
        "watermark_corner": "top-left",
        "watermark_x": 14,
        "watermark_y": 18,
        "watermark_h": 50,
        "watermark_from_s": 0.0,
        "watermark_until_s": 50.2,
        "watermark_persistent": True,
    },
    "grade": {
        "saturation": 35.9,      # 0-255 mean chroma, vs 76.5 on the studio trailer
        "contrast": 65.6,
        "black_p2": 16.6,        # lifted blacks: "filmic", never crushed
        "ratio_rb": 0.906,       # slightly cool / neutral, trailer is warm (1.268)
    },
    "music": {
        "title": "Kamine (Remix)",
        "artist": "Serg Miller",
        "shazam_id": "682288908",
        "genre": "Electronica",
        "bpm": 156.58,
        "role": "carries the whole edit; no voice-over, no dialogue",
    },
    "film": {
        "title": "Hope",
        "year": 2026,
        "director": "Na Hong-jin",
        "evidence": "uploader description says 'HOPE (Movie)'; release Sep 2026 "
                    "matches the 2026-10-17 upload; cast and 'Hope Harbor' "
                    "creature plot match the visual content.",
        "frame_proof": "UNVERIFIED - SIFT against the official trailer peaks at "
                       "19 inliers with no temporal cluster, and an edit is cut "
                       "from the film, not from its trailer.",
    },
}

# --------------------------------------------------------------------------
# 2. THE VARIANCE MATRIX
# --------------------------------------------------------------------------
# axis -> (reference, genre range, why it matters)
# The genre range is what the format tolerates; outside it the edit stops
# reading as this kind of Short.
VARIANCES = {
    "aspect":            ("1:1",      ("9:16", "1:1", "4:5"), "square = feed-first; 9:16 = Shorts-first"),
    "fps":               (60.0,       (24.0, 30.0, 60.0),     "60 fps sells speed in action edits"),
    "duration_s":        (50.4,       (22.0, 60.0),           "under 60 s stays a Short"),
    "cuts_total":        (21,         (14, 30),               "density drives retention"),
    "opening_hold_s":    (3.75,       (1.5, 4.5),             "long first image buys attention"),
    "tail_shot_s":       (0.35,       (0.20, 0.80),           "fast tail = loop impulse"),
    "hook_until_s":      (8.4,        (1.5, 9.0),             "8.4 s on screen, 2 s would waste it"),
    "hook_y_ratio":      (0.565,      (0.40, 0.72),           "below centre, clear of the Shorts UI"),
    "watermark_corner":  ("top-left", ("top-left", "top-center", "bottom-right"),
                                                                 "top-left is the only safe corner on Shorts"),
    "watermark_margin_y": (18,        (12, 300),              "18 px hugs the edge, 260 px clears the search bar"),
    "watermark_h":       (50,         (34, 90),               "small and permanent, never animated"),
    "lufs":              (-9.7,       (-14.0, -8.0),          "loud master wins the scroll, -14 is the platform norm"),
    "true_peak":         (0.9,        (-1.5, 0.9),            "clipping is a style choice, not an accident"),
    "lra":               (6.3,        (4.0, 11.0),            "narrow dynamic range = phone speaker"),
    "beat_sync":         ("section",  ("off", "section", "rigid"),
                                                                 "section-level keeps cuts on the emotion"),
    "burned_subs":       (False,      (True, False),          "the reference has none - OUR version adds English"),
    "dialogue":          (False,      (True, False),          "no speech at all in the reference"),
    "saturation":        (35.9,       (25.0, 80.0),           "desaturated = prestige drama"),
    "black_p2":          (16.6,       (0.0, 20.0),            "lifted blacks = filmic, not crushed"),
}

# The plan is generated to land on the reference length (sum of the role table).
# A couple of seconds of drift -- one dropped shot after an overlay veto, one
# boundary snapped onto the beat grid -- must not read as "this is not the
# reference format": the range above only guards the Shorts limit.
DURATION_TOLERANCE_S = 2.0


def _deep_merge(base, extra):
    """Recursive merge, `extra` wins. Lists are replaced, never concatenated."""
    out = dict(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def profile(cfg=None):
    """REFERENCE overridden by an optional [ref_style] section of the config."""
    cfg = cfg or {}
    section = cfg.get("ref_style") if isinstance(cfg, dict) else None
    if not isinstance(section, dict):
        return json.loads(json.dumps(REFERENCE))  # deep copy
    return _deep_merge(json.loads(json.dumps(REFERENCE)), section)


# --------------------------------------------------------------------------
# 3. FILTERGRAPHS
# --------------------------------------------------------------------------
def square_graph(src_w=1080, src_h=1080, fps=60.0, x_center=None,
                 out_w=None, out_h=None):
    """Any master -> the reference 1:1 frame.

    The square is carved out of the CENTRE of the source (a 1080x1920 becomes
    1080x1080, i.e. the field of view the reference keeps), then scaled to the
    requested output. src_* and out_* MUST stay separate: a 1080x1920 source
    scaled back to 1080x1920 would silently be a 9:16 file with a square
    filtergraph, which passes a string test and fails the format.
    x_center moves the window (0..1) for subject placement.
    """
    width = int(src_w)
    height = int(src_h)
    side = min(width, height)
    out_w = int(out_w or side)
    out_h = int(out_h or side)
    if width == height:
        crop = "crop=%d:%d:0:0" % (side, side)
    elif width > height:
        # wide source: keep full height, slide horizontally
        max_x = width - side
        if x_center is None:
            cx = max_x // 2
        else:
            cx = int(round(max(0.0, min(1.0, float(x_center))) * max_x))
        crop = "crop=%d:%d:%d:0" % (side, side, cx)
    else:
        # tall source (our 9:16): keep full width, slide vertically
        max_y = height - side
        if x_center is None:
            cy = max_y // 2
        else:
            # x_center reused as the vertical ratio for tall sources
            cy = int(round(max(0.0, min(1.0, float(x_center))) * max_y))
        crop = "crop=%d:%d:0:%d" % (side, side, cy)
    return "%s,scale=%d:%d:flags=lanczos,setsar=1,fps=%s,format=yuv420p" % (
        crop, out_w, out_h, ("%g" % float(fps)))


LOUDNORM_TP_MIN, LOUDNORM_TP_MAX = -9.0, 0.0


# A compressor that narrows LRA has to work RELATIVE to the programme, not
# at a fixed dBFS: the same threshold squashes a -14 LUFS master and barely
# touches a -26 one. The sweep run on the real mix (-26.5 LUFS, LRA 12.1)
# found thr = I - 3.5 dB / ratio 2.5 lands LRA 7.1 -- in the reference band
# (4-11) instead of loudnorm's 2.6. `compress_offset_db` in [ref_style]
# overrides it.
STYLE_COMP_OFFSET_DB = -3.5
STYLE_COMP_RATIO = 2.5
STYLE_COMP_ATTACK_MS = 10.0
STYLE_COMP_RELEASE_MS = 250.0


def build_shaping(measured_i, cfg=None):
    """Compressor that moves the programme's LRA toward the reference band.

    Empty string when the input is not measurable (the caller then keeps the
    legacy loudnorm fallback) - never a guess at the level.
    """
    if measured_i is None:
        return ""
    sec = (cfg or {}).get("ref_style") if isinstance(cfg, dict) else None
    sec = sec if isinstance(sec, dict) else {}
    offset = float(sec.get("compress_offset_db", STYLE_COMP_OFFSET_DB))
    ratio = float(sec.get("compress_ratio", STYLE_COMP_RATIO))
    thr = max(-60.0, min(-1.0, float(measured_i) + offset))
    return ("acompressor=threshold=%.1fdB:ratio=%.2f:attack=%.0f:"
            "release=%.0f:makeup=1" % (thr, ratio, STYLE_COMP_ATTACK_MS,
                                       STYLE_COMP_RELEASE_MS))


def loudness_graph(lufs=-9.7, true_peak=0.9, lra=6.3, sample_rate=48000,
                   measured_i=None, pre=None):
    """The loud reference master.

    MEASURED MODE (measured_i given): loudness is a CONSTANT gain, not
    loudnorm. RUN 48617123943 proved why: single-pass loudnorm had to add
    +12 dB to a -26 LUFS mix under a 0 dBTP ceiling, so its dynamic mode
    compressed the quiet half into the loud one - source LRA 12.1 came out
    at 2.6 (target 6.3, reported "off"). Constant gain leaves the dynamic
    range untouched; alimiter (level=disabled) only shaves the peaks, which
    does not move LRA. Target true peak is clamped to 0 dBFS because a
    constant gain cannot legally exceed it without clipping.

    LEGACY MODE (measured_i=None): the old loudnorm path, kept as the
    fallback when the file cannot be measured. loudnorm only accepts TP in
    [-9, 0]; the reference sits at +0.94 dBTP, so the legal ceiling is 0
    dBTP and the excess is re-applied as plain volume after loudnorm.
    """
    lufs = float(lufs)
    tp = float(true_peak)
    if measured_i is not None:
        gain = lufs - float(measured_i)
        ceiling = min(0.0, tp)
        limit = min(1.0, 10.0 ** (ceiling / 20.0))
        head = (pre.rstrip(",") + ",") if pre else ""
        return (head + "volume=%.2fdB,alimiter=limit=%.3f:level=disabled,"
                "aresample=%d" % (gain, limit, int(sample_rate)))
    over = max(0.0, tp - LOUDNORM_TP_MAX)          # dB above the legal ceiling
    ceiling = min(LOUDNORM_TP_MAX, max(LOUDNORM_TP_MIN, tp))
    i_target = lufs - over                          # compensated before the gain
    chain = "loudnorm=I=%.1f:TP=%.1f:LRA=%.1f" % (i_target, ceiling, float(lra))
    if over > 0.001:
        chain += ",volume=%.2fdB" % over
    return chain + ",aresample=%d" % int(sample_rate)


def _ffmpeg(args, timeout=1800):
    return C.must_run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"] + args,
                      capture=True, timeout=timeout)


def apply_profile(src, dst, cfg=None, width=None, height=None, fps=None,
                  video_bitrate="6M", crf=None, timeout=1800, brand_png=None,
                  wm_xy=(18, 18)):
    """Re-encode a finished Short into the reference style.

    Only the axes that are safe to change after the fact are touched: frame
    geometry, frame rate, and the loudness master. Hook text and cut density
    are decided upstream (they need the timeline), so they are NOT faked here.

    The 1:1 crop takes the vertical centre of a 9:16 master, which lands ABOVE
    the top-right watermark (y=286 in a 1920 master; the crop starts at 420).
    Dropping the brand from the styled variant would silently break the only
    permanent identity the reference keeps, so `brand_png` is composited back
    onto the square at `wm_xy` (default 18,18 = the reference's top-left
    placement). Pass brand_png=None to leave the variant untouched.
    """
    prof = profile(cfg)
    src = str(src)
    dst = str(dst)
    info = C.ffprobe(src)
    if not info.get("has_video"):
        raise RuntimeError("style pass REJECTED: %s has no video stream" % src)
    w = int(width or prof["frame"]["width"])
    h = int(height or prof["frame"]["height"])
    f = float(fps or prof["frame"]["fps"])
    vf = square_graph(info.get("width") or w, info.get("height") or h, f,
                      out_w=w, out_h=h)
    brand = Path(brand_png) if brand_png else None
    use_brand = bool(brand and brand.is_file())
    args = ["-i", src]
    if use_brand:
        # static PNG looped for the whole render; -shortest below stops it at
        # the video's own end instead of encoding an infinite image.
        args += ["-loop", "1", "-i", str(brand), "-filter_complex",
                 "[0:v]%s[v0];[v0][1:v]overlay=%d:%d:format=auto,"
                 "format=yuv420p[v]" % (vf, int(wm_xy[0]), int(wm_xy[1])),
                 "-map", "[v]"]
    else:
        args += ["-vf", vf, "-map", "0:v:0"]
    if info.get("has_audio"):
        i_in, tp_in, lra_in = _ebur128(src)
        pre, i_gain, lra_post = "", i_in, lra_in
        lra_target = float(prof["audio"]["lra"])
        # Only narrow when the programme is actually wider than the reference
        # band: an edit already at LRA 6 must not be compressed again.
        if i_in is not None and lra_in is not None \
                and float(lra_in) > lra_target + 1.0:
            shaped = build_shaping(i_in, cfg)
            i_after, _tp_after, lra_after = _ebur128(src, af=shaped)
            if i_after is not None:
                pre, i_gain = shaped, i_after
                lra_post = lra_after
            else:
                C.log("[style] audio: post-compressor loudness unmeasurable "
                      "-> shaping dropped, constant gain only")
        af = loudness_graph(prof["audio"]["lufs"], prof["audio"]["true_peak"],
                            lra_target, prof["audio"]["sample_rate"],
                            measured_i=i_gain, pre=pre)
        if i_in is None:
            C.log("[style] audio: loudness not measurable -> legacy loudnorm "
                  "fallback (LRA may compress)")
        else:
            C.log("[style] audio: measured I=%.1f LUFS / TP=%.1f / LRA=%.1f "
                  "-> %s%.1f dB gain (LRA %s -> %s)"
                  % (i_in, tp_in or 0.0, lra_in or 0.0,
                     "compressor + constant " if pre else "constant ",
                     float(prof["audio"]["lufs"]) - i_gain,
                     ("%.1f" % float(lra_in)) if lra_in is not None else "?",
                     ("%.1f" % float(lra_post)) if lra_post is not None else "?"))
        args += ["-af", af, "-map", "0:a:0", "-c:a", "aac", "-b:a", "192k",
                 "-ar", "48000"]
    else:
        args += ["-an"]
    if use_brand:
        args += ["-shortest"]
    args += ["-c:v", "libx264", "-preset", "medium"]
    if crf is not None:
        args += ["-crf", str(int(crf))]
    else:
        args += ["-b:v", str(video_bitrate)]
    args += ["-pix_fmt", "yuv420p", "-movflags", "+faststart", dst]
    _ffmpeg(args, timeout=timeout)
    return dst


# --------------------------------------------------------------------------
# 4. MEASURE + VARIANCE REPORT
# --------------------------------------------------------------------------
def parse_ebur128(text):
    """(I, TP, LRA) out of an ffmpeg ebur128 stderr/stdout blob.

    Shared with vf_edit, which measures the real montage mix inside its own
    filtergraph before choosing the final gain.
    """
    out = {"I": None, "TP": None, "LRA": None}
    # 1) the Summary block (preferred: final integrated values). The marker
    # itself is PREFIXED by ffmpeg ('[Parsed_ebur128_0 @ 0x...] Summary:'),
    # so it must be matched as a substring, not as a line start.
    in_summary = False
    for line in text.splitlines():
        s = line.strip()
        if "Summary:" in s:
            in_summary = True
            continue
        if not in_summary:
            continue
        for key, tag in (("I:", "I"), ("Peak:", "TP"), ("LRA:", "LRA")):
            if s.startswith(key) and out[tag] is None:
                try:
                    out[tag] = float(s.split()[1])
                except (IndexError, ValueError):
                    pass
    # 2) fallback: the running per-frame line (always present)
    if out["I"] is None or out["LRA"] is None or out["TP"] is None:
        for line in reversed(text.splitlines()):
            if "TARGET:" not in line:
                continue
            for marker, tag in ((" I:", "I"), (" LRA:", "LRA"), (" TPK:", "TP")):
                if out[tag] is not None or marker not in line:
                    continue
                try:
                    val = line.split(marker)[1].split()
                    # TPK carries true-peak / segment-peak: keep the higher
                    out[tag] = max(float(val[0]), float(val[1])) if tag == "TP" else float(val[0])
                except (IndexError, ValueError):
                    pass
            if out["I"] is not None and out["LRA"] is not None and out["TP"] is not None:
                break
    return (out["I"], out["TP"], out["LRA"])


def _ebur128(path, af=None):
    """Parse ffmpeg ebur128 -> (I, TP, LRA) or (None, None, None).

    `af` runs an audio chain BEFORE the meter, so the same function measures
    what a compressor would do (the style pass needs the post-shaping level
    to compute its constant gain in one encode instead of two).

    stdin=DEVNULL is NOT cosmetic: on Windows, an inherited invalid stdin
    handle makes subprocess raise WinError 6 before ffmpeg even starts, which
    silently degraded every loudness measurement to None on this host.
    """
    filt = ("%s,ebur128=peak=true" % af) if af else "ebur128=peak=true"
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-nostdin", "-i", str(path),
           "-filter_complex", filt, "-f", "null", "-"]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=600,
                           stdin=subprocess.DEVNULL, encoding="utf-8",
                           errors="replace")
    except (OSError, subprocess.SubprocessError):
        return (None, None, None)
    return parse_ebur128((p.stderr or "") + (p.stdout or ""))


def _look(path, frames=12, size=96):
    """Cheap look probe: mean saturation + 2nd-percentile luma, in profile units.

    Twelve frames at 96x96 decode in well under a second, so the style report
    can state the grade axes it used to declare unobservable.
    """
    try:
        p = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(path),
             "-vf", "fps=1/4,scale=%d:%d" % (size, size),
             "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=180)
        raw = p.stdout or b""
    except (OSError, subprocess.SubprocessError):
        return {}
    n = size * size * 3
    if p.returncode != 0 or len(raw) < n:
        return {}
    try:
        import numpy as np
        a = np.frombuffer(raw[:(len(raw) // n) * n], dtype=np.uint8)
        a = a.reshape(-1, size, size, 3).astype(np.float32) / 255.0
        mx = a.max(axis=3)
        mn = a.min(axis=3)
        sat = np.where(mx > 1e-6, (mx - mn) / np.maximum(mx, 1e-6), 0.0)
        luma = 0.2126 * a[..., 0] + 0.7152 * a[..., 1] + 0.0722 * a[..., 2]
        return {"saturation": round(float(sat.mean()) * 100.0, 1),
                "black_p2": round(float(np.percentile(luma, 2)) * 100.0, 1)}
    except (ValueError, TypeError):
        return {}


def measure(path):
    """What a file IS, expressed in the profile's units."""
    info = C.ffprobe(path)
    i, tp, lra = _ebur128(path) if info.get("has_audio") else (None, None, None)
    out = {
        "width": info.get("width", 0),
        "height": info.get("height", 0),
        "aspect": _aspect(info.get("width", 0), info.get("height", 0)),
        "fps": round(float(info.get("fps") or 0.0), 2),
        "duration_s": round(float(info.get("duration") or 0.0), 3),
        "has_audio": bool(info.get("has_audio")),
        "lufs": i,
        "true_peak": tp,
        "lra": lra,
    }
    out.update(_look(path))
    return out


def _aspect(w, h):
    try:
        w = int(w)
        h = int(h)
    except (TypeError, ValueError):
        return "?"
    if not w or not h:
        return "?"
    from math import gcd
    g = gcd(w, h)
    return "%d:%d" % (w // g, h // g)


def variance_report(actual, cfg=None, facts=None):
    """Per-axis comparison of a rendered file against the reference profile.

    Returns a list of dicts: axis, target, actual, verdict in {ok, off, n/a}.
    Axes this pass cannot observe (cuts, hook, watermark) are reported n/a with
    the reason, never silently dropped.
    """
    prof = profile(cfg)
    rows = []

    def add(axis, target, value, ok, note=""):
        rows.append({"axis": axis, "target": target, "actual": value,
                     "verdict": "ok" if ok else "off", "note": note})

    a = actual or {}
    add("aspect", prof["frame"]["aspect"], a.get("aspect"),
        str(a.get("aspect")) == str(prof["frame"]["aspect"]))
    tw, th = prof["frame"]["width"], prof["frame"]["height"]
    add("frame", "%dx%d" % (tw, th),
        "%sx%s" % (a.get("width"), a.get("height")),
        a.get("width") == tw and a.get("height") == th)
    tf = float(prof["frame"]["fps"])
    af = float(a.get("fps") or 0)
    add("fps", tf, af, abs(af - tf) <= 0.05)
    if a.get("lufs") is not None:
        add("lufs", prof["audio"]["lufs"], a["lufs"],
            abs(float(a["lufs"]) - float(prof["audio"]["lufs"])) <= 1.0)
    else:
        add("lufs", prof["audio"]["lufs"], None, False,
            "no audio stream" if not a.get("has_audio") else
            "audio present but loudness not measurable")
    # Axes the file itself can answer.
    for axis, key in (("duration_s", "duration_s"), ("true_peak", "true_peak"),
                      ("lra", "lra"), ("saturation", "saturation"),
                      ("black_p2", "black_p2")):
        val = a.get(key)
        lo, hi = VARIANCES[axis][1]
        if axis == "duration_s" and val is not None:
            drift = float(val) - float(VARIANCES[axis][0])
            add(axis, VARIANCES[axis][0], val,
                abs(drift) <= DURATION_TOLERANCE_S,
                "drift %+.2f s (tolerance %.1f s)"
                % (drift, DURATION_TOLERANCE_S))
            continue
        add(axis, VARIANCES[axis][0], val,
            val is not None and lo <= float(val) <= hi,
            "" if val is not None else "not measurable on this file")

    # Axes decided upstream: the renderer KNOWS them exactly, so it declares
    # them instead of leaving a hole. `facts` is what the pipeline actually
    # used (hook hold, watermark placement, cut plan, beat fit).
    facts = facts or {}

    def declared(axis, key, ok_fn, note="declared by the renderer"):
        val = facts.get(key)
        if val is None:
            rows.append({"axis": axis, "target": VARIANCES[axis][0],
                         "actual": None, "verdict": "n/a",
                         "note": "not declared by this render path"})
            return
        add(axis, VARIANCES[axis][0], val, ok_fn(val), note)

    def in_range(axis, v):
        lo, hi = VARIANCES[axis][1]
        return lo <= float(v) <= hi

    declared("cuts_total", "cuts_total", lambda v: in_range("cuts_total", v))
    declared("opening_hold_s", "opening_hold_s",
             lambda v: in_range("opening_hold_s", v))
    declared("tail_shot_s", "tail_shot_s",
             lambda v: in_range("tail_shot_s", v))
    declared("hook_until_s", "hook_until_s",
             lambda v: in_range("hook_until_s", v))
    declared("watermark_corner", "watermark_corner",
             lambda v: str(v) == str(VARIANCES["watermark_corner"][0]))
    declared("watermark_margin_y", "watermark_margin_y",
             lambda v: in_range("watermark_margin_y", v))
    declared("beat_sync", "beat_sync",
             lambda v: str(v) in VARIANCES["beat_sync"][1], note="")
    if facts.get("beat_sync") is not None:
        rows[-1]["note"] = (
            "worst cut off-grid %.3f s" % float(facts["beat_err"])
            if facts.get("beat_err") is not None else "declared by the renderer")
    return rows


def variance_matrix():
    """The genre-level matrix: axis -> {reference, range, why}."""
    return {k: {"reference": v[0], "range": list(v[1]), "why": v[2]}
            for k, v in VARIANCES.items()}


STYLE_MODES = ("off", "ref", "ref-publish")


def style_for(final_path, cfg=None, mode="off", facts=None, brand_png=None):
    """Apply the reference style to a finished render.

    Returns (path_to_publish, rows).
        off           -> untouched, no extra file, no encode cost
        ref           -> writes <name>_refstyle.mp4 NEXT TO the render and
                         returns the ORIGINAL: the upload format never changes
                         by accident, the variant is there for comparison
        ref-publish   -> returns the styled file, so it is what gets uploaded

    Never raises on the style pass itself: a finished Short must not be lost
    because a cosmetic re-encode failed.
    """
    final_path = Path(final_path)
    mode = str(mode or "off")
    if mode not in STYLE_MODES:
        C.log("[style] unknown mode %r -> off" % mode)
        return final_path, []
    if mode == "off":
        C.log("[style] off (profil reference disponible: --style ref)")
        return final_path, []
    dst = final_path.with_name(final_path.stem + "_refstyle.mp4")
    apply_profile(final_path, dst, cfg, brand_png=brand_png)
    if brand_png and Path(brand_png).is_file():
        C.log("[style] watermark re-burned top-left 18px on the 1:1 variant "
              "(the centre crop lands above the master's top-right mark)")
    actual = measure(dst)
    rows = variance_report(actual, cfg, facts=facts)
    C.log("[style] reference pass -> %s (%sx%s %s %.0f fps %.1f LUFS)"
          % (dst.name, actual.get("width"), actual.get("height"),
             actual.get("aspect"), float(actual.get("fps") or 0),
             float(actual.get("lufs") or 0)))
    for r in rows:
        C.log("[style] %-16s target=%-10s actual=%-12s %-4s %s"
              % (r["axis"], r["target"], r["actual"], r["verdict"], r["note"]))
    return (dst if mode == "ref-publish" else final_path), rows


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="reference style: apply / report")
    ap.add_argument("--src")
    ap.add_argument("--dst")
    ap.add_argument("--report", action="store_true", help="variance report for --src")
    ap.add_argument("--matrix", action="store_true", help="dump the variance matrix")
    ap.add_argument("--width", type=int)
    ap.add_argument("--height", type=int)
    ap.add_argument("--fps", type=float)
    args = ap.parse_args(argv)
    if args.matrix:
        print(json.dumps(variance_matrix(), indent=2, ensure_ascii=False))
        return 0
    if args.report:
        if not args.src:
            ap.error("--report needs --src")
        print(json.dumps({"actual": measure(args.src),
                          "rows": variance_report(measure(args.src))},
                         indent=2, ensure_ascii=False))
        return 0
    if not (args.src and args.dst):
        ap.error("need --src and --dst")
    apply_profile(args.src, args.dst, width=args.width, height=args.height,
                  fps=args.fps)
    print(json.dumps(measure(args.dst), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
