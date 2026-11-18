"""Recover word timings from the existing voice track, rebuild captions, re-render.

Fixes the merged-word caption glitch without re-running TTS or the LLM:
faster-whisper re-transcribes voice.mp3 with word timestamps, the captions.ass
is rebuilt, and final_short.mp4 is re-rendered with identical settings.
"""
import re
from pathlib import Path

import vf_captions
import vf_common as C
import vf_edit


def _normalize_words(words):
    """Fix whisper artifacts on clean TTS audio: glued 'creator,inspired' and
    orphan fragments like '-day' split away from '30'."""
    fixed = []
    for w in words:
        tok = w["text"]
        if tok.startswith(("-", "'")) and fixed:
            prev = fixed[-1]
            prev["text"] += tok
            prev["dur"] = max(0.08, (prev["start"] + prev["dur"]) - prev["start"])
            prev["dur"] = w["start"] + w["dur"] - prev["start"]
            continue
        parts = re.findall(r"[^,]+,?", tok) if "," in tok else [tok]
        if len(parts) <= 1:
            fixed.append(w)
            continue
        # only split when it is a glue like 'creator,inspired' (no space)
        if any(" " in p for p in parts):
            fixed.append(w)
            continue
        total = sum(len(p) for p in parts) or 1
        t = w["start"]
        for p in parts:
            d = w["dur"] * (len(p) / total)
            fixed.append({"text": p, "start": round(t, 3), "dur": round(d, 3)})
            t += d
    return fixed

OUT = Path("output/UNP03fDSj1U")
T0 = 0.6
DUR = 48.2


def main():
    from faster_whisper import WhisperModel
    C.log("Recovering word timings from voice.mp3 (whisper small)...")
    model = WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=4)
    segs, _info = model.transcribe(str(OUT / "voice.mp3"), word_timestamps=True, language="en")
    words = []
    for seg in segs:
        for w in (seg.words or []):
            tok = (w.word or "").strip()
            if tok:
                words.append({"text": tok, "start": float(w.start),
                              "dur": max(0.08, float(w.end) - float(w.start))})
    words = _normalize_words(words)
    C.log("recovered %d words" % len(words))
    glued = [w for w in words if " " in w["text"]]
    if glued:
        C.log("WARNING: %d tokens still contain spaces: %s" % (len(glued), glued[:3]))
    cap_words = [{"display": w["text"], "start": T0 + w["start"],
                  "end": T0 + w["start"] + max(w["dur"], 0.14)} for w in words]
    n = vf_captions.write_ass(cap_words, OUT / "captions.ass")
    C.log("captions.ass rebuilt: %d events" % n)
    C.log("Re-rendering final short...")
    vf_edit.render_final(OUT / "clip.mp4", OUT / "music.wav", OUT / "voice.mp3",
                         OUT / "final_short.mp4", DUR, layout="blur", fps=30,
                         orig_vol=0.10, mus_vol=0.16, vo_delay=T0)
    C.log("RERENDER DONE")


if __name__ == "__main__":
    main()
