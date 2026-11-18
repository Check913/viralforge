"""Download a YouTube video IN FULL with yt-dlp (never partial, best <=1080p mp4)."""
import json
import sys
from pathlib import Path

import vf_common as C

# Best video <=1080p + best audio, merged to mp4, with robust fallbacks.
FMT = "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/bv*[height<=1080]+ba/b"


def probe(url, extra=None):
    """Fetch metadata without downloading."""
    cmd = C.ytdlp_cmd() + ["--no-playlist", "--no-warnings", "-J", url] + (extra or [])
    code, out = C.run(cmd, capture=True, timeout=240)
    if code != 0:
        raise RuntimeError("yt-dlp metadata probe failed:\n" + (out or "")[-2500:])
    line = out.strip().splitlines()[-1]
    meta = json.loads(line)
    return {
        "id": meta.get("id") or "video",
        "title": meta.get("title") or "(untitled)",
        "channel": meta.get("channel") or meta.get("uploader") or "",
        "duration": float(meta.get("duration") or 0.0),
        "webpage_url": meta.get("webpage_url") or url,
        "upload_date": meta.get("upload_date") or "",
    }


def download(url, outdir, extra=None):
    """Download the FULL video to outdir/source.mp4 (best <=1080p)."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    tmpl = str(outdir / "source.%(ext)s")
    cmd = C.ytdlp_cmd() + [
        "--no-playlist",
        "-f", FMT,
        "--merge-output-format", "mp4",
        "--no-progress",
        "--newline",
        "-o", tmpl,
        url,
    ] + (extra or [])
    code, out = C.run(cmd, capture=True, timeout=7200)
    if code != 0:
        raise RuntimeError("yt-dlp download failed:\n" + (out or "")[-3500:])
    src = outdir / "source.mp4"
    if not src.exists():
        cands = sorted(outdir.glob("source.*"))
        if not cands:
            raise RuntimeError("download finished but produced no file")
        src = cands[0]
    return src
