"""Full-video transcription with word-level timestamps (faster-whisper, local, free).

The ENTIRE audio track is transcribed - nothing is skipped, sampled or truncated.

For long videos (>10 min) transcription runs in ~5-minute chunks with a JSON
checkpoint after each one (transcript_chunks/chunk_NNN.json). If the process is
interrupted (power, reboot, crash), relaunching the pipeline resumes at the last
completed chunk instead of starting over.
"""
import json
from pathlib import Path

import vf_common as C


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


def transcribe(media_path, model_size="small", language=None, device="cpu",
               compute_type="int8"):
    """Return {"language", "duration", "words", "segments"} covering the whole video.

    Long inputs are transcribed in resumable 5-minute chunks stored next to the
    media file (transcript_chunks/). Short inputs use a single pass.
    """
    from faster_whisper import WhisperModel

    import multiprocessing
    threads = max(2, (multiprocessing.cpu_count() or 4) // 2)
    C.log("Loading whisper model '%s' (%s/%s)..." % (model_size, device, compute_type))
    model = WhisperModel(model_size, device=device, compute_type=compute_type, cpu_threads=threads)

    media_path = Path(media_path)
    finfo = C.ffprobe(media_path)
    total = finfo["duration"]
    chunk_sec = 300.0
    if total > 2 * chunk_sec:
        return _transcribe_chunked(model, media_path, total, chunk_sec, language, threads)

    C.log("Transcribing FULL audio: %s" % media_path)
    segments_iter, info = model.transcribe(
        str(media_path),
        word_timestamps=True,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        beam_size=5,
        language=language,
        condition_on_previous_text=True,
    )
    words = []
    segments = []
    _collect(segments_iter, 0.0, words, segments)
    return {
        "language": getattr(info, "language", None) or language or "unknown",
        "duration": total,
        "words": words,
        "segments": segments,
    }


def _transcribe_chunked(model, media_path, total, chunk_sec, language, threads):
    """Resumable chunked transcription with per-chunk JSON checkpoints."""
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
        C.log("Splitting into %.0f-minute chunks..." % (chunk_sec / 60.0))
        C.must_run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(audio),
                    "-f", "segment", "-segment_time", str(int(chunk_sec)),
                    "-c:a", "copy", str(ckpt / "chunk_%03d.wav")],
                   capture=True, timeout=1800)
        seg_files = sorted(ckpt.glob("chunk_*.wav"))

    n = len(seg_files)
    C.log("Transcribing FULL audio in %d chunk(s): %s" % (n, media_path))
    words = []
    segments = []
    detected = language
    offset = 0.0
    prev_tail = ""
    for i, spath in enumerate(seg_files):
        cpfile = ckpt / ("chunk_%03d.json" % i)
        if cpfile.exists():
            data = json.loads(cpfile.read_text(encoding="utf-8"))
            words.extend(data["words"])
            segments.extend(data["segments"])
            detected = detected or data.get("language")
            C.log("  chunk %d/%d - checkpoint reused (%.0fs+)" % (i + 1, n, offset))
        else:
            seg_iter, cinfo = model.transcribe(
                str(spath),
                word_timestamps=True,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 500},
                beam_size=5,
                language=detected if detected else None,
                initial_prompt=prev_tail if prev_tail else None,
                condition_on_previous_text=False,
            )
            nw, ns = len(words), len(segments)
            _collect(seg_iter, offset, words, segments)
            if detected is None:
                detected = getattr(cinfo, "language", None)
            cpfile.write_text(json.dumps({
                "chunk": i, "media": media_path.name, "offset": round(offset, 3),
                "language": detected,
                "words": words[nw:], "segments": segments[ns:],
            }, ensure_ascii=False), encoding="utf-8")
            C.log("  chunk %d/%d transcribed (%d words so far)" % (i + 1, n, len(words)))
        cdur = C.ffprobe(spath)["duration"]
        seg_text = segments[-1]["text"] if segments else ""
        prev_tail = " ".join(seg_text.split()[-20:])[-200:]
        offset += cdur
    return {
        "language": detected or language or "unknown",
        "duration": total,
        "words": words,
        "segments": segments,
    }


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
