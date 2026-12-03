"""vf_beats - beat-grid extraction + cut alignment for MONTAGE edits.

The reference shorts this engine imitates (MONTAGEM-style movie edits) cut
ON the music: verses float around the beat, the drop / outro sections are
locked to the grid (measured on the reference: outro cuts all within 90 ms
of the grid, mid sections at the half-beat). This module provides:

  - decode_mono / envelope / onset_flux / pick_peaks : fine audio DSP
    (50 Hz envelope, adaptive peak picking) - 10x finer than vf_scenes'
    0.5 s-hop energy, which cannot see beats at all;
  - tempo_and_phase : autocorrelation tempo + folded phase histogram
    -> an absolute beat grid for the track;
  - choose_offset : where to start the track in the timeline so the montage
    cuts land on beats;
  - snap_boundaries : move the montage cut boundaries onto the grid
    (beats + half-beat nodes) without breaking shot order/min length.

Everything is deterministic (no LLM) and never raises: a failed analysis
returns an empty grid and the renderer falls back to free-running cuts.
"""
import subprocess

import numpy as np

import vf_common as C

SR = 16000          # decode rate for all beat DSP
HOP_S = 0.02        # 50 Hz envelope
WIN_S = 0.06        # RMS window


def decode_mono(path, max_seconds=None, sr=SR, offset=0.0):
    """Full-band mono float signal via ffmpeg pipe. Never raises.

    offset > 0 starts the decode AT `offset` seconds (-ss before -i, fast
    seek) so full-movie spans decode only their own window, never the whole
    2-hour file.
    """
    try:
        pre = ["-ss", "%.3f" % float(offset)] if offset else []
        args = ["ffmpeg", "-v", "error", "-i", str(path), "-vn",
                "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
        if max_seconds:
            args = ["ffmpeg", "-v", "error"] + pre + \
                ["-t", str(max_seconds), "-i", str(path), "-vn",
                 "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
        elif offset:
            args = ["ffmpeg", "-v", "error"] + pre + \
                ["-i", str(path), "-vn", "-ac", "1", "-ar", str(sr),
                 "-f", "s16le", "-"]
        p = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL)
        raw = p.stdout or b""
        n = len(raw) // 2
        if n < sr // 2:                      # < 0.5 s of audio
            return np.zeros(0)
        return np.frombuffer(raw[: n * 2], dtype=np.int16).astype(
            np.float32) / 32768.0
    except Exception as exc:  # noqa: BLE001
        C.log("[beats] decode failed: %s" % str(exc)[:120])
        return np.zeros(0)


def envelope(x, sr=SR, hop_s=HOP_S, win_s=WIN_S):
    """RMS envelope at `hop_s` resolution. Returns (rms, hop_seconds)."""
    w = max(1, int(win_s * sr))
    h = max(1, int(hop_s * sr))
    n = (len(x) - w) // h + 1
    if n <= 0:
        return np.zeros(0), hop_s
    idx = np.arange(w)[None, :] + h * np.arange(n)[:, None]
    frames = x[idx]
    return np.sqrt(np.mean(frames * frames, axis=1)), hop_s


def onset_flux(rms):
    """Positive spectral-flux-style rise energy, normalized 0..1."""
    if len(rms) < 8:
        return np.zeros(0)
    past = np.concatenate([[rms[0]], rms[:-1]])
    base = np.convolve(past, np.ones(5) / 5.0, mode="same")
    flux = np.maximum(0.0, rms - base)
    m = float(np.max(flux))
    return flux / (m + 1e-9)


def pick_peaks(flux, hop_s, min_gap=0.24, k=1.4):
    """Adaptive-threshold peak picking. Returns [(time, strength)] sorted."""
    if not len(flux):
        return []
    thr = float(np.mean(flux) + k * np.std(flux))
    cand = [(i, float(flux[i])) for i in range(1, len(flux) - 1)
            if flux[i] >= thr and flux[i] >= flux[i - 1]
            and flux[i] >= flux[i + 1]]
    out = []
    for i, v in cand:
        t = i * hop_s
        if out and t - out[-1][0] < min_gap:
            if v > out[-1][1]:
                out[-1] = (t, v)
        else:
            out.append((t, v))
    return out


def tempo_and_phase(times, lo=0.30, hi=0.90):
    """Tempo lag via autocorrelation of the onset impulse train, phase via
    folded histogram. Returns (lag_seconds | None, phase_seconds)."""
    if len(times) < 6:
        return None, 0.0
    tmax = times[-1]
    bins = np.zeros(int(tmax / 0.01) + 2)
    for t in times:
        bins[int(t / 0.01)] += 1.0
    best_lag, best_score = None, -1.0
    for lag in np.arange(lo, hi, 0.005):
        L = int(lag / 0.01)
        if L >= len(bins) - 1:
            break
        score = float(np.dot(bins[:-L], bins[L:]))
        if score > best_score:
            best_score, best_lag = score, float(lag)
    if best_lag is None:
        return None, 0.0
    phases = np.mod(np.array(times), best_lag)
    hist, edges = np.histogram(phases, bins=int(best_lag / 0.02) + 1,
                               range=(0, best_lag))
    return best_lag, float(edges[int(np.argmax(hist))])


def analyze_track(path, max_seconds=90.0):
    """Beat grid of a music file. Returns dict(bpm, lag, phase, beats, dur).

    beats = absolute times (track time) of every grid node (beats only).
    """
    x = decode_mono(path, max_seconds=max_seconds)
    if not len(x):
        C.log("[beats] no audio decoded from %s" % path)
        return {"bpm": 0.0, "lag": None, "phase": 0.0, "beats": [],
                "dur": 0.0}
    dur = len(x) / SR
    rms, hop = envelope(x)
    times = [t for t, _ in pick_peaks(onset_flux(rms), hop, min_gap=0.22)]
    lag, phase = tempo_and_phase(times)
    if not lag:
        C.log("[beats] no stable tempo (%d onsets) -> free-running grid"
              % len(times))
        return {"bpm": 0.0, "lag": None, "phase": 0.0, "beats": [],
                "dur": dur, "onsets": times}
    beats, t = [], phase
    while t < dur + lag:
        if t >= 0.0:
            beats.append(round(t, 3))
        t += lag
    bpm = 60.0 / lag
    C.log("[beats] %s: %.1f BPM (%.3fs), %d grid beats, %d onsets"
          % (str(path)[-28:], bpm, lag, len(beats), len(times)))
    return {"bpm": bpm, "lag": lag, "phase": phase, "beats": beats,
            "dur": dur, "onsets": times}


def _nearest_dist(t, sorted_arr):
    if not len(sorted_arr):
        return None
    i = int(np.searchsorted(sorted_arr, t))
    best = None
    for j in (i - 1, i, i + 1):
        if 0 <= j < len(sorted_arr):
            d = abs(t - sorted_arr[j])
            if best is None or d < best:
                best = d
    return best


def choose_offset(beats, cut_times, search=2.5, step=0.05):
    """Track position `o` where the music should start so that timeline cuts
    (cut_times, seconds) land on grid beats: timeline t plays track t + o.
    Returns (offset, mean_error) - offset 0.0 when no grid."""
    if not beats or not cut_times:
        return 0.0, None
    b = np.array(sorted(beats))
    best_o, best_err = 0.0, None
    for o in np.arange(0.0, search, step):
        errs = []
        for t in cut_times:
            d = _nearest_dist(t + o, b)
            if d is not None:
                errs.append(d)
        if errs:
            err = float(np.mean(errs))
            if best_err is None or err < best_err:
                best_err, best_o = err, float(o)
    return best_o, best_err


def snap_boundaries(bounds, lag, tolerance=0.13, min_shot=0.38):
    """Snap montage boundary times onto grid nodes (beats + half-beats).

    bounds[0] must stay 0 (video start); the LAST boundary is the end of the
    montage (card start) - snapping it lands the card on a beat too.
    Returns (snapped_bounds, n_moved). Monotonicity and min shot length are
    enforced AFTER snapping (a node that would invert order is skipped).
    """
    if not lag or len(bounds) < 3:
        return list(bounds), 0
    half = lag / 2.0
    tmax = bounds[-1] + lag
    nodes = []
    t = 0.0
    while t <= tmax + lag:
        nodes.append(t)
        nodes.append(t + half)          # interleaved beat/offbeat grid
        t += lag
    nodes = sorted(nodes)
    out = [0.0]
    moved = 0
    for b in bounds[1:]:
        i = int(np.searchsorted(nodes, b))
        cand = [nodes[j] for j in (i - 1, i, i + 1) if 0 <= j < len(nodes)]
        if not cand:
            out.append(b)
            continue
        nb = min(cand, key=lambda x: abs(x - b))
        if abs(nb - b) <= tolerance and nb > out[-1] + min_shot:
            if abs(nb - b) > 0.005:
                moved += 1
            out.append(round(nb, 3))
        else:
            out.append(b)
    return out, moved
