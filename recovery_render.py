"""Recovery: render the final short + packaging from existing intermediates.

Used when the main pipeline was interrupted during STEP 9/10. Everything heavy
(download, transcription, LLM analysis, TTS, music, captions, cut) is already
on disk - this script only re-renders final_short.mp4 and writes the packaging
files + report.
"""
import argparse
import json
from pathlib import Path

import vf_analyze
import vf_common as C
import vf_edit
import vf_meta

OUT = Path("output/UNP03fDSj1U")
META = {
    "id": "UNP03fDSj1U",
    "title": "Try something new for 30 days - Matt Cutts",
    "channel": "TED-Ed",
    "duration": 207.26,
    "webpage_url": "https://www.youtube.com/watch?v=UNP03fDSj1U",
    "upload_date": "",
}


def main():
    transcript = json.loads((OUT / "transcript.json").read_text(encoding="utf-8"))
    moment = {
        "start": 0.0, "end": 48.2, "score": 100.0,
        "reasons": ["LLM visual analysis: strongest hook + standalone story arc"],
        "reason": "LLM visual analysis pick (score 100)",
        "hook": "", "sentence_start": True, "sentence_end": True, "text": "",
    }
    moment["text"] = vf_analyze._clean_text(" ".join(
        s["text"] for s in transcript["segments"]
        if s["end"] >= moment["start"] and s["start"] <= moment["end"]))
    dur = moment["end"] - moment["start"]

    final = OUT / "final_short.mp4"
    if not final.exists() or C.ffprobe(final)["duration"] < dur - 1.0:
        if final.exists():
            final.unlink()
        C.log("Rendering final short (detached run)...")
        vf_edit.render_final(OUT / "clip.mp4", OUT / "music.wav", OUT / "voice.mp3",
                             final, dur, layout="blur", fps=30,
                             orig_vol=0.10, mus_vol=0.16, vo_delay=0.6)
        C.log("Render done: %s" % final)
    else:
        C.log("final_short.mp4 already valid - skipping render")

    cpath = OUT / "commentary.txt"
    if cpath.exists() and cpath.read_text(encoding="utf-8").strip():
        commentary = cpath.read_text(encoding="utf-8").strip()
    else:
        commentary = ('Ever felt stuck in a rut? This creator, inspired by Morgan Spurlock, found a '
                      'simple solution: the 30-day challenge. As he puts it, "30 days is just about the '
                      'right amount of time to add a new habit or subtract a habit." What could you '
                      'change in a month?')
    cpath.write_text(commentary + "\n", encoding="utf-8")

    C.log("Packaging (LLM if a valid key is set)...")
    pack = vf_meta.packaging(moment, META["title"], api="auto")
    (OUT / "title.txt").write_text(pack["title"] + "\n", encoding="utf-8")
    (OUT / "description.txt").write_text(pack["description"] + "\n", encoding="utf-8")
    (OUT / "tags.txt").write_text(pack["tags"] + "\n", encoding="utf-8")
    (OUT / "comment.txt").write_text(pack["comment"] + "\n", encoding="utf-8")
    analysis = {"video": META, "engine": "llm", "ranked": [moment], "chosen": moment,
                "commentary": commentary, "packaging": pack}
    (OUT / "analysis.json").write_text(json.dumps(analysis, ensure_ascii=False, indent=2),
                                       encoding="utf-8")

    import bot as B
    voice_dur = C.ffprobe(OUT / "voice.mp3")["duration"]
    args = argparse.Namespace(url=META["webpage_url"], out="output", min_sec=30.0, max_sec=58.0,
                              layout="blur", highlight="alternate",
                              voice="en-US-AndrewMultilingualNeural", rate="-4%", pitch="-3Hz",
                              music="built", music_volume=0.16, original_volume=0.10,
                              model="small", language=None, api="auto", candidate=1,
                              font_size=58, marginv=340, t0=0.6, fps=30,
                              cookies_from_browser=None, cookies=None, keep_work=True)
    B.write_report(OUT, META, analysis, moment, commentary, pack, args, dur, voice_dur)
    C.log("RECOVERY DONE")


if __name__ == "__main__":
    main()
