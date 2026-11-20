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

# Player-client ladder: each entry is
# (label, extractor-args or None, anon, fmt_override or None).
# yt-dlp issue #17389 (updated 2026-11-19): tv_downgraded (the default
# client for logged-in sessions) returns UNPLAYABLE "The page needs to be
# reloaded" and web is SABR-only with cookies -> no https media formats.
# Two answers layered on top of player_client=default,web_embedded:
# 1. SABR (experimental): extractor-arg formats=duplicate re-exposes the
#    SABR-stream formats YouTube already serves to the authenticated web
#    session; the SABR downloader (protocol=sabr) fetches them in full.
#    Built against yt-dlp nightly 2026.11.19 (PR #13515 design).
# 2. android_vr/android/ios must NOT receive account cookies (yt-dlp
#    PO-token wiki: cookies break them) -> those run ANON (--cookies
#    stripped). tv_simply is the OPPOSITE: it accepts cookies AND still
#    serves plain https formats AND takes PO tokens from bgutil - it is
#    the FIRST ladder rung (verified locally with this account's cookies:
#    full 1080p https list, 2026-11-20).
# 3. SABR via the ytse plugin (youtube:formats=sabr): cookie-authed web
#    clients pass auth in CI but expose ONLY SABR streams; ytse downloads
#    them end-to-end. Requires yt-dlp-ytse (installed in the CI workflow).
_CLIENTS = [
    ("tv_simply", "youtube:player_client=tv_simply", False, None),
    ("sabr-ytse",
     "youtube:formats=sabr;player_client=default,web_embedded", False, None),
    ("default+web_embedded", "youtube:player_client=default,web_embedded",
     False, None),
    ("default", None, False, None),
    ("mweb", "youtube:player_client=mweb", False, None),
    # anon variants: these clients must NOT receive account cookies.
    ("android_vr", "youtube:player_client=android_vr", True, None),
    ("android", "youtube:player_client=android", True, None),
    ("ios", "youtube:player_client=ios", True, None),
    ("tv", "youtube:player_client=tv", False, None),
]


def _cmds(base, extra=None):
    """One command per player client, extractor-args inserted before extras.

    Anon entries have the global --cookies pair stripped: those clients
    must never receive account cookies (yt-dlp docs: cookies break them).
    """
    out = []
    for label, fam, anon, fmt_over in _CLIENTS:
        cmd = list(base)
        if anon and "--cookies" in cmd:
            i = cmd.index("--cookies")
            del cmd[i:i + 2]
        if fam:
            cmd += ["--extractor-args", fam]
        if fmt_over:
            cmd += ["-f", fmt_over]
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
