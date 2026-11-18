"""Surgical finalize for FuJj5F9FmuQ: re-run ONLY the STEP 10 packaging.

Everything else (transcript, analysis, TTS, captions, final render) is already
done and is NOT touched. If the LLM packaging fails again, the existing
heuristic texts are kept and nothing is modified.
"""
import json
import os
import sys
from argparse import Namespace
from pathlib import Path

import vf_common as C
import vf_meta
import bot

VID = sys.argv[1] if len(sys.argv) > 1 else "FuJj5F9FmuQ"
OUTDIR = Path("output") / VID


def load_key():
    """Load the Gemini key from key files FIRST, then env as last resort.

    The host has a stale system-wide GEMINI_API_KEY (39-char 'AIz...' key,
    rejected as API_KEY_INVALID), so env must never take priority over the
    known-good 'AQ.' key file. Never prints the key."""
    candidates = (Path("gemini_key.txt"), Path("C:/temp/viralforge/gemini_key.txt"))
    for cand in candidates:
        try:
            txt = cand.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        key = ""
        for line in txt.splitlines():
            line = line.strip().strip('"').strip("'")
            if not line or line.startswith("#"):
                continue
            if "=" in line and line.split("=", 1)[0].strip().upper().startswith("GEMINI"):
                line = line.split("=", 1)[1].strip().strip('"').strip("'")
            key = line
            break
        if key:
            os.environ["GEMINI_API_KEY"] = key
            return key
    if os.environ.get("GEMINI_API_KEY"):
        return os.environ["GEMINI_API_KEY"]
    return ""


def main():
    analysis_path = OUTDIR / "analysis.json"
    analysis = json.loads(analysis_path.read_text(encoding="utf-8"))
    moment = analysis["chosen"]
    if not moment.get("text"):
        tr = json.loads((OUTDIR / "transcript.json").read_text(encoding="utf-8"))
        parts = [seg["text"] for seg in tr["segments"]
                 if seg["end"] >= moment["start"] and seg["start"] <= moment["end"]]
        import vf_analyze
        moment["text"] = vf_analyze._clean_text(" ".join(parts))
    video_title = analysis["video"]["title"]
    commentary = analysis["commentary"]

    key = load_key()
    if not key:
        C.log("NO GEMINI KEY FOUND - keeping existing packaging, nothing changed")
        return 2
    C.log("key loaded (%d chars) - re-running STEP 10 packaging through the LLM..." % len(key))
    try:
        pack = vf_meta.llm_packaging(moment, video_title)
    except Exception as exc:  # noqa: BLE001
        C.log("LLM packaging FAILED again: %s" % exc)
        C.log("keeping the existing heuristic texts - no file was modified")
        return 1

    C.log("LLM packaging OK:")
    C.log("  title:   %s" % pack["title"])
    C.log("  comment: %s" % pack["comment"])
    C.log("  tags:    %s..." % pack["tags"][:70])

    (OUTDIR / "title.txt").write_text(pack["title"] + "\n", encoding="utf-8")
    (OUTDIR / "description.txt").write_text(pack["description"] + "\n", encoding="utf-8")
    (OUTDIR / "tags.txt").write_text(pack["tags"] + "\n", encoding="utf-8")
    (OUTDIR / "comment.txt").write_text(pack["comment"] + "\n", encoding="utf-8")
    (OUTDIR / "commentary.txt").write_text(commentary + "\n", encoding="utf-8")

    analysis["packaging"] = pack
    analysis_path.write_text(json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8")

    settings = dict(analysis["settings"])
    settings.setdefault("candidate", 1)
    args = Namespace(**settings)
    voice_info = C.ffprobe(OUTDIR / "voice.mp3")
    dur = moment["end"] - moment["start"]
    bot.write_report(OUTDIR, analysis["video"], analysis, moment, commentary, pack, args, dur,
                     voice_info["duration"])
    C.log("texts + analysis.json packaging + report.md rewritten")
    C.log("DONE - packaging finalized for %s" % VID)
    return 0


if __name__ == "__main__":
    sys.exit(main())
