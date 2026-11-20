"""Download a YouTube video IN FULL with yt-dlp (never partial, best <=1080p mp4).

Datacenter resiliency: GitHub Actions IPs frequently hit YouTube's
"Sign in to confirm you're not a bot" wall on the default web client.
Every network step (probe, download) walks a player-client ladder
(default -> android_vr -> tv_simply -> android -> tv), carries optional
logged-in cookies (YT_COOKIES_FILE) and the bgutil PO-token provider
(VF_POT_SERVER_HOME, wired globally in vf_common.ytdlp_cmd) before
giving up, so one blocked client never kills the run.
"""
import json
import sys
from pathlib import Path

import vf_common as C

# Best video <=1080p + best audio, merged to mp4, with robust fallbacks.
FMT = "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/bv*[height<=1080]+ba/b"

# Player-client ladder: each entry is (label, extractor-args or None).
# yt-dlp issue #17389 (updated 2026-11-19): tv_downgraded (the default
# client for logged-in sessions) returns UNPLAYABLE "The page needs to be
# reloaded" and web is SABR-only with cookies -> no formats. The canonical
# workaround is player_client=default,web_embedded. android_vr needs NO PO
# token; tv_simply/android get tokens via the bgutil provider when built.
_CLIENTS = [
    ("default+web_embedded", "youtube:player_client=default,web_embedded"),
    ("default", None),
    ("android_vr", "youtube:player_client=android_vr"),
    ("tv_simply", "youtube:player_client=tv_simply"),
    ("android", "youtube:player_client=android"),
    ("tv", "youtube:player_client=tv"),
]


def _cmds(base, extra=None):
    """One command per player client, extractor-args inserted before extras."""
    out = []
    for label, fam in _CLIENTS:
        cmd = list(base)
        if fam:
            cmd += ["--extractor-args", fam]
        cmd += list(extra or [])
        out.append((label, cmd))
    return out


def _is_client_cmd(cmd):
    return len(cmd) >= 2 and cmd[-2] == "--extractor-args"


def probe(url, extra=None):
    """Fetch metadata without downloading (player-client ladder)."""
    base = C.ytdlp_cmd() + ["--no-playlist", "--no-warnings", "-J", url]
    last = ""
    for label, cmd in _cmds(base, extra):
        code, out = C.run(cmd, capture=True, timeout=240)
        if code != 0:
            last = (out or "")[-800:]
            # Log EVERY client's error: the ladder's last client masks the
            # real cause of earlier attempts otherwise.
            C.log("[download] probe failed (%s client, exit %s): %s"
                  % (label, code, " | ".join(l.strip() for l in last.splitlines()
                                             if "ERROR" in l or "WARNING" in l)[:400]))
            continue
        try:
            meta = json.loads(out.strip().splitlines()[-1])
            return {
                "id": meta.get("id") or "video",
                "title": meta.get("title") or "(untitled)",
                "channel": meta.get("channel") or meta.get("uploader") or "",
                "duration": float(meta.get("duration") or 0.0),
                "webpage_url": meta.get("webpage_url") or url,
                "upload_date": meta.get("upload_date") or "",
            }
        except Exception as exc:  # noqa: BLE001
            last = "%s\nparse error: %s" % ((out or "")[-800:], exc)
            C.log("[download] probe unparsable (%s client)" % label)
    raise RuntimeError("yt-dlp metadata probe failed on every player client:\n" + last)


def download(url, outdir, extra=None):
    """Download the FULL video to outdir/source.mp4 (best <=1080p)."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    tmpl = str(outdir / "source.%(ext)s")
    base = C.ytdlp_cmd() + [
        "--no-playlist",
        "-f", FMT,
        "--merge-output-format", "mp4",
        "--no-progress",
        "--newline",
        "-o", tmpl,
        url,
    ]
    last = ""
    for label, cmd in _cmds(base, extra):
        code, out = C.run(cmd, capture=True, timeout=7200)
        src = outdir / "source.mp4"
        if code == 0 and src.exists():
            return src
        if code == 0:
            cands = sorted(outdir.glob("source.*"))
            if cands:
                return cands[0]
        last = (out or "")[-3500:]
        C.log("[download] attempt failed (%s client, exit %s): %s"
              % (label, code, " | ".join(l.strip() for l in last.splitlines()
                                         if "ERROR" in l or "WARNING" in l)[:400]))
        # Drop partial fragments so the next client starts clean.
        for p in outdir.glob("source.*"):
            try:
                p.unlink()
            except OSError:
                pass
    raise RuntimeError("yt-dlp download failed on every player client:\n" + last)
