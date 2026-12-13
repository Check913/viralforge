# -*- coding: utf-8 -*-
"""ViralForge v4 - SCENE ENGINE: find THE most striking part of a movie source.

User directive: the bot must take the BEST trending US movie and build the
edit on ITS most striking part - the scene that made the movie trend - "a
tout prix", never the same part twice (the same movie may return with a NEW
striking part).

How a striking part is measured (evidence-based, all local, no API cost):
  - AUDIO ENERGY  - mean/peak RMS of the window (roars, explosions, shouts,
    music stings). Peaks carry the "hype" moments that edit audiences replay.
  - DYNAMICS      - energy variance inside the window (dead-flat windows are
    boring talk; a storm of rises is an action beat).
  - CUT DENSITY   - visual scene-change rate (frame-diff spikes): viral edits
    live on visual motion (the research pass on 1-30M-view Shorts confirmed
    cut/zoom-heavy pacing).
  - DIALOGUE      - words/second + question/exclamation density: the punchline
    moments ("I am inevitable") are what clips audiences quote.
  - HEAD STATIC   - studio logos / black frames / long establishing shots at
    the window head are penalized (the Short must open ON the moment).

The engine returns RANKED candidate windows with reasons + cut points (energy
onsets inside the window, used by the cinematic renderer for zoom-punch pops),
and enforces the ANTI-REUSE memory: data/used_scenes.json keeps every published
window per movie; a candidate overlapping ANY used window of the same movie
(+/- 5 s margin) is skipped. Same movie = OK; same scene = never.

Optional LLM ARBITER (when GEMINI/OPENAI/OLLAMA is available): the top
shortlisted windows' dialogue + measured signals are re-ranked by the LLM for
"most shocking/epic/meme-able to a US audience" - heuristics stay the
fallback, so the pipeline never blocks on the LLM.
"""
import json
import re
import time
from pathlib import Path

import vf_common as C

USED_FILE = "data/used_scenes.json"
_MARGIN = 5.0          # seconds around a used window that are also burned
_SHORTLIST_LLM = 5     # windows re-ranked by the LLM arbiter


def _root():
    import vf_config
    return vf_config.ROOT


def _movie_key(title):
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


# ------------------------------------------------------------------ memory --

def load_used(root=None):
    root = Path(root) if root else _root()
    try:
        return json.loads((root / USED_FILE).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"movies": {}}


def mark_used(movie_title, start, end, video_id="", root=None):
    """Remember a published striking window - it can NEVER be used again."""
    root = Path(root) if root else _root()
    data = load_used(root)
    movies = data.setdefault("movies", {})
    key = _movie_key(movie_title)
    lst = movies.setdefault(key, [])
    lst.append({"start": round(float(start), 2), "end": round(float(end), 2),
                "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "video": str(video_id or "")})
    movies[key] = lst[-200:]
    path = root / USED_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    C.log("[scenes] remembered used scene %s [%.1f-%.1f]"
          % (movie_title[:40], start, end))
    return path


def _overlaps(a_start, a_end, b_start, b_end, margin=_MARGIN):
    return (a_start - margin) < b_end and (a_end + margin) > b_start


def is_used(movie_title, start, end, root=None):
    data = load_used(root)
    key = _movie_key(movie_title)
    for u in data.get("movies", {}).get(key, []):
        if _overlaps(float(start), float(end),
                     float(u.get("start", 0)), float(u.get("end", 0))):
            return True
    return False


# ------------------------------------------------------------------ signals --

def _rms_curve(pcm, sr, hop=0.5):
    import numpy as np
    n = int(sr * hop)
    if pcm is None or len(pcm) < n:
        return np.zeros(1, dtype="float32"), hop
    usable = (len(pcm) // n) * n
    blocks = pcm[:usable].reshape(-1, n)
    rms = np.sqrt((blocks ** 2).mean(axis=1))
    return rms.astype("float32"), hop


def audio_energy(path, max_seconds=None, offset=0.0):
    """Mono 16 kHz PCM -> per-0.5 s RMS curve (reuses the pipeline decoder).

    Full-movie mode decodes only its span (BE.decode_mono -ss/-t); the
    whole-file vf_sync decoder stays for clip sources.
    """
    import numpy as np
    if offset:
        import vf_beats as BE
        x = BE.decode_mono(str(path), max_seconds=max_seconds,
                           sr=int(getattr(vf_sync, "PCM_SR", 16000))
                           if "vf_sync" in globals() else 16000,
                           offset=offset)
        if not len(x):
            return np.zeros(1, dtype="float32"), 0.5
        return _rms_curve(x, int(getattr(vf_sync, "PCM_SR", 16000))
                          if "vf_sync" in globals() else 16000)
    try:
        import vf_sync
        raw = vf_sync.decode_pcm_mono(str(path))
    except Exception as exc:  # noqa: BLE001
        C.log("[scenes] audio decode failed (%s) - audio signals disabled"
              % str(exc)[:100])
        return np.zeros(1, dtype="float32"), 0.5
    sr = int(getattr(vf_sync, "PCM_SR", 16000))
    pcm = np.frombuffer(raw, dtype=np.int16).astype("float32") / 32768.0
    if max_seconds and len(pcm) > max_seconds * sr:
        pcm = pcm[:int(max_seconds * sr)]
    return _rms_curve(pcm, sr)


def frame_diff_curve(path, fps=2, max_seconds=1200, w=96, h=54, offset=0.0):
    """Downscaled grayscale decode -> per-sample frame-diff curve (cut energy).

    Capped to `max_seconds` and seekable to `offset` (-ss before -i): a
    full-movie scan must decode ONLY its scan spans, never a 2-hour file
    (the old no-`-t` decode would take ~10 min and blow the 420 s timeout).
    """
    import subprocess
    import numpy as np
    pre = ["-ss", "%.3f" % float(offset)] if offset else []
    cmd = ["ffmpeg", "-v", "error"] + pre + \
        ["-i", str(path), "-map", "0:v:0"]
    if max_seconds:
        cmd += ["-t", str(float(max_seconds))]
    cmd += ["-vf", "fps=%d,scale=%d:%d,format=gray" % (fps, w, h),
            "-f", "rawvideo", "pipe:1"]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=900,
                           stdin=subprocess.DEVNULL)
    except Exception as exc:  # noqa: BLE001
        C.log("[scenes] frame decode failed (%s)" % str(exc)[:100])
        return np.zeros(1, dtype="float32"), fps
    if p.returncode != 0 or not p.stdout:
        return np.zeros(1, dtype="float32"), fps
    arr = np.frombuffer(p.stdout, dtype=np.uint8)
    n = len(arr) // (w * h)
    if n < 2:
        return np.zeros(1, dtype="float32"), fps
    frames = arr[:n * w * h].reshape(n, h, w).astype("float32")
    d = np.sqrt(((frames[1:] - frames[:-1]) ** 2).mean(axis=(1, 2)))
    return d.astype("float32"), fps


def energy_onsets(rms, hop, min_gap=0.8):
    """Rising edges of the audio energy = action/dialogue hits (seconds)."""
    import numpy as np
    if len(rms) < 3:
        return []
    thr = float(np.mean(rms) + 1.2 * np.std(rms))
    if thr <= 0:
        return []
    onsets, last = [], -99.0
    for i in range(1, len(rms)):
        if rms[i] > thr and rms[i - 1] <= thr:
            t = i * hop
            if t - last >= min_gap:
                onsets.append(t)
                last = t
    return onsets


def _words_in(transcript, start, end):
    words = []
    for w in (transcript or {}).get("words", []):
        try:
            ws, we = float(w["start"]), float(w["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if we <= start or ws >= end:
            continue
        words.append(str(w.get("word") or w.get("w") or "").strip())
    return [w for w in words if w]


# ------------------------------------------------- buzz: scene polemique --
# v6 : la scene a monter est celle dont le PUBLIC PARLE (Reddit / commentaires
# YouTube), pas seulement la plus bruyante. Deux signaux complementaires :
#   - `phrases` : repliques citees dans les discussions, ancrees dans le
#     transcript Whisper -> timestamps exacts (vf_buzz.phrase_anchors) ;
#   - `moments` : zones du film dont parlent les fils (ending/opening/...).
# Une polemique sur la FIN ne se monte pas sur l'acte 1 : la zone pese donc
# dans le score, meme quand aucune replique n'a pu etre ancree.
_ZONE_SPAN = {"ending": (0.74, 1.01), "opening": (0.0, 0.17),
              "credits": (0.92, 1.01), "middle": (0.32, 0.68)}
_ANCHOR_BONUS = 26.0          # une replique citee EST le moment
_ZONE_BONUS = 13.0            # la zone du debat oriente le choix


def buzz_anchors(transcript, buzz):
    """Repliques du deep buzz -> ancres temporelles absolues (best-effort)."""
    quotes = (buzz or {}).get("quotes") or []
    if not quotes:
        return []
    try:
        import vf_buzz as B
        return B.phrase_anchors(transcript or {}, quotes)
    except Exception as exc:  # noqa: BLE001
        C.log("[scenes] buzz anchors KO: %s" % str(exc)[:120])
        return []


def _zone_bonus(t, dur, moments):
    """Bonus de zone : le debat porte sur la fin -> la fin est privilegiee."""
    if not moments or dur <= 0:
        return 0.0
    pos = max(0.0, min(1.0, float(t) / float(dur)))
    best = 0.0
    for zone, weight in moments.items():
        a, b = _ZONE_SPAN.get(zone, (0.0, 1.01))
        if a <= pos < b:
            best = max(best, _ZONE_BONUS * float(weight))
    return best


def _anchor_overlap(a, b, anchors, pad=6.0):
    """Meilleure ancre chevauchant [a, b] -> (bonus, phrase, ratio)."""
    best = (0.0, "", 0.0)
    for an in anchors:
        if an["end"] + pad < a or an["start"] - pad > b:
            continue
        val = _ANCHOR_BONUS * float(an.get("ratio") or 0.0)
        if val > best[0]:
            best = (val, an.get("phrase") or "", float(an.get("ratio") or 0.0))
    return best


# ------------------------------------------------------------------ scoring --

def score_windows(src, dur, transcript, cfg, window_len=45.0, max_windows=6,
                  movie_title="", spans=None, heatmap=None, phrases=None,
                  moments=None):
    """Ranked striking windows of the WHOLE source, best first.

    spans: optional [(a, b), ...] full-movie scan spans. When given, the
    audio/video curves are decoded ONLY there and re-indexed on one absolute
    timeline, and the window enumeration is restricted to inside each span -
    a 2-hour film is scored from ~25 min of decoded material, never the
    whole file.
    heatmap: optional yt-dlp Most-Replayed list ({start_time, end_time,
    value 0-1}) - the AUDIENCE'S OWN replay signal. Windows covering the
    rewound moments get a dominant bonus and extra peak-aligned candidates
    are enumerated so a peak can be CENTERED, not just crossed by the 4 s
    grid (audience truth beats a merely loud moment).
    """
    import numpy as np
    if dur < window_len + 10:
        C.log("[scenes] source too short (%.0fs) for a %.0fs window"
              % (dur, window_len))
        return [], []
    max_sec = float((cfg.get("movies") or {}).get("max_source_decode_s", 1500))
    span_list = [(float(a), float(b)) for a, b in (spans or [])
                 if float(b) - float(a) >= min(window_len, 60.0)]
    if span_list:
        # SPAN STITCH: decode just the spans, re-index on one absolute
        # timeline. Undecoded zones stay all-zero; windows there score 0.
        rms = diff = None
        hop = dfps = None
        rms_f = diff_f = None
        for a, b in span_list:
            r_seg, h_seg = audio_energy(src, max_seconds=(b - a), offset=a)
            d_seg, dp_seg = frame_diff_curve(src, max_seconds=(b - a),
                                             offset=a)
            if rms is None:
                hop, dfps = h_seg, dp_seg
                rms_f = np.zeros(int(dur / hop) + 2)
                diff_f = np.zeros(int(dur * dfps) + 2)
            i0 = int(a / hop)
            rms_f[i0:i0 + len(r_seg)] = r_seg[:max(0, len(rms_f) - i0)]
            j0 = int(a * dfps)
            diff_f[j0:j0 + len(d_seg)] = d_seg[:max(0, len(diff_f) - j0)]
            C.log("[scenes] span %.0f-%.0fs stitched (audio %d, video %d)"
                  % (a, b, len(r_seg), len(d_seg)))
        rms, diff, hop, dfps = rms_f, diff_f, hop, dfps
    else:
        rms, hop = audio_energy(src, max_seconds=max_sec)
        diff, dfps = frame_diff_curve(src)
    onsets = energy_onsets(rms, hop)
    step = float((cfg.get("movies") or {}).get("scan_step_s", 4.0))
    lo = max(8.0, 0.04 * dur)
    hi = dur - window_len - 2.0
    if hi <= lo:
        return [], []
    # stats on DECODED material only (stitched zero padding would flatten
    # the normalizers and distort every window otherwise)
    rnz = rms[rms > 0] if span_list else rms
    dnz = diff[diff > 0] if span_list else diff
    g_peak = float(np.percentile(rnz, 97)) if len(rnz) else 1.0
    g_peak = max(g_peak, 1e-6)
    d_mean = float(np.mean(dnz)) if len(dnz) else 0.0
    d_std = float(np.std(dnz)) if len(dnz) else 0.0
    d_thr = d_mean + 1.6 * d_std
    # span-aware enumeration: every window sits ENTIRELY inside one scan
    # span (its scoring slices exist; a window straddling a non-decoded gap
    # would read stitched zeros and lie about the film).
    rc = _replay_curve(dur, heatmap)
    # ANCRES DE REPLIQUES : une ligne citee sur Reddit/YouTube est localisee
    # dans le film via le transcript, puis une fenetre est placee pour
    # l'AMENER (38 % avant, comme les pics de replay).
    anchors = buzz_anchors(transcript, {"quotes": phrases or []})
    starts = []
    for sa, sb in (span_list or [(lo, hi)]):
        seg_hi = sb - window_len
        if seg_hi <= sa:
            continue
        starts += [sa + i * step for i in range(int((seg_hi - sa) / step) + 1)]
        if rc is not None:
            # PEAK-ALIGNED candidates: place a window so its head sits ~35 %
            # before each strong replay peak (peak lands mid-first-act, the
            # arc can breathe). Without this the fixed 4 s grid often only
            # CLIPS the peak instead of featuring it.
            seg_rc = rc[int(sa):int(sb) + 1]
            hi_v = max(seg_rc) if seg_rc else 0.0
            if hi_v >= 0.55:
                p = seg_rc.index(hi_v) + int(sa)
                st = min(max(p - window_len * 0.35, sa), seg_hi)
                starts.append(st)
                C.log("[scenes] heatmap peak %.0fs (%.2f) -> aligned window at "
                      "%.0fs" % (p, hi_v, st))
    for an in anchors:
        st = min(max(an["start"] - window_len * 0.38, 0.0),
                 max(0.0, dur - window_len))
        if span_list and not any(sa - 1 <= st <= sb - window_len + 1
                                for sa, sb in span_list):
            continue
        starts.append(st)
        C.log("[scenes] quote anchor %.0fs (%s) -> window at %.0fs"
              % (an["start"], an["phrase"][:48], st))
    cands = []
    for s in starts:
        e = s + window_len
        i0, i1 = int(s / hop), min(int(e / hop), len(rms))
        j0, j1 = int(s * dfps), min(int(e * dfps), len(diff))
        seg = rms[i0:i1] if i1 > i0 else np.zeros(1)
        dseg = diff[j0:j1] if j1 > j0 else np.zeros(1)
        energy = float(np.mean(seg)) / g_peak
        peak = float(np.percentile(seg, 95)) / g_peak if len(seg) else 0.0
        dyn = float(np.std(seg)) / g_peak
        cuts = float((dseg > d_thr).sum()) / max(1.0, window_len / 60.0)
        cuts_n = min(1.0, cuts / 10.0)
        words = _words_in(transcript, s, e)
        wps = len(words) / window_len
        speech = min(1.0, wps / 2.2)
        excl = sum(1 for w in words if w.rstrip(",.")[-1:] in "!?")
        replay = (sum(rc[int(s):int(e) + 1]) / max(1, int(e) - int(s) + 1)) \
            if rc is not None else 0.0
        score = 100.0 * (0.28 * energy + 0.18 * peak + 0.12 * dyn
                         + 0.22 * cuts_n + 0.20 * speech + 0.02 * min(2, excl)
                         + 0.30 * replay)
        # v6 BUZZ: ce dont le public parle pese PLUS que la simple energie
        abonus, aphrase, aratio = _anchor_overlap(s, e, anchors)
        zbonus = _zone_bonus(s + window_len / 2.0, dur, moments)
        score += abonus + zbonus
        # HEAD STATIC penalty: dead frames at the window head = logo/black/
        # establishing shot - the Short must open ON the moment, not on a logo.
        hseg = diff[j0:j0 + max(1, int(4.0 * dfps))] if j1 > j0 else np.zeros(1)
        haud = rms[i0:i0 + max(1, int(4.0 / hop))] if i1 > i0 else np.zeros(1)
        if (len(hseg) and float(np.max(hseg)) < max(0.02, 0.35 * d_mean)
                and len(haud) and float(np.max(haud)) < 0.25 * g_peak):
            score -= 12.0
            static = True
        else:
            static = False
        text = " ".join(words)[:600]
        # OPEN ON THE CUT: shift the window head (<=2 s) to the strongest
        # frame-change right ahead of it, so the Short opens on a real edit,
        # never on a random mid-shot frame. Scoring slices were taken at the
        # original position; a <=2 s shift moves the stats negligibly.
        if j1 > j0:
            lead = diff[j0:j0 + max(2, int(4.0 * dfps))]
            di = int(np.argmax(lead)) if len(lead) else 0
            if 0.05 < di / dfps <= 2.0:
                s = s + di / dfps
                e = s + window_len
        cands.append({
            "start": round(s, 2), "end": round(e, 2), "dur": round(window_len, 2),
            "score": round(score, 1),
            "signals": {"energy": round(energy, 3), "peak": round(peak, 3),
                        "dynamics": round(dyn, 3), "cuts_per_min": round(cuts, 1),
                        "words_per_sec": round(wps, 2), "exclamations": excl,
                        "replay": round(replay, 3)},
            "head_static": static, "text": text,
            "phrase": aphrase, "anchor": round(aratio, 3),
            "zone_bonus": round(zbonus, 1),
        })
    # dedup: windows overlapping a BETTER window by >60% are dropped
    cands.sort(key=lambda w: -w["score"])
    kept = []
    for w in cands:
        if all(max(0.0, min(w["end"], k["end"]) - max(w["start"], k["start"]))
               <= 0.6 * window_len for k in kept):
            kept.append(w)
    cands = kept
    # ANTI-REUSE: never propose a window the memory already published
    fresh = []
    for w in cands:
        if is_used(movie_title, w["start"], w["end"]):
            C.log("[scenes] skip used window %s [%.1f-%.1f]"
                  % (movie_title[:32], w["start"], w["end"]))
            continue
        fresh.append(w)
        if len(fresh) >= max_windows:
            break
    C.log("[scenes] %d candidate window(s) scored, %d fresh (movie=%r)"
          % (len(cands), len(fresh), movie_title[:40]))
    for i, w in enumerate(fresh[:4]):
        C.log("  scene #%d: %.0f-%.0fs score=%.1f %s | %s"
              % (i + 1, w["start"], w["end"], w["score"],
                 json.dumps(w["signals"]), (w["text"][:70] or "(no dialogue)")))
    return fresh, onsets


def pick_cut_points(window, onsets, n=5, min_gap=4.0):
    """Strongest energy onsets inside the window (absolute seconds).

    Used by the cinematic renderer as zoom-punch points (velocity-edit feel):
    evenly spread, never inside the first 2.5 s (hook card holds there) or the
    last 3 s (clean ending).
    """
    w0, w1 = float(window["start"]), float(window["end"])
    inside = [t for t in onsets if w0 + 2.5 <= t <= w1 - 3.0]
    # strength = height of the energy jump around the onset
    scored = []
    for i, t in enumerate(inside):
        scored.append((t, i))          # placement: onsets are already ordered
    chosen, last = [], -99.0
    for t, _i in scored:
        if t - last >= min_gap and len(chosen) < max(0, int(n)):
            chosen.append(round(t - w0, 2))
            last = t
    return chosen


def pick_outro_still_times(win, n=3):
    """n evenly spread moments INSIDE the kept scene (not head/tail).

    The outro cross-fades show real frames of THE SAME scene the Short just
    played - a visual recall of the film itself, never a stock card.
    """
    start, end = float(win["start"]), float(win["end"])
    dur = end - start
    lo, hi = start + dur * 0.25, end - dur * 0.15
    if hi <= lo:
        return [round(start + dur * 0.5, 2)]
    if int(n) <= 1:
        return [round((lo + hi) / 2.0, 2)]
    return [round(lo + (hi - lo) * k / (int(n) - 1), 2) for k in range(int(n))]



# ------------------------------------------------------------------ arbiter --

LLM_SCENE_PROMPT = """You are the scene director of a viral movie-edit channel (US audience, 2026).
A movie clip source was cut into candidate windows. Choose the order that puts
THE MOST SHOCKING/EPIC/MEME-ABLE window for a US Short audience first.

Signals per window: measured audio energy, cut density, dialogue snippet.
Judge like the audience: the moment people clip, quote and replay - the
twist, the roast, the brutal fight beat, the line that becomes a meme.
Grounded ONLY in the dialogue/signal text below - never invent a scene.

MOVIE: %s

CANDIDATE WINDOWS:
%s

Return strict JSON: {"order": [window indices, best first]} using ALL indices
exactly once."""


def rank_windows_llm(windows, movie_title):
    """Optional LLM re-rank of the shortlist (heuristic order stays on any
    failure). Returns the reordered list."""
    try:
        from vf_analyze import _llm_request, llm_available
        if not llm_available():
            return windows
        short = windows[:_SHORTLIST_LLM]
        block = "\n".join(
            "WINDOW %d: %.0f-%.0fs | signals=%s | dialogue: %s"
            % (i, w["start"], w["end"], json.dumps(w["signals"]),
               (w["text"][:300] or "(no dialogue)"))
            for i, w in enumerate(short))
        data = _llm_request(LLM_SCENE_PROMPT % (movie_title, block))
        order = [int(x) for x in (data.get("order") or [])]
        if sorted(order) != list(range(len(short))):
            C.log("[scenes] LLM arbiter returned invalid order - keeping heuristic")
            return windows
        reranked = [short[i] for i in order] + windows[_SHORTLIST_LLM:]
        C.log("[scenes] LLM arbiter re-ranked -> winner: window %.0f-%.0fs"
              % (reranked[0]["start"], reranked[0]["end"]))
        return reranked
    except Exception as exc:  # noqa: BLE001
        C.log("[scenes] LLM arbiter skipped (%s)" % str(exc)[:120])
        return windows


# ------------------------------------------------------------------ facade --

# ------------------------------------------------------------------ montage --
# MONTAGE MODE (pro overhaul, 2026-12 research pass on top-performing movie
# edits + review of run 46973847591): the professional structure is NOT a
# uniform arc - it is THE DIALOGUE EXTRACT FIRST. One fast hook beat, then a
# 2-shot CONTINUOUS scene extract carrying the memorable spoken line (word-
# timed subtitles burned on), then an accelerating build into slow-mo peaks,
# a black separator, and a RAPID-FIRE outro (cuts under 1 s, white flash per
# cut, beat-locked) ending on the character/title card. The reference
# analysis (output/ref_analysis.json) still drives the grade + grid lock.

# REFERENCE CUT RHYTHM (measured on the user's own reference short, 50.354 s,
# 22 shots, hard cuts only - output/ref_analysis cuts.json):
#   3.75 / 7.03 / 8.32 / 4.35 / 4.38 / 6.17 / 2.58 / 2.97 s  = 8 held scenes,
#   THEN 0.57-1.12 s rapid-fire on the last 10.8 s.
# 76 % of that short is HELD SCENES; only the ending is fast. The previous
# plan did the opposite (rapid cuts from t=0, longest shot 5.6 s on a 31 s
# short), which is why the user reported "ya meme pas une reele scene".
REF_SHOT_SECONDS = (3.750, 7.033, 8.317, 4.350, 4.383, 6.167, 2.583, 2.967,
                    0.567, 0.817, 0.667, 0.833, 0.667, 0.683, 1.117, 1.117,
                    0.783, 0.650, 0.817, 0.683, 0.767, 0.600)

MONTAGE_ROLE_PLAN = [
    # (role, count, display_seconds, speed) - feature/build/peak/outro vary
    # THE REFERENCE ARC, measured not invented: REF_SHOT_SECONDS is 22 shots /
    # 50.317 s with 8 held scenes summing 39.55 s (78.6 % of the runtime) and
    # a 0.57-1.12 s tail. This plan keeps the 8 held scenes and spends 3.0 s
    # of the tail on the end card, so the CONTENT is 47.45 s and the render
    # lands at ~50.45 s.
    #
    # RUN 48617123943 delivered 32.4 s against that 50.35 s reference (the old
    # plan summed 30.2 s before the card) while the [style] duration axis
    # still printed "ok": the range check accepted 22-60 s. The plan is now
    # pinned to the measured arc and the report uses a +-2 s tolerance.
    ("hook", 1, 3.75, 1.0),         # ref shot 1: held opening image
    ("feature", 2, 7.03, 1.0),      # ref shots 2-3: ONE continuous scene
    ("build", 5, 4.35, 1.0),        # ref shots 4-8: held, decelerating
    ("peak", 2, 1.10, 0.65),        # ref tail accents, slow motion
    ("outro", 8, 0.70, 1.0),        # ref tail: rapid-fire, all under 1 s
]
_FEATURE_DISPLAYS = [7.033, 8.317]                  # scene + continuation
_BUILD_DISPLAYS = [4.350, 4.383, 6.167, 2.583, 2.967]
_PEAK_DISPLAYS = [1.117, 1.117]                     # tail accents, 0.65 speed
_OUTRO_DISPLAYS = [0.567, 0.817, 0.667, 0.833, 0.667, 0.683, 0.783, 0.650]
_FEAT_MAX_GAP = 14.0              # feature pair: seconds apart in the film

# ---------------------------------------------------------------------------
# CLIP-TO-EDIT (the 2026-12 format request): one CONTINUOUS scene extract plus
# a beat drop, instead of an impact montage spread over the whole film.
#   0.0-2.8 s    hook  : lands on the action, no intro, no title
#   2.8-42.0 s   scene : ONE continuous passage (~39 s) around the most
#                        dialogue-heavy moment, internal silences removed
#   42.0-47.5 s  drop  : 5 sub-second cuts (zoom/shake/slow-mo), the film's
#                        voices cut, main beat at full level from cut #1
# Source order inside the scene is never shuffled: a removed silence is a jump
# cut over dead air, not a re-edit (the requested "couper les silences").
MONTAGE_FORMAT = "reference"      # module default; [movies].montage_format
MONTAGE_FORMATS = ("reference", "clip_to_edit")

CLIP_TO_EDIT_PLAN = [
    ("hook", 1, 2.800, 1.0),
    ("scene", 1, 39.200, 1.0),
    ("drop", 5, 0.900, 0.85),
]
_CLIP_HOOK_S = 2.800
_CLIP_SCENE_S = 39.200
_CLIP_DROP_N = 5
_DROP_DISPLAYS = [0.867, 0.933, 0.867, 0.933, 0.900]   # sums to 4.500
_SILENCE_NOISE_DB = -32.0         # silencedetect: a film score sits under this
_SILENCE_MIN_D = 0.55             # only gaps this long read as dead air
_SCENE_MAX_PIECES = 12            # a cut every ~3 s, never a flicker storm
_SCENE_LEAD_S = 1.2               # start before the line so no word is clipped
_SCENE_MAX_WINDOW = 90.0          # source span scanned to collect the scene


def montage_format(fmt=None):
    """Resolve a montage format name; anything unknown -> the reference arc."""
    name = str(fmt or MONTAGE_FORMAT or "reference").strip().lower()
    return name if name in MONTAGE_FORMATS else "reference"


def montage_plan(fmt=None):
    """The declared (role, count, display, speed) tuples for a format."""
    return (CLIP_TO_EDIT_PLAN if montage_format(fmt) == "clip_to_edit"
            else MONTAGE_ROLE_PLAN)


def montage_plan_slots(fmt=None):
    """Expanded (role, display, speed) slots, per-role display lists applied.

    The single source of truth for the REAL plan length: the plan builder,
    the duration estimate and the tests all read this, so a plan edit can
    never silently disagree with the rendered Short. `fmt` defaults to the
    measured reference arc so every existing caller keeps its plan.
    """
    fmt = montage_format(fmt)
    if fmt == "clip_to_edit":
        lists = {"hook": [_CLIP_HOOK_S], "scene": [_CLIP_SCENE_S],
                 "drop": _DROP_DISPLAYS}
    else:
        lists = {"hook": [3.750], "feature": _FEATURE_DISPLAYS,
                 "build": _BUILD_DISPLAYS, "peak": _PEAK_DISPLAYS,
                 "outro": _OUTRO_DISPLAYS}
    slots = []
    for role, n, disp, speed in montage_plan(fmt):
        durs = lists.get(role) or [disp]
        for k in range(n):
            slots.append((role, durs[min(k, len(durs) - 1)], speed))
    return slots
# NO BLACK DIP: the reference is hard cuts end to end (cuts.json shows no
# black section between shots). A 0.35 s black separator mid-Short killed the
# momentum and read as a broken transition.
_BLACK_SEP = 0.0
_FLASH_LAST_N = 3                 # white flash-in only on the final 3 cuts

LLM_MONTAGE_PROMPT = """You are a film-edit director building a montage Short of the movie "%s" (US audience).
Below are IMPACT CANDIDATES: moments where picture motion and/or sound spike (action beats, shouts, stings).
Each line: INDEX | time-in-film | impact score | dialogue nearby.

Pick the shots of the edit and assign each a ROLE, forming this pro story arc:
- "hook": 1 shot that OPENS the edit - instantly readable, intriguing, zero context needed;
- "feature": 2 shots forming ONE CONTINUOUS dialogue extract (their source
  moments must be near each other, <= 12 s apart): the FIRST carries the
  most memorable spoken line (it holds ~7.0 s with subtitles burned on),
  the SECOND continues the same scene (~8.3 s, the reaction/payoff);
- "build": 5 shots of rising energy (duels, chases, banter, reveals), each
  held 2.5-6 s so the montage keeps real scenes instead of flicker;
- "peak": 2 biggest action impacts (they will run in SLOW MOTION);
- "outro": 8 rapid shots (< 1 s each, white-flash cuts) of the SAME
  character (face/mask/suit visible) for the ending sequence.

Use every candidate AT MOST once. Spread across the whole film (never cluster on one timestamp).
Also return "card_name": the character name (or movie title) for the end card, UPPERCASE, <= 22 chars.

CANDIDATES:
%s

Return strict JSON: {"picks":[{"i":0,"role":"hook"}],"card_name":"..."}"""

LLM_CLIP_PROMPT = """You are a short-form editor building a CLIP-TO-EDIT of the movie "%s" (US audience).
Below are IMPACT CANDIDATES: moments where picture motion and/or sound spike.
Each line: INDEX | time-in-film | impact score | dialogue nearby.

The edit is ONE continuous dialogue scene followed by a beat drop:
- "hook": 1 shot of 2.8 s that OPENS on the action - the most instantly
  readable impact, zero context needed, no intro, no establishing shot;
- "scene": 1 candidate whose moment carries the LONGEST usable dialogue;
  the renderer plays ~39 s CONTINUOUSLY forward from it (dead air removed),
  so pick a passage that keeps paying off, not a single punchline;
- "drop": 5 different high-impact moments for a rapid-fire ending (each cut
  under 1 s): the biggest action beats of the film, they will run with zoom,
  shake and slow motion while the music takes over.

Every "drop" candidate must be a DIFFERENT moment from the "scene"
passage, and the five drops must not repeat each other.
Use every candidate AT MOST once.
Also return "card_name": the character name (or movie title), UPPERCASE, <= 22 chars.

CANDIDATES:
%s

Return strict JSON: {"picks":[{"i":0,"role":"hook"}],"card_name":"..."}"""


def _detect_silences(src, t0, t1, timeout=240):
    """[(start, end)] silences inside [t0,t1], in ABSOLUTE film seconds.

    Input seek + asetpts=PTS-STARTPTS so silencedetect reports 0-based times
    even on a 4K two-hour source (an output seek would decode from the file
    head and cost minutes). Empty list on any failure: the scene then plays
    un-cut, which is the pre-existing behaviour, never a crash.
    """
    span = max(0.5, float(t1) - float(t0))
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-ss", "%.3f" % float(t0),
           "-t", "%.3f" % span, "-i", str(src), "-vn",
           "-af", "asetpts=PTS-STARTPTS,silencedetect=noise=%.1fdB:d=%.2f"
                  % (_SILENCE_NOISE_DB, _SILENCE_MIN_D),
           "-f", "null", "-"]
    code, out = C.run(cmd, capture=True, timeout=timeout)
    if code != 0:
        C.log("[scenes] silencedetect failed (exit %s) - scene kept whole"
              % code)
        return []
    found, cur = [], None
    for line in (out or "").splitlines():
        if "silence_start:" in line:
            try:
                cur = float(line.split("silence_start:")[1].split()[0])
            except (IndexError, ValueError):
                cur = None
        elif "silence_end:" in line and cur is not None:
            try:
                end = float(line.split("silence_end:")[1].split()[0])
            except (IndexError, ValueError):
                cur = None
                continue
            if end - cur >= _SILENCE_MIN_D * 0.9:
                found.append((round(cur + float(t0), 3),
                              round(end + float(t0), 3)))
            cur = None
    return found


def _scene_keep_ranges(src, t0, target_kept, film_dur,
                       max_window=_SCENE_MAX_WINDOW):
    """ONE continuous scene as kept [(start,end)] pieces, silences removed.

    Walks FORWARD from t0, cuts the detected internal silences and stops as
    soon as `target_kept` seconds of live material are collected - so removing
    dead air never shortens the edit, it pulls the next line in earlier.
    Order is preserved; a jump over a silence is a jump cut, never a reorder.
    The shortest silences are merged back once the piece count would explode.
    Returns (pieces, kept_seconds); ([], 0.0) when nothing usable.
    """
    t0 = max(0.4, float(t0))
    t1 = min(float(film_dur) - 0.3, t0 + float(max_window))
    if t1 - t0 < 2.0:
        return [], 0.0
    sil = sorted(_detect_silences(src, t0, t1))
    if len(sil) > _SCENE_MAX_PIECES - 1:
        keep = sorted(sil, key=lambda se: se[1] - se[0])[:_SCENE_MAX_PIECES - 1]
        sil = sorted(keep)
    pieces, cur = [], t0
    for a, b in sil:
        if a - cur >= 0.40:
            pieces.append((cur, a))
        cur = max(cur, b)
    if t1 - cur >= 0.40:
        pieces.append((cur, t1))
    if not pieces:
        return [], 0.0
    out, acc = [], 0.0
    for a, b in pieces:
        if acc >= target_kept - 0.05:
            break
        take = min(b - a, target_kept - acc)
        if take < 0.40:
            break
        out.append((round(a, 3), round(a + take, 3)))
        acc += take
    return out, round(acc, 3)


def _clip_relocate_hook(picks, shortlist):
    """Keep the 2.8 s hook OUT of the continuous scene's source span.

    In clip_to_edit the scene reads ~39 s forward from its candidate; a hook
    taken from those same seconds would replay frames the viewer is about to
    see. The best-scoring candidate outside that span takes the role; the
    role itself is never dropped.
    """
    scene = next((p for p in picks if p["role"] == "scene"), None)
    hook = next((p for p in picks if p["role"] == "hook"), None)
    if scene is None or hook is None:
        return picks
    t_sc = float(shortlist[scene["i"]]["t"])
    lo, hi = t_sc - 2.0, t_sc + _CLIP_SCENE_S * 1.6
    t_h = float(shortlist[hook["i"]]["t"])
    if not (lo <= t_h <= hi):
        return picks
    used = {p["i"] for p in picks}
    best = None
    for i, c in enumerate(shortlist):
        if i in used or lo <= float(c["t"]) <= hi:
            continue
        if best is None or c["score"] > shortlist[best]["score"]:
            best = i
    if best is None:
        C.log("[scenes] clip: hook @%.1fs sits in the scene span and no "
              "other candidate exists - kept" % t_h)
        return picks
    C.log("[scenes] clip: hook moved off the scene span (%.1fs -> %.1fs)"
          % (t_h, float(shortlist[best]["t"])))
    return [{"i": best, "role": "hook"} if p is hook else p for p in picks]


def _motion_events(diff, dfps, z_thr=1.7, min_sep=1.4):
    """Local maxima of the motion curve above z_thr, NMS by time."""
    import numpy as np
    if not len(diff):
        return []
    mu, sd = float(np.mean(diff)), float(np.std(diff))
    z = (diff - mu) / (sd + 1e-9)
    out = []
    for i in range(1, len(z) - 1):
        if z[i] >= z_thr and z[i] >= z[i - 1] and z[i] >= z[i + 1]:
            t = i / dfps
            if out and t - out[-1][0] < min_sep:
                if z[i] > out[-1][1]:
                    out[-1] = (t, float(z[i]))
            else:
                out.append((t, float(z[i])))
    return out


def _dialogue_snippet(transcript, a, b):
    try:
        ws = _words_in(transcript, a, b) or []
    except Exception:  # noqa: BLE001
        return ""
    parts = []
    for w in ws:
        if isinstance(w, dict):
            parts.append(str(w.get("word") or w.get("text") or ""))
        else:
            parts.append(str(w))
    return " ".join(p for p in parts if p).strip()


def _replay_curve(dur, heatmap):
    """Per-second MOST REPLAYED lookup from a yt-dlp `heatmap` list.

    YouTube 'Most Replayed' (exposed by yt-dlp as heatmap entries
    {start_time, end_time, value}, value 0-1) marks where VIEWERS actually
    rewind - the closest measurable proxy to 'the part the audience loved'.
    Returns None when no usable data (old behavior then: zero effect).
    """
    rc = [0.0] * (int(float(dur)) + 2)
    used = 0
    for h in (heatmap or []):
        try:
            a, b, v = float(h["start_time"]), float(h["end_time"]), \
                float(h["value"])
        except (KeyError, TypeError, ValueError):
            continue
        if b <= a:
            continue
        used += 1
        for i in range(max(0, int(a)), min(len(rc) - 1, int(b)) + 1):
            if v > rc[i]:
                rc[i] = v
    if not used:
        return None
    return rc


def _montage_candidates(src, vinfo, transcript, cfg, movie_title, spans=None,
                        heatmap=None, buzz=None):
    """Fused impact candidates (motion spikes x fine audio bursts x dialogue
    x MOST REPLAYED audience signal).

    spans=None scans the clip head (max_source_decode_s). A spans list of
    [(a, b), ...] scans each span separately and shifts the detected times
    back to absolute film time (full-movie mode: a 2 h file is never decoded
    whole), then fuses+NMS everything globally.
    """
    import numpy as np
    import vf_beats as BE
    mv = cfg.get("movies") or {}
    maxsec = float(mv.get("max_source_decode_s", 1500))
    dur = float(vinfo.get("duration") or 0.0)

    audio_events, motion_events = [], []
    if spans:
        for a, b in spans:
            a = max(0.0, float(a))
            b = min(dur - 3.0, float(b))
            if b - a < 30.0:
                continue
            x = BE.decode_mono(str(src), max_seconds=b - a,
                               offset=a)
            if len(x):
                rms, hop = BE.envelope(x)
                for t, s in BE.pick_peaks(BE.onset_flux(rms), hop,
                                          min_gap=1.4, k=1.55):
                    audio_events.append((a + t, s))
            diff, dfps = frame_diff_curve(str(src), fps=6,
                                          max_seconds=b - a, offset=a)
            for t, s in _motion_events(diff, dfps):
                motion_events.append((a + t, s))
    else:
        x = BE.decode_mono(str(src), max_seconds=maxsec)
        if len(x):
            rms, hop = BE.envelope(x)
            audio_events = BE.pick_peaks(BE.onset_flux(rms), hop,
                                         min_gap=1.4, k=1.55)
        diff, dfps = frame_diff_curve(str(src), fps=6, max_seconds=maxsec)
        motion_events = _motion_events(diff, dfps)

    amax = max((s for _, s in audio_events), default=1.0) or 1.0
    mmax = max((s for _, s in motion_events), default=1.0) or 1.0
    rc = _replay_curve(dur, heatmap)
    if rc is None:
        C.log("[scenes] no most-replayed heatmap for this source")

    fused = {}
    for t, s in motion_events:
        fused[round(t, 2)] = {"m": s / mmax, "a": 0.0}
    for t, s in audio_events:
        key = None
        for k in fused:
            if abs(k - t) <= 0.45:
                key = k
                break
        if key is not None:
            fused[key]["a"] = max(fused[key]["a"], s / amax)
        else:
            fused[round(t, 2)] = {"m": 0.0, "a": s / amax}

    # BUZZ (v6): la scene dont le public PARLE gagne sur la scene juste
    # bruyante. Echelle des candidats ~0..1.5, d'ou les poids ci-dessous
    # (0.60 = meme ordre que le signal replay 0.45).
    anchors = buzz_anchors(transcript, buzz)
    moments = (buzz or {}).get("moments") or {}
    if anchors or moments:
        C.log("[scenes] montage buzz: %d ancre(s) de replique, zones=%s"
              % (len(anchors), ",".join(sorted(moments)) or "none"))
    cands = []
    for t, v in sorted(fused.items()):
        if t < 2.0 or t > dur - 3.0:
            continue
        txt = _dialogue_snippet(transcript, t - 2.5, t + 2.5)
        boost = 0.25 if re.search(r"[!?]", txt) else 0.0
        # AUDIENCE TRUTH weight: a moment viewers REWIND beats a merely loud
        # moment. 0.45 dominates the motion/audio weights without erasing
        # them (a static but rewound zone can still win, never silently).
        replay = rc[int(min(t, len(rc) - 1))] if rc else 0.0
        score = 0.62 * v["m"] + 0.38 * v["a"] + boost + 0.45 * replay
        ab, aphrase, aratio = _anchor_overlap(t - 1.0, t + 6.0, anchors)
        zb = _zone_bonus(t, dur, moments)
        if ab or zb:
            score += 0.60 * (ab / _ANCHOR_BONUS) + 0.24 * (zb / _ZONE_BONUS)
        cands.append({"t": t, "score": round(score, 3),
                      "motion": round(v["m"], 3), "audio": round(v["a"], 3),
                      "replay": round(replay, 3), "text": txt[:220],
                      "phrase": aphrase,
                      "anchor": round(aratio, 3)})
    # NMS by time (keep the strongest of each 2.2 s cluster)
    cands.sort(key=lambda c: -c["score"])
    kept = []
    for c in cands:
        if all(abs(c["t"] - k["t"]) >= 2.2 for k in kept):
            kept.append(c)
    kept.sort(key=lambda c: c["t"])
    # anti-reuse: never propose an impact inside a burned scene window
    fresh = [c for c in kept
             if not is_used(movie_title, c["t"] - 3.0, c["t"] + 3.0)]
    C.log("[scenes] montage candidates: %d fused, %d fresh (movie=%r)"
          % (len(kept), len(fresh), str(movie_title)[:40]))
    return fresh


FAN_INTEL_QUERIES = ["%s most iconic scene", "%s famous scene",
                     "%s best scene"]
_FAN_INTEL_CACHE = {}


def fan_scene_intel(movie_title):
    """Crowd-sourced scene names for the movie (web scrape, best-effort).

    Returns up to 8 short lines like '- freeway chase' describing what the
    AUDIENCE remembers from the film, found via public "most iconic scene"
    listings. Never raises; cached per movie title; used ONLY as extra LLM
    context (never as a hard filter) so a failed scrape costs nothing.
    """
    key = _movie_key(movie_title)
    if key in _FAN_INTEL_CACHE:
        return _FAN_INTEL_CACHE[key]
    lines = []
    try:
        import vf_scrape as SC
        seen = set()
        for pat in FAN_INTEL_QUERIES:
            for e in SC._flat_search(pat % str(movie_title or "").strip(), 6):
                t = str(e.get("title") or "").strip()
                low = t.lower()
                if not t or low in seen:
                    continue
                if not SC._movie_title_hit(e, movie_title):
                    continue
                seen.add(low)
                t = re.sub(r"[^A-Za-z0-9 :'&-]", " ", t)
                t = re.sub(r"\s+", " ", t).strip()
                if t and len(t) >= 8:
                    lines.append("- " + t[:90])
            if len(lines) >= 8:
                break
        lines = lines[:8]
    except Exception as exc:  # noqa: BLE001
        C.log("[scenes] fan intel skipped (%s)" % str(exc)[:120])
        lines = []
    _FAN_INTEL_CACHE[key] = lines
    if lines:
        C.log("[scenes] fan scene intel: %d line(s)" % len(lines))
    return lines


def _assign_roles(cands, movie_title, fan_intel=None, feature_zone=None,
                  fmt="reference"):
    """LLM director pick, heuristic arc fallback. Returns (picks, card_name)."""
    fmt = montage_format(fmt)
    plan_counts = {r: n for r, n, _, _ in montage_plan(fmt)}
    target = sum(plan_counts.values())
    # 30, not 24: the 19-slot reference plan needs 19 picks + re-fill
    # candidates for the overlay re-checks. A 24-wide shortlist left only 5
    # spares and the old veto code simply dropped roles.
    shortlist = sorted(cands, key=lambda c: -c["score"])[:30]
    card_name = re.sub(r"[^A-Za-z0-9 :'&-]", "", str(movie_title or "")).upper()[:22]
    picks = None
    try:
        from vf_analyze import _llm_request, llm_available
        if llm_available():
            block = "\n".join(
                "%d | t=%.1fs | score=%.2f | dialogue: %s"
                % (i, c["t"], c["score"], c["text"][:180] or "(none)")
                for i, c in enumerate(shortlist))
            prompt = (LLM_CLIP_PROMPT if fmt == "clip_to_edit"
                      else LLM_MONTAGE_PROMPT) % (movie_title, block)
            if fan_intel or feature_zone:
                extra = ""
                if fan_intel:
                    extra += "\nFAN INTEL - moments the audience remembers " \
                             "from this film:\n" + "\n".join(fan_intel)
                if feature_zone:
                    extra += ("\nHARD CONSTRAINT: hook AND both feature shots "
                              "MUST come from inside the transcribed zone "
                              "[%.0f s .. %.0f s] of the film." 
                              % (feature_zone[0], feature_zone[1]))
                anchor = "\nUse every candidate AT MOST once."
                prompt = prompt.replace(anchor, anchor + extra, 1)
            data = _llm_request(prompt)
            raw = data.get("picks") or []
            seen, cleaned = set(), []
            for p in raw:
                try:
                    i = int(p.get("i"))
                    role = str(p.get("role") or "").lower()
                except Exception:  # noqa: BLE001
                    continue
                if i in seen or i not in range(len(shortlist)) \
                        or role not in plan_counts:
                    continue
                seen.add(i)
                cleaned.append({"i": i, "role": role})
            by_role = {}
            for c in cleaned:
                by_role.setdefault(c["role"], []).append(c["i"])
            # accept once enough slots are covered: the reference arc needs
            # 15/19, the 7-slot clip format can never return 8 picks.
            if sum(len(v) for v in by_role.values()) >= min(target, max(8, target - 4)):
                picks = cleaned
                cn = str(data.get("card_name") or "").strip().upper()[:22]
                if len(cn) >= 3:
                    card_name = cn
                C.log("[scenes] montage LLM director: %d shots, card=%r"
                      % (len(cleaned), card_name))
    except Exception as exc:  # noqa: BLE001
        C.log("[scenes] montage LLM director skipped (%s)" % str(exc)[:120])
    if picks is None:
        # heuristic: greedy spread, then role order hook/feature/build/peak/outro
        chosen, last = [], -99.0
        for c in sorted(shortlist, key=lambda c: c["t"]):
            if c["t"] - last >= 4.0:
                chosen.append(c)
                last = c["t"]
        if len(chosen) < target:
            rest = [c for c in shortlist if c not in chosen]
            chosen += rest[: target - len(chosen)]
        chosen = chosen[:target]
        idx_of = {id(c): i for i, c in enumerate(shortlist)}
        order = []
        for role, n, _disp, _sp in montage_plan(fmt):
            order.extend([role] * n)
        order = order[:len(chosen)]
        if fmt == "clip_to_edit" and chosen:
            # hook = the single biggest impact; scene = the passage that
            # carries the most dialogue (the renderer plays 39 s forward
            # from it); the remaining five become the beat drop.
            hb = max(range(len(chosen)), key=lambda j: chosen[j]["score"])
            chosen[0], chosen[hb] = chosen[hb], chosen[0]
            if len(chosen) > 1:
                sj = max(range(1, len(chosen)),
                         key=lambda j: len(chosen[j].get("text") or ""))
                chosen[1], chosen[sj] = chosen[sj], chosen[1]
        # the most dialogue-heavy chosen candidate becomes feature #1: swap
        # it into the first feature slot (plan index = hook count). Feature
        # #2 = the closest-in-time remaining candidate <= _FEAT_MAX_GAP
        # seconds from feature #1 - a continuous scene continuation for the
        # pro extract-first structure.
        feat_slot = plan_counts.get("hook", 1)
        if fmt == "reference" and len(chosen) > feat_slot + 1:
            feat_j = max(range(len(chosen)),
                         key=lambda j: len(chosen[j].get("text") or ""))
            chosen[feat_slot], chosen[feat_j] = chosen[feat_j], chosen[feat_slot]
            t1 = chosen[feat_slot]["t"]
            pool = [j for j in range(len(chosen))
                    if j not in (0, 1, feat_slot)
                    and abs(chosen[j]["t"] - t1) <= _FEAT_MAX_GAP]
            if pool:
                j2 = min(pool, key=lambda j: abs(chosen[j]["t"] - t1))
                tgt = feat_slot + 1
                chosen[tgt], chosen[j2] = chosen[j2], chosen[tgt]
        picks = [{"i": idx_of[id(c)], "role": order[j]}
                 for j, c in enumerate(chosen)]
        C.log("[scenes] montage heuristic director: %d shots" % len(picks))
    return picks, card_name, shortlist


def pick_montage_shots(src, vinfo, transcript, cfg, movie_title, root=None,
                       fan_intel=None, scan_spans=None, heatmap=None,
                       buzz=None):
    """MONTAGE shot plan for the configured format + end-card name.

    Format "reference": impact-driven arc (hook -> feature -> build ->
    peak slow-mo -> outro).
    Format "clip_to_edit": hook -> ONE continuous scene with its dead air
    removed -> 5-cut beat drop.

    Returns (shots, meta) or ([], None) so the caller can fall back to the
    single-window scene path. Shots are EDIT-ORDER dicts:
      {role, t, src_start, src_end, display, speed, lead_black, shake,
       zoom_dir, text}
    """
    fmt = montage_format((cfg.get("movies") or {}).get("montage_format"))
    try:
        cands = _montage_candidates(src, vinfo, transcript, cfg, movie_title,
                                    spans=scan_spans, heatmap=heatmap,
                                    buzz=buzz)
        if len(cands) < 6:
            C.log("[scenes] montage: only %d candidates -> single-window fallback"
                  % len(cands))
            return [], None
        feature_zone = None
        if scan_spans:
            zone_lo = min(float(a) for a, _b in scan_spans)
            zone_hi = max(float(b) for _a, b in scan_spans)
            feature_zone = (zone_lo, zone_hi)
        picks, card_name, shortlist = _assign_roles(cands, movie_title,
                                                    fan_intel=fan_intel,
                                                    feature_zone=feature_zone,
                                                    fmt=fmt)
        dur = float(vinfo.get("duration") or 0.0)

        # NORMALIZE the picks to the role plan: dedupe by index, then fill
        # short roles greedily (best remaining score first) and sort picks
        # into plan order so the zip below can never misalign a role. The
        # old direct zip silently dropped plan slots when the LLM returned
        # fewer picks (truncated arc) or duplicated one (index clash).
        _counts = {r: n for r, n, _, _ in montage_plan(fmt)}
        seen_i, norm = set(), []
        for p in picks:
            i = int(p.get("i"))
            role = str(p.get("role") or "").lower()
            if i in seen_i or i not in range(len(shortlist)) \
                    or role not in _counts:
                continue
            seen_i.add(i)
            norm.append({"i": i, "role": role})
        for role in list(_counts):
            while sum(1 for x in norm if x["role"] == role) < _counts[role]:
                used_t = {shortlist[x["i"]]["t"] for x in norm}
                cand = next((c for c in shortlist if c["t"] not in used_t),
                            None)
                if cand is None:
                    break
                norm.append({"i": shortlist.index(cand), "role": role})
        role_rank = {r: k for k, (r, _, _, _) in enumerate(MONTAGE_ROLE_PLAN)}
        norm.sort(key=lambda x: role_rank.get(x["role"], 99))
        if len(norm) != len(picks):
            C.log("[scenes] montage picks normalized: %d -> %d"
                  % (len(picks), len(norm)))
        picks = norm
        if fmt == "clip_to_edit":
            picks = _clip_relocate_hook(picks, shortlist)

        # OVERLAY RE-CHECK, GRADED - never a veto. The whole-source scan
        # samples the timeline sparsely, so a burned mark can hide inside ONE
        # montage shot; each picked span is re-scanned on its own (same
        # detector, FAIL-CLOSED extraction).
        #
        # RUN 48556610140 lost 18/18 slots and run 48617123943 burned ~14
        # extra window checks because ANY flagged grid cell vetoed the shot.
        # The trigger is 0.5 % of a cell: a static background grazes it, a
        # burned logo OWNS a measurable share of the tile. So the verdict now
        # carries a severity (max static-edge fraction) and only a real
        # burn-in (>= 2 % of a tile, or the bottom strip = subtitles) is
        # refused. Roles are NEVER dropped: if no cleaner candidate exists,
        # the least-bad one is kept and logged. Single-window fallback was
        # the user-visible defect (32 s of one scene, no real scene).
        import vf_scrape as SC
        if (cfg.get("scrape") or {}).get("overlay_check", True):
            _OVERLAY_STRONG = float(
                (cfg.get("scrape") or {}).get("overlay_score_max", 0.02))
            _sev_cache = {}

            def _win_score(cand):
                key = round(float(cand["t"]), 3)
                if key in _sev_cache:
                    return _sev_cache[key]
                t0 = max(0.2, float(cand["t"]) - 0.2)
                t1 = min(dur - 0.3, float(cand["t"]) + 8.5)
                bad_w, zones_w, sev = SC.check_overlay_window_detail(
                    src, t0, t1, sample_n=4)
                if not bad_w:
                    out = (0.0, [])
                else:
                    out = (float(sev or 0.0), zones_w)
                _sev_cache[key] = out
                return out

            used_t = {shortlist[x["i"]]["t"] for x in picks}
            pool = [c for c in shortlist if c["t"] not in used_t]
            clean, kept_bad, replaced_n = [], 0, 0
            for p in picks:
                c = shortlist[p["i"]]
                sev, zones_w = _win_score(c)
                if sev >= _OVERLAY_STRONG:
                    best = None
                    for rep in pool[:8]:
                        sev_rep, zones_rep = _win_score(rep)
                        if sev_rep < _OVERLAY_STRONG:
                            best = (sev_rep, rep, zones_rep)
                            break
                    if best is not None:
                        sev_b, rep, _z = best
                        pool.remove(rep)
                        C.log("[scenes] montage: %s slot re-filled with "
                              "candidate @%.1fs (overlay %.1f%% -> %.1f%%)"
                              % (p["role"], float(rep["t"]),
                                 100.0 * sev, 100.0 * sev_b))
                        p = {"i": shortlist.index(rep), "role": p["role"]}
                        replaced_n += 1
                    else:
                        kept_bad += 1
                        C.log("[scenes] montage: %s @%.1fs kept with "
                              "overlay %.1f%% %s (no cleaner candidate "
                              "left - role preserved)"
                              % (p["role"], float(c["t"]), 100.0 * sev,
                                 zones_w))
                clean.append(p)
            if replaced_n or kept_bad:
                C.log("[scenes] montage: overlay re-check %d re-filled / "
                      "%d kept (roles lost: 0)" % (replaced_n, kept_bad))
            picks = clean
        _min_shots = 8 if fmt == "reference" else 6
        if len(picks) < _min_shots:
            C.log("[scenes] montage: only %d overlay-clean picks -> "
                  "single-window fallback" % len(picks))
            return [], None

        # role -> display plan (build accelerates, outro tightens,
        # feature pair = long dialogue moment + shorter continuation)
        plan = montage_plan_slots(fmt)
        bi = fi = oi = 0

        shots, allocated = [], []
        for p, (role, d, speed) in zip(picks, plan):
            c = shortlist[p["i"]]
            if role == "build" and bi < len(_BUILD_DISPLAYS):
                d = _BUILD_DISPLAYS[bi]
                bi += 1
            elif role == "feature" and fi < len(_FEATURE_DISPLAYS):
                d = _FEATURE_DISPLAYS[fi]
                fi += 1
            elif role == "outro" and oi < len(_OUTRO_DISPLAYS):
                d = _OUTRO_DISPLAYS[oi]
                oi += 1
            span = d * speed
            s = max(0.5, c["t"] - 0.15)
            e = min(dur - 0.3, s + span)
            if e - s < 0.5:
                continue
            # CLIP-TO-EDIT: the single "scene" slot is ONE continuous passage.
            # Scan FORWARD, cut the dead air, and collect `span` seconds of
            # live material - so removing silences never shortens the edit.
            # The pieces keep source order: a removed silence is a jump cut.
            if role == "scene":
                t_sc = max(0.6, float(c["t"]) - _SCENE_LEAD_S)
                keep, kept = _scene_keep_ranges(src, t_sc, span, dur)
                if not keep:
                    end_sc = min(dur - 0.3, t_sc + span)
                    keep, kept = [(round(t_sc, 3), round(end_sc, 3))], end_sc - t_sc
                    C.log("[scenes] clip: no usable silence split at %.1fs "
                          "- scene kept whole" % t_sc)
                C.log("[scenes] clip: scene @%.1fs -> %d piece(s), %.1fs "
                      "kept, %.1fs of dead air removed"
                      % (t_sc, len(keep), kept, max(0.0, span - kept)))
                first_scene = True
                for (a, b) in keep:
                    piece = round((b - a) / max(0.2, speed), 3)
                    if piece < 0.42:
                        continue
                    allocated.append((a, b))
                    shots.append({
                        "role": "scene", "t": c["t"], "src_start": a,
                        "src_end": b, "display": piece, "speed": speed,
                        "lead_black": 0.0, "shake": False, "flash": False,
                        "zoom_dir": "in" if len(shots) % 2 == 0 else "out",
                        # the candidate's line belongs to the FIRST piece;
                        # the follow-up pieces are transcribed on their own.
                        "text": (c.get("text") or "") if first_scene else "",
                    })
                    first_scene = False
                continue
            # FEATURE PAIR = ONE CONTINUOUS SCENE (the user's "pas une
            # reelle scene" complaint). With 8.5 s + 6.5 s holds, two impact
            # peaks 3-8 s apart in the same dialogue scene would overlap and
            # the generic clash check below would DROP the second one. Make
            # feature #2 start where feature #1 ends instead - same scene,
            # no duplicate frames, no hole in the extract.
            if role == "feature" and any(x["role"] == "feature" for x in shots):
                prev_end = max(x["src_end"] for x in shots
                               if x["role"] == "feature")
                if 0.0 <= float(c["t"]) - prev_end <= 2.5:
                    s = prev_end + 0.12
                    e = min(dur - 0.3, s + span)
                    C.log("[scenes] montage: feature #2 continues the scene "
                          "at %.2fs (impact @%.1fs)"
                          % (s, float(c["t"])))
            # resolve source overlap against already-allocated segments
            def _clash(s0, e0):
                return any(e0 > a + 0.12 and s0 < b - 0.12 for a, b in allocated)
            if _clash(s, e):
                if role == "drop":
                    # a drop cut is 0.9 s: move the sample to the nearest free
                    # window instead of losing the cut (the ending must stay
                    # five cuts). Falls back to the overlap only if the whole
                    # neighbourhood is taken.
                    moved = None
                    # the scene owns ~40 s of the film, so the search has to
                    # reach past it: +-40 s at 0.5 s steps, nearest first.
                    for step in range(1, 81):
                        for cand_s in (s + step * 0.5, s - step * 0.5):
                            if cand_s >= 0.5 \
                                    and cand_s + (e - s) <= dur - 0.3 \
                                    and not _clash(cand_s, cand_s + (e - s)):
                                moved = cand_s
                                break
                        if moved is not None:
                            break
                    if moved is None:
                        C.log("[scenes] clip: drop @%.1fs has no free source "
                              "window - kept as planned" % c["t"])
                    else:
                        C.log("[scenes] clip: drop @%.1fs moved to %.2fs "
                              "(source taken by the scene)" % (c["t"], moved))
                        s, e = moved, moved + (e - s)
                else:
                    s2 = max(b for _, b in allocated if b <= c["t"] + 2.0) + 0.12 \
                        if any(b <= c["t"] + 2.0 for _, b in allocated) else s
                    if _clash(s2, s2 + (e - s)) and (s2 - s) <= 1.6 \
                            and s2 + (e - s) <= dur - 0.3:
                        s, e = s2, s2 + (e - s)
                    else:
                        C.log("[scenes] montage: drop overlapping shot t=%.1f"
                              % c["t"])
                        continue
            allocated.append((s, e))
            shots.append({
                "role": role, "t": c["t"], "src_start": round(s, 3),
                "src_end": round(e, 3), "display": d, "speed": speed,
                "lead_black": _BLACK_SEP if role in ("peak", "outro")
                and not any(x["role"] in ("peak", "outro") for x in shots)
                else 0.0,
                # the drop is the only shaken section of the clip format:
                # zoom + shake + 0.85 speed on every one of its 5 cuts.
                "shake": role in ("drop", "peak") or (
                    role == "build" and len(shots) % 2 == 0),
                # flash is assigned BELOW to the LAST cuts only: the reference
                # keeps hard cuts and flashes on its final beats, never a
                # strobe across the whole ending.
                "flash": False,
                "zoom_dir": "in" if len(shots) % 2 == 0 else "out",
                # no voice plays over the drop (the audio cuts the film track
                # at that boundary), so it never carries a caption.
                "text": "" if role == "drop" else (c.get("text") or ""),
            })
        if len(shots) < _min_shots:
            C.log("[scenes] montage: only %d shots survived -> fallback" % len(shots))
            return [], None
        # lead_black goes on exactly TWO shots: the first peak + the first outro
        for flag_role in ("peak", "outro"):
            for x in shots:
                if x["role"] == flag_role:
                    x["lead_black"] = _BLACK_SEP
                    break
        # white flash-in ONLY on the closing cuts (reference signature)
        if _FLASH_LAST_N > 0:
            for x in shots[-_FLASH_LAST_N:]:
                x["flash"] = True
        bounds, tot = [0.0], 0.0
        for x in shots:
            tot += x["display"] + x["lead_black"]
            bounds.append(round(tot, 3))
        drop_index = next((i for i, x in enumerate(shots)
                           if x["role"] == "drop"), None)
        meta = {"boundaries": bounds, "card_name": card_name,
                "total": round(tot, 2), "format": fmt,
                "drop_index": drop_index}
        C.log("[scenes] MONTAGE PLAN (%s): %d shots, %.1fs, card=%r"
              % (fmt, len(shots), tot, card_name))
        for i, x in enumerate(shots):
            C.log("  shot %02d %-7s src %7.2f->%7.2f disp %.2f speed %.2f%s"
                  % (i, x["role"], x["src_start"], x["src_end"],
                     x["display"], x["speed"],
                     " +BLACK" if x["lead_black"] else ""))
        return shots, meta
    except Exception as exc:  # noqa: BLE001
        C.log("[scenes] montage planning failed (%s) -> single-window fallback"
              % str(exc)[:160])
        return [], None


def fit_shots_to_grid(shots, lag, tolerance=0.13, min_shot=0.42):
    """Snap montage boundaries onto the music grid (beats + half-beats) and
    rewrite every shot display so the edit follows the grid. Returns
    (new_total, boundaries, n_moved)."""
    import vf_beats as BE
    if not lag or not shots:
        return None, None, 0
    bounds, tot = [0.0], 0.0
    for x in shots:
        tot += float(x["display"]) + float(x.get("lead_black") or 0.0)
        bounds.append(round(tot, 3))
    snapped, moved = BE.snap_boundaries(bounds, lag, tolerance=tolerance,
                                        min_shot=min_shot)
    for i, x in enumerate(shots):
        eff = snapped[i + 1] - snapped[i]
        lead = float(x.get("lead_black") or 0.0)
        if eff - lead < min_shot:
            lead = 0.0
            x["lead_black"] = 0.0
        x["display"] = round(eff - lead, 3)
    total = round(snapped[-1], 3)
    C.log("[scenes] grid fit: %d/%d boundaries moved, total %.2fs"
          % (moved, len(bounds) - 1, total))
    return total, snapped, moved


def pick_striking_windows(src, vinfo, transcript, cfg, movie_title,
                          spans=None, heatmap=None, buzz=None):
    """Full engine: score -> anti-reuse -> LLM arbiter -> cut points.

    Returns ranked window dicts, each carrying "cuts" (relative punch times
    for the renderer). Never raises on scoring trouble - an empty list tells
    the caller to reject the source.
    """
    try:
        wins, onsets = score_windows(src, float(vinfo.get("duration") or 0.0),
                                     transcript, cfg,
                                     window_len=float((cfg.get("movies") or {})
                                                      .get("window_len", 45.0)),
                                     movie_title=movie_title, spans=spans,
                                     heatmap=heatmap,
                                     phrases=(buzz or {}).get("quotes")
                                     if (buzz or {}).get("quotes") else None,
                                     moments=(buzz or {}).get("moments"))
    except Exception as exc:  # noqa: BLE001
        C.log("[scenes] scoring failed: %s" % str(exc)[:160])
        return []
    if not wins:
        return []
    if (cfg.get("movies") or {}).get("llm_arbiter", True):
        wins = rank_windows_llm(wins, movie_title)
    for w in wins:
        w["cuts"] = pick_cut_points(w, onsets,
                                    n=int((cfg.get("movies") or {})
                                          .get("cut_points", 5)))
    return wins
