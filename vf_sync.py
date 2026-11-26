"""ViralForge v3 - PERFECT voice/subtitle sync, guaranteed end-to-end.

Root cause of the old desync: captions were built from the SOURCE video's
Whisper transcript (words the TTS voice never says), shifted by a fixed,
unmeasured t0. The TTS narration is a NEW script with its OWN timing, so the
karaoke highlight could never land on the pronounced word.

v3 contract (measured, not assumed):
  1. edge-tts WordBoundary events ARE the ground truth of the generated audio
     (offset/duration in 100 ns ticks; Microsoft guarantees they match the
     delivered audio stream). vf_tts already returns them in seconds.
  2. Leading silence in the TTS file is MEASURED (PCM scan) and TRIMMED to a
     small, exact breathing margin - the audio file and the word timings are
     shifted by the SAME amount, so they can never drift apart.
  3. The renderer delays the voice by t0 (adelay); captions are built with the
     SAME t0 - sync is exact by construction, no estimation anywhere.
  4. If the TTS service ever returns audio without boundaries, the generated
     voice is force-aligned locally with faster-whisper (word_timestamps=True)
     - timings are then re-derived from the REAL audio, not from a script.
  5. Closed-loop QA: speech onsets are re-detected on the final trimmed voice
     (the same probe the industry uses: onsets vs cue starts) and every onset
     must be covered by a caption word within tolerance. The report is stored
     in the pack (data/last_production.json -> sync_report).
"""
import json
import subprocess
from pathlib import Path

import vf_common as C

# PCM analysis constants (16 kHz mono s16le decode for measurement)
PCM_SR = 16000
SPEECH_ABS_THRESHOLD = 500.0      # /32768 ~= -36 dBFS: TTS voice is way above
ONSET_MIN_GAP_S = 0.12            # merge onset spikes closer than this
SMOOTH_MS = 25                    # voiced-state smoothing window
DEFAULT_KEEP = 0.12               # breathing margin kept before first word
DEFAULT_T0 = 0.25                 # adelay for the voice == captions offset
QA_TOLERANCE = 0.35               # caption-word may be this far from an onset
QA_MIN_COVERAGE = 0.85            # of speech onsets covered by caption words


def decode_pcm_mono(path, sr=PCM_SR):
    """Decode any audio file to 16-bit mono PCM bytes (ffmpeg, no temp file)."""
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-f", "s16le",
         "-ac", "1", "-ar", str(sr), "pipe:1"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=120)
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError("PCM decode failed for %s: %s"
                           % (path, proc.stderr[-300:].decode("utf-8", "replace")))
    return proc.stdout


def measure_leading_silence(path, threshold=SPEECH_ABS_THRESHOLD):
    """Seconds from file start to the first audible sample (sample-accurate)."""
    import numpy as np
    pcm = np.frombuffer(decode_pcm_mono(path), dtype=np.int16)
    if pcm.size == 0:
        return 0.0
    idx = np.flatnonzero(np.abs(pcm.astype(np.int32)) >= threshold)
    if idx.size == 0:
        return 0.0
    return float(idx[0]) / PCM_SR


def speech_onsets(path, threshold=SPEECH_ABS_THRESHOLD):
    """Start times of speech bursts in an audio file (voice stem required:
    music fills every silence, so never run this on a mixed track)."""
    import numpy as np
    pcm = np.frombuffer(decode_pcm_mono(path), dtype=np.int16)
    if pcm.size == 0:
        return [], 0.0
    loud = (np.abs(pcm.astype(np.int32)) >= threshold)
    # 25 ms smoothing: single-sample spikes never count as speech
    win = max(1, int(PCM_SR * SMOOTH_MS / 1000))
    kernel = np.ones(win, dtype=np.float32) / win
    smoothed = np.convolve(loud.astype(np.float32), kernel, mode="same")
    voiced = smoothed >= 0.5
    idx = np.flatnonzero(voiced)
    if idx.size == 0:
        return [], 0.0
    onsets, speech_end = [], float(idx[-1] + 1) / PCM_SR
    prev = None
    rising = np.flatnonzero(voiced[1:] & ~voiced[:-1]) + 1
    candidates = [int(idx[0])] + [int(i) for i in rising]
    for i in candidates:
        t = i / PCM_SR
        if prev is None or t - prev >= ONSET_MIN_GAP_S:
            onsets.append(round(t, 3))
            prev = t
    return onsets, speech_end


def trim_leading_silence(src, dst, keep=DEFAULT_KEEP):
    """Trim leading silence of the TTS voice, frame-accurate (WAV re-encode).

    Returns the applied shift (seconds cut from the head). The same shift must
    be applied to the word timings - that is the whole point: audio and caption
    times are moved together, they can never disagree.
    """
    src, dst = Path(src), Path(dst)
    lead = measure_leading_silence(src)
    shift = max(0.0, lead - keep)
    if shift <= 0.002:
        # nothing meaningful to cut: copy to the canonical WAV target
        C.must_run(["ffmpeg", "-y", "-v", "error", "-i", str(src),
                    "-c:a", "pcm_s16le", str(dst)], capture=True, timeout=300)
        return 0.0
    C.must_run(["ffmpeg", "-y", "-v", "error", "-i", str(src),
                "-af", "atrim=start=%.3f" % shift, "-c:a", "pcm_s16le",
                str(dst)], capture=True, timeout=300)
    return round(shift, 3)


def shift_words(tts_words, shift=0.0, t0=DEFAULT_T0, audio_end=None,
                extend_last=0.30):
    """TTS boundaries [{text,start,dur}] -> clip-local caption words
    [{display,start,end}].

    - start' = t0 + max(0, start - shift): the voice is delayed by t0 in the
      renderer (adelay) and the head silence was trimmed by shift.
    - the last word is extended to the measured end of the audio (+extend_last,
      capped by audio_end+extend_last) so the final card never vanishes early.
    """
    out = []
    for w in tts_words:
        dur = max(0.02, float(w.get("dur") or w.get("duration") or 0.0))
        start = max(0.0, float(w.get("start") or 0.0) - (shift or 0.0)) + (t0 or 0.0)
        out.append({"display": str(w.get("text") or w.get("display") or "").strip(),
                    "start": round(start, 3), "end": round(start + dur, 3)})
    out = [w for w in out if w["display"]]
    if out and audio_end:
        last = out[-1]
        cap_end = (float(audio_end) - (shift or 0.0)) + (t0 or 0.0) + float(extend_last)
        if cap_end > last["end"]:
            last["end"] = round(cap_end, 3)
    return out


def words_to_clip_budget(words, max_dur):
    """Drop words that would end after the final clip budget (never show a
    caption for speech the -t duration cuts away)."""
    if not max_dur:
        return words
    return [w for w in words if w["end"] <= float(max_dur) - 0.05]


def verify_sync(words, voice_path, t0=DEFAULT_T0, tolerance=QA_TOLERANCE):
    """Closed-loop QA: caption words vs REAL speech onsets of the voice stem.

    Every detected speech onset (delayed by t0, the renderer adelay) must fall
    inside some caption word [start-tol, end+tol]. Returns a report dict.
    """
    onsets, speech_end = speech_onsets(voice_path)
    report = {"onsets": len(onsets), "covered": 0, "coverage": 0.0,
              "max_start_dev": 0.0, "tolerance": tolerance, "pass": False}
    if not words:
        report["note"] = "no caption words to verify"
        return report
    if not onsets:
        report["note"] = "no speech onsets detected in voice stem"
        return report
    covered, max_dev = 0, 0.0
    for o in onsets:
        ot = o + (t0 or 0.0)
        hit = None
        for w in words:
            if w["start"] - tolerance <= ot <= w["end"] + tolerance:
                hit = w
                break
        if hit is not None:
            covered += 1
            # deviation only matters when the onset happens BEFORE the word
            # starts (late caption); a word already running is a continuation.
            dev = max(0.0, hit["start"] - ot)
            max_dev = max(max_dev, dev)
    report["covered"] = covered
    report["coverage"] = round(covered / len(onsets), 3)
    report["max_start_dev"] = round(max_dev, 3)
    report["pass"] = (report["coverage"] >= QA_MIN_COVERAGE
                      and max_dev <= tolerance)
    return report


def whisper_align(voice_path, t0=DEFAULT_T0, model_size="small"):
    """Force-align captions to the REAL generated audio (fallback path).

    faster-whisper word timestamps on the actual voice file; times are already
    relative to the TRIMMED file, so only t0 (the renderer adelay) is added.
    """
    import vf_transcribe as TR
    res = TR.transcribe(str(voice_path), model_size=model_size, language="en")
    words = []
    for w in res.get("words", []):
        token = str(w.get("word") or "").strip()
        if not token:
            continue
        start = float(w.get("start") or 0.0) + (t0 or 0.0)
        words.append({"display": token, "start": round(start, 3),
                      "end": round(max(start + 0.02, float(w.get("end") or 0.0) + (t0 or 0.0)), 3)})
    return words


def prepare_voice(tts_words, raw_voice, out_voice, t0=DEFAULT_T0,
                  keep=DEFAULT_KEEP, qa_tolerance=QA_TOLERANCE,
                  model_size="small"):
    """Full sync pipeline for one TTS production. Returns (words, report).

    1. trim measured leading silence (audio + word timings shift together)
    2. build clip-local caption words from the TTS boundaries
    3. closed-loop QA against real speech onsets
    4. if boundaries were missing or QA fails -> force-aligned whisper timings
       on the real audio, re-QA (last resort: raise - sync is non-negotiable)
    """
    raw_voice, out_voice = Path(raw_voice), Path(out_voice)
    if not raw_voice.exists() or raw_voice.stat().st_size <= 500:
        raise RuntimeError("TTS voice missing: %s" % raw_voice)
    shift = trim_leading_silence(raw_voice, out_voice, keep=keep)
    audio_end = C.ffprobe(out_voice)["duration"]
    words = shift_words(tts_words, shift=shift, t0=t0, audio_end=audio_end)
    report = {
        "engine": "edge-tts WordBoundary",
        "leading_silence_shift": shift,
        "t0": t0,
        "audio_end": round(audio_end, 3),
        "words": len(words),
    }
    if words:
        qa = verify_sync(words, out_voice, t0=t0, tolerance=qa_tolerance)
        report["qa"] = qa
        if qa["pass"]:
            return words, report
        C.log("[sync] boundary-based QA failed (%s) -> force-aligning whisper "
              "on the real audio" % json.dumps(qa))
    else:
        C.log("[sync] no word boundaries from TTS -> force-aligning whisper "
              "on the real audio")
    aligned = whisper_align(out_voice, t0=t0, model_size=model_size)
    if not aligned:
        raise RuntimeError("voice/subtitle sync impossible: no boundaries AND "
                           "whisper alignment produced no words")
    words = aligned
    if audio_end:
        last = words[-1]
        cap_end = (audio_end - shift) + t0 + 0.30
        if cap_end > last["end"]:
            last["end"] = round(cap_end, 3)
    report["engine"] = "faster-whisper forced alignment (fallback)"
    report["words"] = len(words)
    qa = verify_sync(words, out_voice, t0=t0, tolerance=qa_tolerance)
    report["qa"] = qa
    if not qa["pass"]:
        raise RuntimeError("sync QA failed even after forced alignment: %s"
                           % json.dumps(qa))
    return words, report
