"""Download a YouTube video IN FULL (never partial, best <=1080p mp4).

Two independent layers, tried in this order:
1. vf_fetch (TRUE multi-backend scraping): Invidious/Piped instances do
   the YouTube extraction from THEIR IPs and hand out googlevideo URLs;
   we only run plain HTTP range downloads + ffmpeg merge. Immune to the
   datacenter bot-check because YouTube never sees our IP for extraction.
2. yt-dlp player-client ladder (tv_simply -> default+web_embedded -> ...)
   with optional cookies (YT_COOKIES_FILE) and the bgutil PO-token
   provider (VF_POT_SERVER_HOME, wired in vf_common.ytdlp_cmd), with
   anon variants for clients that reject cookies.
"""
import json
import re
import sys
from pathlib import Path

import vf_common as C

try:  # optional at import time: never break the yt-dlp path
    import vf_fetch as _FETCH
except Exception:  # noqa: BLE001
    _FETCH = None


def _video_id(url):
    m = re.search(r"(?:[?&]v=|youtu\.be/|/shorts/|/embed/)([A-Za-z0-9_-]{11})",
                  str(url))
    return m.group(1) if m else None

# Best video <=1080p + best audio, merged to mp4, with robust fallbacks.
FMT = "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/bv*[height<=1080]+ba/b"

# v6 QUALITE MAX: une source 4K est enfin exploitable. Pourquoi ca compte :
# le Short est un recadrage 9:16 d'une frame 16:9, donc on ne garde que
# ~56 % de la largeur. Un film 1080p ne donne que 607x1080 de pixels utiles
# (sous la norme Shorts 1080x1920), un 2160p donne 1215x2160. Mais un long
# metrage 4K de 2 h peut peser 20+ Go et faire exploser le disque du runner :
# chaque palier est donc borne par filesize et retombe sur 1440/1080 au lieu
# d'echouer.
_SIZE_CAP = {2160: "[filesize<7000M]", 1440: "[filesize<6000M]"}


def _fmt(height):
    """Echelle de formats du meilleur au plus sur, bornee en taille."""
    h = max(360, int(height or 1080))
    tiers = [t for t in (2160, 1440, 1080, 720) if t <= h] or [h]
    parts = []
    for t in tiers:
        cap = _SIZE_CAP.get(t, "")
        parts.append("bv*[height<=%d][ext=mp4]%s+ba[ext=m4a]" % (t, cap))
        parts.append("bv*[height<=%d]%s+ba" % (t, cap))
    parts.append("b[height<=%d]" % tiers[-1])
    parts.append("b")
    return "/".join(parts)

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
#    stripped). tv_simply belongs to the SAME anon bucket as of nightly
#    2026.11.19: it is SKIPPED when cookies are set ("Skipping client
#    tv_simply since it does not support cookies") -> run ANON; anonymous
#    it still serves plain https formats and takes PO tokens from bgutil
#    (full 1080p https list verified 2026-11-20).
# 3. SABR via the ytse plugin (youtube:formats=sabr): cookie-authed web
#    clients pass auth in CI but expose ONLY SABR streams; ytse downloads
#    them end-to-end. Requires yt-dlp-ytse (installed in the CI workflow).
_CLIENTS = [
    ("tv_simply", "youtube:player_client=tv_simply", True, None),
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
    """Fetch metadata without downloading (backends first, yt-dlp ladder)."""
    vid = _video_id(url)
    if _FETCH is not None and vid:
        try:
            meta = _FETCH.probe_metadata(vid)
            C.log("[download] probe via backends OK: %s" % meta["title"][:60])
            return meta
        except Exception as exc:  # noqa: BLE001
            C.log("[download] probe backends KO: %s" % str(exc)[:160])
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
                # v5.1: YouTube Most-Replayed audience signal + probe height
                # (image-quality floor). Empty/0 when the backend lacks them.
                "heatmap": meta.get("heatmap") or [],
                "height": int(float(meta.get("height") or 0)),
            }
        except Exception as exc:  # noqa: BLE001
            last = "%s\nparse error: %s" % ((out or "")[-800:], exc)
            C.log("[download] probe unparsable (%s client)" % label)
    raise RuntimeError("yt-dlp metadata probe failed on every player client:\n" + last)


def download(url, outdir, extra=None, height=1080):
    """Download the FULL video to outdir/source.mp4 (best <=height).

    `height` plafonne les DEUX couches (fetch multi-backends et echelle de
    formats yt-dlp). 2160 = 4K (recadrage 9:16 natif), 1080 = repli.
    """
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    height = int(height)
    # Couche 1 : vrai scraping multi-backends (immunise contre le bot-check
    # datacenter : l'extraction se fait sur les IP des instances).
    vid = _video_id(url)
    if _FETCH is not None and vid:
        try:
            src = _FETCH.multi_backend_download(vid, outdir, max_height=height)
            if src and Path(src).exists():
                return Path(src)
        except Exception as exc:  # noqa: BLE001
            C.log("[download] backends KO -> passage yt-dlp: %s" % str(exc)[:200])
    # Couche 2 : echelle de clients yt-dlp.
    fmt = _fmt(height)
    C.log("[download] format ladder cap %dp: %s" % (height, fmt[:180]))
    tmpl = str(outdir / "source.%(ext)s")
    base = C.ytdlp_cmd() + [
        "--no-playlist",
        "-f", fmt,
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
