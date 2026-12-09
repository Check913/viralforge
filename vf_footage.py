"""ViralForge v5 - REAL-FOOTAGE VERIFIER (fail-closed).

The #1 production defect (user report + data/last_production.json): the
movie pipeline downloaded FAKE "full movie" uploads (AI-generated image
slideshows dressed up as films, e.g. "Resident Evil (2026) ... | Narrative
Motion Studio"). Every downstream gate passed - burned-overlay scan, ASR,
scene scoring - and the published Short was literally a sequence of STILL
IMAGES. Zero motion = zero retention.

This module is the structural fix: it measures how much the picture actually
MOVES across the file and FAILS CLOSED on anything that behaves like a
slideshow / AI-image reel / static placeholder:

 1. Two independent frame-pair families are sampled across the whole file
    (short-gap pairs ~0.35 s apart catch per-shot movement; long-gap pairs
    ~2.5 s apart catch scene changes and hard cuts);
 2. Motion energy = mean absolute grayscale difference (0-255 scale) on
    downscaled frames (160x90) - the same cheap decode pattern as
    vf_framing (one ffmpeg seek per frame, rawvideo, no full decode);
 3. Verdict thresholds live in [movies] (viralforge.toml), so calibration
    never requires a code change;
 4. Any probe failure is a REJECTION (fail-closed), exactly like the
    burned-overlay contract.

A real filmed movie always shows: frame-to-frame micro-movement (grain,
hand jitter, camera drift), scene cuts every few seconds, and long-gap
pairs that differ. A slideshow shows: near-zero short-gap motion, near-zero
cut spikes, and long-gap pairs that are identical copies. These signatures
do not overlap - measured on generated fixtures (see tests in the repo
history: slideshow fixture static_long_ratio=1.0 vs real testsrc2 motion).
"""
import subprocess

import numpy as np

try:
    import vf_common as C
except Exception:  # pragma: no cover - vf_common always exists in the repo
    C = None

# Decode target (matches vf_framing's cheap pattern, smaller grid is enough
# for a motion decision).
_PW, _PH = 160, 90


def _decode_gray(path, t):
    """One frame at absolute time t as (H, W) float32 gray, or None."""
    try:
        p = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", "%.3f" % float(t), "-i", str(path),
             "-frames:v", "1",
             "-vf", "scale=%d:%d" % (_PW, _PH),
             "-f", "rawvideo", "-pix_fmt", "gray", "-"],
            capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        raw = p.stdout or b""
        if len(raw) < _PW * _PH:
            return None
        return np.frombuffer(raw[: _PW * _PH], dtype=np.uint8).astype(
            np.float32).reshape(_PH, _PW)
    except Exception:  # noqa: BLE001
        return None


def _pair_motion(path, t, gap):
    """Mean absolute gray difference between t and t+gap (0-255)."""
    a = _decode_gray(path, t)
    b = _decode_gray(path, t + gap)
    if a is None or b is None:
        return None
    return float(np.mean(np.abs(a - b)))


def _thresholds(cfg):
    mv = (cfg or {}).get("movies") or {}
    return {
        "gap_short": float(mv.get("footage_gap_short", 0.35)),
        "gap_long": float(mv.get("footage_gap_long", 2.5)),
        "n_short": int(mv.get("footage_pairs", 16)),
        "n_long": int(mv.get("footage_pairs_long", 10)),
        "static_thr": float(mv.get("footage_static_thr", 0.8)),
        "alive_thr": float(mv.get("footage_alive_thr", 2.6)),
        "cut_thr": float(mv.get("footage_cut_thr", 12.0)),
        "max_static_ratio": float(mv.get("footage_max_static_ratio", 0.72)),
        "min_alive_ratio": float(mv.get("footage_min_alive_ratio", 0.15)),
        "min_mean_motion": float(mv.get("footage_min_mean_motion", 0.9)),
        "cut_suspect_motion": float(mv.get("footage_cut_suspect_motion", 2.2)),
        "min_cut_spike_ratio": float(mv.get("footage_min_cut_spike_ratio", 0.03)),
    }


def verify_footage(path, cfg=None, long_form=True):
    """Real-motion verdict for a downloaded source.

    Returns {"ok": bool, "reason": str, "metrics": {...}}. Fail-closed:
    every probe anomaly (too few decodable frames, unknown duration,
    sub-threshold motion) rejects the source. `long_form=True` enables the
    hard-cut richness check - valid only for full films (a single-scene
    official clip may legitimately contain no cuts).
    """
    th = _thresholds(cfg)
    dur = 0.0
    try:
        dur = float((C.ffprobe(str(path)) or {}).get("duration") or 0.0)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False,
                "reason": "footage probe failed (%s)" % str(exc)[:120],
                "metrics": {}}
    if dur < 60.0:
        return {"ok": False, "reason": "footage: unreadable duration (%.0fs)"
                % dur, "metrics": {}}

    # Skip head/tail 3% (studio logos, black fades).
    lo, hi = dur * 0.03, dur * 0.97
    span = max(1.0, hi - lo)
    ms, ml = [], []
    for i in range(th["n_short"]):
        t = lo + span * (i + 0.5) / th["n_short"]
        m = _pair_motion(path, t, th["gap_short"])
        if m is not None:
            ms.append(m)
    for i in range(th["n_long"]):
        t = lo + span * (i + 0.5) / th["n_long"]
        m = _pair_motion(path, t, th["gap_long"])
        if m is not None:
            ml.append(m)

    metrics = {
        "n_short": len(ms), "n_long": len(ml),
        "mean_motion_short": round(float(np.mean(ms)), 3) if ms else 0.0,
        "mean_motion_long": round(float(np.mean(ml)), 3) if ml else 0.0,
        "static_short_ratio": round(
            float(np.mean([1.0 if m < th["static_thr"] else 0.0 for m in ms]))
            if ms else 1.0, 3),
        "static_long_ratio": round(
            float(np.mean([1.0 if m < th["static_thr"] else 0.0 for m in ml]))
            if ml else 1.0, 3),
        "alive_long_ratio": round(
            float(np.mean([1.0 if m >= th["alive_thr"] else 0.0 for m in ml]))
            if ml else 0.0, 3),
        "cut_spike_ratio": round(
            float(np.mean([1.0 if m >= th["cut_thr"] else 0.0
                           for m in (ms + ml)]))
            if (ms or ml) else 0.0, 3),
    }

    if len(ml) < 8 or len(ms) < 8:
        metrics["verdict"] = "not analyzable"
        return {"ok": False, "reason": "footage: too few decodable probe "
                "frames (%d/%d)" % (len(ms), len(ml)), "metrics": metrics}

    checks = [
        (metrics["static_long_ratio"] <= th["max_static_ratio"],
         "static_long_ratio=%.2f > %.2f (slideshow signature)"
         % (metrics["static_long_ratio"], th["max_static_ratio"])),
        (metrics["alive_long_ratio"] >= th["min_alive_ratio"],
         "alive_long_ratio=%.2f < %.2f (no moving content)"
         % (metrics["alive_long_ratio"], th["min_alive_ratio"])),
        (metrics["mean_motion_long"] >= th["min_mean_motion"],
         "mean_motion_long=%.2f < %.2f (frozen picture)"
         % (metrics["mean_motion_long"], th["min_mean_motion"])),
    ]
    if long_form:
        # A real 40-min+ film edit contains hard cuts everywhere; a fake
        # upload built from stills (even with a slow Ken-Burns zoom) shows
        # none. Only applied in long_form: a single-scene official clip
        # may legitimately be cut-free.
        checks.append((
            not (metrics["cut_spike_ratio"] < th["min_cut_spike_ratio"]
                 and metrics["mean_motion_long"] < th["cut_suspect_motion"]),
            "cut_spike_ratio=%.2f < %.2f with mean_motion_long=%.2f < %.2f "
            "(no film editing signature)"
            % (metrics["cut_spike_ratio"], th["min_cut_spike_ratio"],
               metrics["mean_motion_long"], th["cut_suspect_motion"])))

    failed = [why for ok, why in checks if not ok]
    if failed:
        return {"ok": False, "reason": "REJECTED as slideshow/fake footage: "
                + " | ".join(failed), "metrics": metrics}
    return {"ok": True, "reason": "real footage", "metrics": metrics}
