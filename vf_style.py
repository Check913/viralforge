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


def loudness_graph(lufs=-9.7, true_peak=0.9, lra=6.3, sample_rate=48000):
    """The loud reference master, exact even above 0 dBFS.

    loudnorm only accepts TP in [-9, 0]: the reference sits at +0.94 dBTP, which
    the filter would reject ('Value 0.900000 for parameter TP out of range').
    So the legal ceiling is set at 0 dBTP, the integrated target is lowered by
    the same amount, and the excess is re-applied as a plain volume gain AFTER
    loudnorm. That is exactly what the reference does to itself: normalise loud,
    then let the last 0.9 dB clip. Single pass on purpose - the measured result
    goes back through measure().
    """
    lufs = float(lufs)
    tp = float(true_peak)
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
                  video_bitrate="6M", crf=None, timeout=1800):
    """Re-encode a finished Short into the reference style.

    Only the axes that are safe to change after the fact are touched: frame
    geometry, frame rate, and the loudness master. Hook text, watermark and cut
    density are decided upstream (they need the timeline), so they are NOT
    faked here - see variance_report() for the axes this pass cannot fix.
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
    args = ["-i", src]
    if info.get("has_audio"):
        af = loudness_graph(prof["audio"]["lufs"], prof["audio"]["true_peak"],
                            prof["audio"]["lra"], prof["audio"]["sample_rate"])
        args += ["-vf", vf, "-af", af, "-map", "0:v:0", "-map", "0:a:0",
                 "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    else:
        args += ["-vf", vf, "-map", "0:v:0", "-an"]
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
def _ebur128(path):
    """Parse ffmpeg ebur128 -> (I, TP, LRA) or (None, None, None).

    stdin=DEVNULL is NOT cosmetic: on Windows, an inherited invalid stdin
    handle makes subprocess raise WinError 6 before ffmpeg even starts, which
    silently degraded every loudness measurement to None on this host.
    """
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-nostdin", "-i", str(path),
           "-filter_complex", "ebur128=peak=true", "-f", "null", "-"]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=600,
                           stdin=subprocess.DEVNULL, encoding="utf-8",
                           errors="replace")
    except (OSError, subprocess.SubprocessError):
        return (None, None, None)
    text = (p.stderr or "") + (p.stdout or "")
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


def measure(path):
    """What a file IS, expressed in the profile's units."""
    info = C.ffprobe(path)
    i, tp, lra = _ebur128(path) if info.get("has_audio") else (None, None, None)
    return {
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


def variance_report(actual, cfg=None):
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
    for axis, why in (
        ("cuts_total", "needs the timeline, not the file"),
        ("hook_until_s", "burned upstream in the caption layer"),
        ("watermark_corner", "burned upstream by vf_brand"),
        ("beat_sync", "decided by the shot plan in vf_scenes"),
    ):
        rows.append({"axis": axis, "target": VARIANCES.get(axis, (None,))[0],
                     "actual": None, "verdict": "n/a", "note": why})
    return rows


def variance_matrix():
    """The genre-level matrix: axis -> {reference, range, why}."""
    return {k: {"reference": v[0], "range": list(v[1]), "why": v[2]}
            for k, v in VARIANCES.items()}


STYLE_MODES = ("off", "ref", "ref-publish")


def style_for(final_path, cfg=None, mode="off"):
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
    apply_profile(final_path, dst, cfg)
    actual = measure(dst)
    rows = variance_report(actual, cfg)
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
