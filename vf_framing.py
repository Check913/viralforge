"""vf_framing - attention-guided 9:16 crop placement (smart reframe).

Research pass (2026-10, ai-video-reframing / smart-crop literature): the pro
way to go 16:9 -> 9:16 is a FULL-HEIGHT crop window moved horizontally onto
the subject, people first. A blind center crop is exactly what makes vertical
movie Shorts look amateur: faces drift to the frame edge or get cut in half.

Deterministic and dependency-light:
  - probe frames are decoded at 320x180 by ffmpeg (offset seek, ~0.2 s each);
  - OpenCV Haar faces when cv2 is importable (frontal + profile cascades ship
    inside the opencv wheel - no model download, works offline in CI);
  - fallback: per-column saliency energy of |frame - mean| (numpy only);
  - smart_x() returns the normalized x-center (0..1) the crop should aim at,
    or None when nothing usable was found (the caller then keeps 0.5).

The returned value is consumed as an ffmpeg crop x expression
``x='trunc((iw-W9)*CX/2)*2'`` which can never leave the frame bounds.
"""
import subprocess

import numpy as np

import vf_common as C

_PW, _PH = 320, 180          # probe frame size (positions only, not pixels)
_SQ = "scale='trunc(iw*sar/2)*2':'ih'"   # square-pixel normalize for probing


def _decode_frame(path, t):
    """One frame near t as an (H, W, 3) uint8 array, or None. Never raises."""
    try:
        p = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", "%.3f" % float(t), "-i", str(path),
             "-frames:v", "1",
             "-vf", _SQ + ",scale=%d:%d" % (_PW, _PH),
             "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
            capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        raw = p.stdout or b""
        if len(raw) < _PW * _PH * 3:
            return None
        return np.frombuffer(raw[: _PW * _PH * 3],
                             dtype=np.uint8).reshape(_PH, _PW, 3)
    except Exception:  # noqa: BLE001
        return None


def _face_centers(frame):
    """Weighted normalized x-centers of faces in one frame (Haar cascades).

    Returns a list of (cx 0..1, weight) - empty when cv2 is unavailable or
    nothing is detected. Weight grows with face area (sqrt), so a close-up
    dominates a distant extra - like the viewer's eye does.
    """
    try:
        import cv2
    except Exception:  # noqa: BLE001
        return []
    out = []
    try:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.equalizeHist(gray)
        base = str(cv2.data.haarcascades)
        for name in ("haarcascade_frontalface_default.xml",
                     "haarcascade_profileface.xml"):
            try:
                clf = cv2.CascadeClassifier(base + name)
            except Exception:  # noqa: BLE001
                continue
            for (x, y, w, h) in clf.detectMultiScale(
                    gray, scaleFactor=1.08, minNeighbors=5,
                    minSize=(24, 24)) or []:
                out.append(((x + w / 2.0) / _PW, float(np.sqrt(max(w * h, 1)))))
    except Exception:  # noqa: BLE001
        return []
    return out


def _saliency_x(frames):
    """Per-column |frame - mean| saliency centroid over the probe frames."""
    acc = None
    for f in frames:
        g = f.astype(np.float32).mean(axis=2)
        d = np.abs(g - float(g.mean()))
        col = d.mean(axis=0)
        acc = col if acc is None else acc + col
    if acc is None:
        return None
    acc /= max(1, len(frames))
    k = np.ones(31) / 31.0
    sm = np.convolve(acc, k, mode="same")
    tot = float(sm.sum())
    if tot <= 1e-9:
        return None
    centroid = float(np.dot(np.arange(len(sm)), sm) / tot) / len(sm)
    peak = float(np.argmax(sm)) / len(sm)
    return 0.5 * (centroid + peak)


def smart_x(src, t_start, t_end=None, n=2, clamp=(0.10, 0.90)):
    """Normalized x-center (0..1) a 9:16 crop should aim at, or None.

    Faces dominate when detected (weighted mean of their centers across the
    probe frames); otherwise a saliency centroid decides. The result is
    clamped away from the extreme edges so a subject-hugging crop still keeps
    breathing room inside the frame.
    """
    try:
        span = max(0.0, float(t_end or 0.0) - float(t_start or 0.0))
        n = max(1, int(n))
        if span > 0.5:
            times = [float(t_start) + span * (0.15 + 0.7 * i / max(1, n - 1))
                     for i in range(n)]
        else:
            times = [float(t_start) + 0.3]
        frames = [f for f in (_decode_frame(src, t) for t in times)
                  if f is not None]
        if not frames:
            return None
        centers = []
        for f in frames:
            centers += _face_centers(f)
        if centers:
            wsum = sum(w for _c, w in centers) or 1.0
            cx = sum(c * w for c, w in centers) / wsum
        else:
            cx = _saliency_x(frames)
        if cx is None:
            return None
        C.log("[framing] smart_x @%.1fs -> %.2f (%d faces)"
              % (float(t_start), cx, len(centers)))
        return float(min(max(cx, clamp[0]), clamp[1]))
    except Exception as exc:  # noqa: BLE001
        C.log("[framing] smart_x failed (%s) -> center crop" % str(exc)[:120])
        return None
