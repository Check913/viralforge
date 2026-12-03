"""Full-video transcription with word-level timestamps (faster-whisper, local, free).

The ENTIRE audio track is transcribed - nothing is skipped, sampled or truncated.

For long videos (>10 min) transcription runs in ~5-minute chunks with a JSON
checkpoint after each one (transcript_chunks/chunk_NNN.json). If the process is
interrupted (power, reboot, crash), relaunching the pipeline resumes at the last
completed chunk instead of starting over.

HANG-PROOF: each chunk is transcribed by an ISOLATED worker process with a hard
timeout. A pathological audio segment (VAD/alignment loop - observed live on a
Dr Insanity source, chunk stuck >12 min at 8% CPU) can no longer stall the
whole pipeline: the chunk is retried once with degraded decoding settings
(beam_size=1, longer silence merges) and, if it still fails, the candidate
video is abandoned by the caller (next candidate takes over).
"""
import json
import subprocess
import sys
import time
from pathlib import Path

import vf_common as C


def _patch_av_metadata_errors():
    """Immunise faster-whisper decode_audio contre les PyAV recents.

    PyAV a retire le kwarg metadata_errors de av.open dans certaines
    versions (run CI 44693662768 : TypeError) alors que faster-whisper
    le passe encore. Si le av installe ne le connait pas, on le retire
    silencieusement : le comportement par defaut des PyAV recents est
    deja tolerant. Pin av>=18,<19 dans requirements.txt en 1ere ligne
    de defense ; ce shim est le filet universel.
    """
    try:
        import inspect
        import av
        if "metadata_errors" in inspect.signature(av.open).parameters:
            return
        _orig_open = av.open

        def _open_tolerant(*args, **kwargs):
            kwargs.pop("metadata_errors", None)
            kwargs.pop("metadata_encoding", None)
            return _orig_open(*args, **kwargs)

        av.open = _open_tolerant
    except Exception:
        pass


_patch_av_metadata_errors()

CHUNK_SEC = 300.0
# Hard per-chunk budget (a 5-min audio chunk must NEVER take longer than this).
CHUNK_TIMEOUT_S = 420
CHUNK_RETRIES = 2  # attempt 1 = normal, attempt 2 = degraded decoding


def _collect(seg_iter, offset, words, segments):
    for seg in seg_iter:
        seg_words = []
        for w in (seg.words or []):
            token = (w.word or "").strip()
            if not token:
                continue
            item = {"start": round(float(w.start) + offset, 3),
                    "end": round(float(w.end) + offset, 3),
                    "word": token, "prob": round(float(w.probability), 3)}
            words.append(item)
            seg_words.append(item)
        text = " ".join(x["word"] for x in seg_words).strip()
        if not text:
            text = (seg.text or "").strip()
        if not text:
            continue
        segments.append({"start": round(float(seg.start) + offset, 3),
                         "end": round(float(seg.end) + offset, 3), "text": text})


def _load_model(model_size, device, compute_type):
    from faster_whisper import WhisperModel
    import multiprocessing
    threads = max(2, (multiprocessing.cpu_count() or 4) // 2)
    return WhisperModel(model_size, device=device, compute_type=compute_type,
                        cpu_threads=threads)


def _transcribe_with_model(model, media, language=None, degraded=False):
    seg_iter, info = model.transcribe(
        str(media),
        word_timestamps=True,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 1500 if degraded else 500},
        beam_size=1 if degraded else 5,
        language=language,
        initial_prompt=None,
        condition_on_previous_text=False,
    )
    words, segments = [], []
    _collect(seg_iter, 0.0, words, segments)
    return {
        "language": getattr(info, "language", None) or language or "unknown",
        "words": words,
        "segments": segments,
    }


def transcribe_span(media_path, t0, t1, model_size="small", language=None,
                    device="cpu", compute_type="int8"):
    """Transcribe ONLY the [t0, t1) audio window, times shifted to absolute video.

    Full-movie mode: a 2-hour ASR is out of budget, so the caller transcribes
    just the montage feature zones (a few minutes around the selected shots).
    The source wav is cut with ffmpeg (-ss/-t) and fed to the SAME hang-proof
    chunk worker used by transcribe(), with the offset making every word/segment
    timestamp absolute so the result can be merged into the whole-video
    transcript JSON unchanged.
    """
    media_path = Path(media_path)
    t0 = max(0.0, float(t0))
    finfo = C.ffprobe(media_path)
    total = float(finfo["duration"])
    t1 = min(float(t1), total - 0.2)                     # keep clear of EOF muxing
    if t1 - t0 < 1.0:
        raise RuntimeError("transcribe_span: window too small (%.2f..%.2f)"
                           % (t0, t1))
    wdir = media_path.parent
    wav = wdir / ("span_%d_%d.wav" % (int(t0), int(t1)))
    jout = wav.with_suffix(".json")
    if not wav.exists():
        C.log("[transcribe] extracting span wav %.0f..%.0f (%.1f min)"
              % (t0, t1, (t1 - t0) / 60.0))
        C.must_run(["ffmpeg", "-y", "-loglevel", "error",
                    "-ss", "%.3f" % t0, "-t", "%.3f" % (t1 - t0),
                    "-i", str(media_path),
                    "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                    str(wav)], capture=True, timeout=600)
    _transcribe_one_chunk(wav, jout, model_size, language, device, compute_type,
                          t0)
    data = json.loads(jout.read_text(encoding="utf-8"))
    return {
        "language": data.get("language") or language or "unknown",
        "duration": total,
        "words": data["words"],
        "segments": data["segments"],
        "span": [round(t0, 3), round(t1, 3)],
    }


def transcribe(media_path, model_size="small", language=None, device="cpu",
               compute_type="int8"):
    """Return {"language", "duration", "words", "segments"} covering the whole video.

    Long inputs are transcribed in resumable, hang-proof 5-minute chunks stored
    next to the media file (transcript_chunks/). Short inputs use a single pass.
    """
    media_path = Path(media_path)
    finfo = C.ffprobe(media_path)
    total = finfo["duration"]
    if total <= 2 * CHUNK_SEC:
        C.log("Transcribing FULL audio: %s" % media_path)
        model = _load_model(model_size, device, compute_type)
        res = _transcribe_with_model(model, media_path, language)
        return {"language": res["language"], "duration": total,
                "words": res["words"], "segments": res["segments"]}

    return _transcribe_chunked(model_size, media_path, total, language, device,
                               compute_type)


def _transcribe_chunked(model_size, media_path, total, language, device,
                        compute_type):
    """Resumable + hang-proof chunked transcription (worker subprocesses)."""
    ckpt = media_path.parent / "transcript_chunks"
    ckpt.mkdir(parents=True, exist_ok=True)

    audio = ckpt / "audio16k.wav"
    if not audio.exists():
        C.log("Extracting 16 kHz mono audio (%.1f min)..." % (total / 60.0))
        C.must_run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(media_path),
                    "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                    str(audio)], capture=True, timeout=1800)

    seg_files = sorted(ckpt.glob("chunk_*.wav"))
    if not seg_files:
        C.log("Splitting into %.0f-minute chunks..." % (CHUNK_SEC / 60.0))
        C.must_run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(audio),
                    "-f", "segment", "-segment_time", str(int(CHUNK_SEC)),
                    "-c:a", "copy", str(ckpt / "chunk_%03d.wav")],
                   capture=True, timeout=1800)
        seg_files = sorted(ckpt.glob("chunk_*.wav"))

    n = len(seg_files)
    C.log("Transcribing FULL audio in %d chunk(s): %s" % (n, media_path))
    detected = language
    offset = 0.0
    for i, spath in enumerate(seg_files):
        cpfile = ckpt / ("chunk_%03d.json" % i)
        if not cpfile.exists():
            _transcribe_one_chunk(spath, cpfile, model_size, detected, device,
                                  compute_type, offset)
        data = json.loads(cpfile.read_text(encoding="utf-8"))
        detected = detected or data.get("language")
        C.log("  chunk %d/%d ready (%d words, offset %.0fs)"
              % (i + 1, n, len(data["words"]), offset))
        offset += C.ffprobe(spath)["duration"]

    words, segments = [], []
    for i, _ in enumerate(seg_files):
        data = json.loads((ckpt / ("chunk_%03d.json" % i)).read_text(encoding="utf-8"))
        words.extend(data["words"])
        segments.extend(data["segments"])
    return {
        "language": detected or language or "unknown",
        "duration": total,
        "words": words,
        "segments": segments,
    }


def _transcribe_one_chunk(spath, cpfile, model_size, detected, device,
                          compute_type, offset):
    """Isolated worker + hard timeout + one degraded retry. Never hangs."""
    last_err = None
    for attempt in range(1, CHUNK_RETRIES + 1):
        degraded = attempt >= 2
        cmd = [sys.executable, str(Path(__file__).resolve()),
               "--chunk", str(spath), "--out", str(cpfile) + ".tmp",
               "--model", model_size, "--device", device,
               "--compute", compute_type, "--offset", "%.3f" % offset]
        if degraded:
            cmd.append("--degraded")
        if detected:
            cmd += ["--lang", str(detected)]
        t0 = time.time()
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace",
                                  timeout=CHUNK_TIMEOUT_S,
                                  stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            last_err = "chunk worker timed out after %ds (attempt %d)" % (
                CHUNK_TIMEOUT_S, attempt)
            C.log("[transcribe] %s" % last_err)
            continue
        if proc.returncode != 0:
            last_err = "chunk worker failed (attempt %d): %s" % (
                attempt, ((proc.stdout or "") + (proc.stderr or ""))[-400:])
            C.log("[transcribe] %s" % last_err)
            continue
        tmp = Path(str(cpfile) + ".tmp")
        if not tmp.exists():
            last_err = "chunk worker produced no output (attempt %d)" % attempt
            C.log("[transcribe] %s" % last_err)
            continue
        tmp.replace(cpfile)
        C.log("[transcribe] chunk done in %.0fs (attempt %d%s)"
              % (time.time() - t0, attempt, ", degraded" if degraded else ""))
        return
    raise RuntimeError("transcription chunk %s unusable after %d attempts (%s)"
                       % (spath.name, CHUNK_RETRIES, last_err))


def _worker_main():
    """Chunk worker: python vf_transcribe.py --chunk file.wav --out out.json ..."""
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--chunk", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default="small")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--compute", default="int8")
    ap.add_argument("--lang", default=None)
    ap.add_argument("--offset", type=float, default=0.0)
    ap.add_argument("--degraded", action="store_true")
    a = ap.parse_args()
    model = _load_model(a.model, a.device, a.compute)
    res = _transcribe_with_model(model, Path(a.chunk),
                                 language=a.lang, degraded=a.degraded)
    # shift chunk-local times to ABSOLUTE video times (checkpoint contract,
    # compatible with the legacy in-process checkpoints)
    off = float(a.offset or 0.0)
    for w in res["words"]:
        w["start"] = round(w["start"] + off, 3)
        w["end"] = round(w["end"] + off, 3)
    for s in res["segments"]:
        s["start"] = round(s["start"] + off, 3)
        s["end"] = round(s["end"] + off, 3)
    Path(a.out).write_text(json.dumps({
        "chunk": int(Path(a.chunk).stem.split("_")[1]),
        "media": Path(a.chunk).name,
        "offset": round(off, 3),
        "language": res["language"],
        "words": res["words"],
        "segments": res["segments"],
    }, ensure_ascii=False), encoding="utf-8")


def save(transcript, outdir):
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "transcript.json").write_text(json.dumps(transcript, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = []
    for seg in transcript["segments"]:
        mm, ss = divmod(int(seg["start"]), 60)
        lines.append("[%02d:%02d] %s" % (mm, ss, seg["text"]))
    (outdir / "transcript.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return outdir / "transcript.json"


if __name__ == "__main__":
    _worker_main()
