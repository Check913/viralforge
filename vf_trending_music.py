"""TRENDING background music for every ViralForge production.

User directive: EVERY produced video must carry a real, POPULAR background
song - the kind of track that is actually used across YouTube videos - so
viewers stay hooked. The narration (TTS voice) ALWAYS remains the loudest
element: the renderer side-chain ducks this music under the voice
(vf_edit._audio_chain), so the song only captivates, it never competes.

Sources (all creator-licensed, the exact catalog of "background music used
in YouTube videos"):
  1. ncs.io (NoCopyrightSounds) - the reference free-to-use music library on
     YouTube. Their /music page is a RANKED table with real popularity
     metrics per track: NCS downloads + Spotify plays. Direct MP3 download
     endpoint per track (and instrumental versions when published).
  2. NCS YouTube channel (yt-dlp, flat) - every entry carries view_count;
     the top-viewed uploads are the all-time most-used background tracks.
     Used when ncs.io is unreachable/changed (never let the bot die).
  3. Built-in synthesized bed (vf_music) - last-resort fallback.

Popularity ranking is real data, not guesses: spotify_plays + NCS downloads
(source 1), view_count (source 2).

Per-run behavior:
  - manifest cached in data/music_manifest.json (committed back by the CI
    like the rest of data/), rebuilt when older than manifest_max_age_days;
  - rotation via data/used_music.json (a track is not reused for
    rotate_days), so each publication gets a DIFFERENT popular song;
  - audio cached in assets/music_library/ (git-ignored) as original MP3 +
    a .start.json sidecar holding the measured leading-silence offset;
  - the copy placed into the run outdir keeps the mixer interface unchanged.
"""
import html
import json
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

import vf_common as C

MANIFEST_FILE = "data/music_manifest.json"
USED_FILE = "data/used_music.json"
CACHE_DIR = "assets/music_library"

_NCS_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

# ncs.io default /music listing ships a ranked table (header + tracks).
_ROW_DIV = re.compile(r'<div[^>]+class="lrow(?=[\s"])')


# ----------------------------------------------------------------------------
# Source 1: ncs.io ranked listing
# ----------------------------------------------------------------------------

def _int_from(txt):
    try:
        return int(str(txt).replace(",", "").strip())
    except (TypeError, ValueError):
        return 0


def _ncs_parse_rows(page_html):
    """Parse the ncs.io ranked track table into dicts ([] on any change)."""
    rows = []
    starts = [m.start() for m in _ROW_DIV.finditer(page_html)]
    if len(starts) < 2:
        return rows
    for a, b in zip(starts, starts[1:] + [len(page_html)]):
        row = page_html[a:b]
        if "lrow-header" in row[:120]:
            continue
        slug = re.search(r'href="/api/download/([A-Za-z0-9_%-]+)"', row)
        title = re.search(r'class="t" href="/[^"]*">([^<]+)</a>', row)
        if not (slug and title):
            continue
        artists = re.findall(r'href="/artist/[^"]*">([^<]+)</a>', row)
        dl = re.search(r'aria-label="([\d,]+) NCS downloads"', row)
        sp = re.search(r'aria-label="([\d,]+) Spotify plays', row)
        genre = re.search(r'class="gc"[^>]*>([^<]+)</span><i>([^<]*)</i>', row)
        ln = re.search(r'class="lrow-len">([\d:]+)<', row)
        dur = 0.0
        if ln:
            bits = [float(x) for x in ln.group(1).split(":") if x != ""]
            for x in bits:
                dur = dur * 60.0 + x
        rows.append({
            "key": "ncs:" + slug.group(1).lower(),
            "source": "ncs",
            "slug": slug.group(1),
            "title": html.unescape(title.group(1)).strip(),
            "artists": [html.unescape(a).strip() for a in artists],
            "ncs_downloads": _int_from(dl.group(1)) if dl else 0,
            "spotify_plays": _int_from(sp.group(1)) if sp else 0,
            "genre": html.unescape(genre.group(1)) if genre else "",
            "mood": html.unescape(genre.group(2)) if genre else "",
            "duration": dur,
            "page_url": "https://ncs.io/" + slug.group(1),
        })
    return rows


def _ncs_fetch_top(cfg):
    """Scrape ncs.io and return popularity-ranked tracks ([] on failure)."""
    pacing = float(cfg.get("music", {}).get("request_pacing_s", 0.45))
    session = requests.Session()
    session.headers.update({
        "User-Agent": _NCS_UA,
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://ncs.io/",
    })
    page = session.get("https://ncs.io/music", timeout=25)
    page.raise_for_status()
    rows = _ncs_parse_rows(page.text)
    if not rows:
        return []
    # popularity = real usage signals (Spotify plays dominate the scale,
    # NCS downloads are the direct "creators put this in their video" signal)
    rows.sort(key=lambda r: -(r["spotify_plays"] + 400 * r["ncs_downloads"]))
    # enrich instrumental availability (best background under a narration):
    # one paced request per track page, capped by config.
    want = int(cfg.get("music", {}).get("max_tracks", 40))
    for r in rows[:want]:
        try:
            tp = session.get(r["page_url"], timeout=25)
            if tp.status_code == 200:
                inst = re.search(
                    r'href="(/api/download/[^"]+\?v=instrumental)"', tp.text)
                r["instrumental_url"] = (
                    "https://ncs.io" + inst.group(1)) if inst else ""
        except requests.RequestException:
            pass
        time.sleep(pacing)
    return rows[:want]


def _ncs_download(session, track, out_mp3, instrumental):
    """Download the NCS MP3 for a track (original or instrumental version)."""
    if instrumental and track.get("instrumental_url"):
        url = track["instrumental_url"]
    else:
        url = "https://ncs.io/api/download/" + track["slug"]
    resp = session.get(url, timeout=120, stream=True)
    resp.raise_for_status()
    ctype = (resp.headers.get("content-type") or "").lower()
    if "audio" not in ctype and "octet-stream" not in ctype:
        raise RuntimeError("ncs download not audio (%s)" % ctype)
    tmp = str(out_mp3) + ".part"
    with open(tmp, "wb") as fh:
        for chunk in resp.iter_content(65536):
            if chunk:
                fh.write(chunk)
    Path(tmp).replace(out_mp3)
    return url


# ----------------------------------------------------------------------------
# Source 2: NCS YouTube channel (yt-dlp flat), fallback when ncs.io fails
# ----------------------------------------------------------------------------

def _yt_channel_top(cfg, channel_url):
    """Flat-extract a channel's videos and return view-ranked tracks."""
    base = C.ytdlp_cmd() + [
        "--flat-playlist", "-J", "--no-warnings", channel_url]
    code, out = C.run(base, capture=True, timeout=300)
    if code != 0:
        return []
    try:
        data = json.loads(out.strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        return []
    entries = [e for e in (data.get("entries") or []) if e]
    out_rows = []
    for e in entries:
        try:
            views = float(e.get("view_count") or 0)
            dur = float(e.get("duration") or 0)
        except (TypeError, ValueError):
            continue
        if views <= 0 or dur < 60:
            continue
        out_rows.append({
            "key": "yt:" + str(e.get("id")),
            "source": "youtube",
            "video_id": e.get("id"),
            "title": str(e.get("title") or "(untitled)"),
            "artists": [],
            "views": int(views),
            "duration": dur,
            "page_url": "https://www.youtube.com/watch?v=" + str(e.get("id")),
        })
    out_rows.sort(key=lambda r: -r["views"])
    return out_rows[:int(cfg.get("music", {}).get("max_tracks", 40))]


# ----------------------------------------------------------------------------
# Manifest (cached, committed back by the CI)
# ----------------------------------------------------------------------------

def _manifest_path(root):
    return Path(root) / MANIFEST_FILE


def _used_path(root):
    return Path(root) / USED_FILE


def build_manifest(cfg, root, force=False):
    """Build (or refresh) the popularity-ranked music manifest."""
    root = Path(root)
    mpath = _manifest_path(root)
    max_age = float(cfg.get("music", {}).get("manifest_max_age_days", 14))
    if not force and mpath.exists():
        try:
            data = json.loads(mpath.read_text(encoding="utf-8"))
            age = time.time() - float(data.get("built_at_ts") or 0)
            if data.get("tracks") and age < max_age * 86400:
                return data["tracks"]
        except Exception:  # noqa: BLE001
            pass

    tracks, notes = [], []
    try:
        ncs = _ncs_fetch_top(cfg)
        if ncs:
            tracks += ncs
            C.log("[music] ncs.io OK: %d ranked tracks" % len(ncs))
        else:
            notes.append("ncs.io: no rows parsed")
    except Exception as exc:  # noqa: BLE001
        notes.append("ncs.io KO: %s" % str(exc)[:160])

    if not tracks:
        # fallback: NCS YouTube channel, ranked by real view counts
        chans = cfg.get("music", {}).get(
            "yt_source_channels", ["https://www.youtube.com/@NoCopyrightSounds/videos"])
        for chan in chans:
            try:
                yts = _yt_channel_top(cfg, chan)
            except Exception as exc:  # noqa: BLE001
                yts = []
                notes.append("%s KO: %s" % (chan, str(exc)[:120]))
            if yts:
                tracks += yts
                C.log("[music] youtube fallback OK: %d tracks (%s)"
                      % (len(yts), chan))
                break

    manifest = {
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "built_at_ts": time.time(),
        "notes": notes,
        "tracks": tracks,
    }
    mpath.parent.mkdir(parents=True, exist_ok=True)
    mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=1),
                     encoding="utf-8")
    C.log("[music] manifest built: %d tracks (%s)"
          % (len(tracks), "; ".join(notes) or "all sources OK"))
    return tracks


def _load_used(root):
    p = _used_path(root)
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save_used(root, used):
    p = _used_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(used, ensure_ascii=False, indent=1),
                 encoding="utf-8")


def _mark_used(root, key):
    used = _load_used(root)
    used[key] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    # keep the ledger bounded
    if len(used) > 400:
        keep = sorted(used.items(), key=lambda kv: kv[1], reverse=True)[:400]
        used = dict(keep)
    _save_used(root, used)


def _recently_used(used, key, rotate_days):
    iso = used.get(key)
    if not iso:
        return False
    try:
        t0 = datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp()
    except ValueError:
        return False
    return (time.time() - t0) < rotate_days * 86400


# ----------------------------------------------------------------------------
# Audio acquisition (cache + convert + leading-silence measurement)
# ----------------------------------------------------------------------------

def _cache_dir(root):
    d = Path(root) / CACHE_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_name(track):
    base = re.sub(r"[^A-Za-z0-9._-]+", "_",
                  "%s_%s" % (track.get("source", "x"), track.get("slug")
                             or track.get("video_id") or "track"))
    return base[:80]


def _probe_duration(path):
    return C.ffprobe(path).get("duration") or 0.0


def _leading_silence_start(path):
    """First non-silent timestamp of the track (ffmpeg silencedetect).

    Songs that open with silence would waste the first hook seconds, so the
    renderer starts the bed at the measured music onset instead.
    """
    code, out = C.run(
        ["ffmpeg", "-hide_banner", "-nostats",
         "-i", str(path), "-af", "silencedetect=noise=-38dB:d=0.8",
         "-f", "null", "-"],
        capture=True, timeout=180)
    if code != 0:
        return 0.0
    ends = re.findall(r"silence_end:\s*([0-9.]+)", out or "")
    starts = re.findall(r"silence_start:\s*([0-9.]+)", out or "")
    if starts and starts[0] == "0" and ends:
        return float(ends[0])
    if starts and float(starts[0]) <= 0.35 and ends:
        return float(ends[0])
    return 0.0


def _ensure_audio(cfg, root, track, need_seconds, force_instrumental=None):
    """Guarantee a local audio file for the track; return (path, start) or None."""
    cdir = _cache_dir(root)
    base = _safe_name(track)
    prefer_inst = (force_instrumental if force_instrumental is not None
                   else bool(cfg.get("music", {}).get("prefer_instrumental", True)))
    variant = "inst" if (prefer_inst and track.get("instrumental_url")) else "orig"
    mp3 = cdir / ("%s.%s.mp3" % (base, variant))
    side = cdir / ("%s.%s.start.json" % (base, variant))

    if not mp3.exists() or mp3.stat().st_size < 200_000:
        C.log("[music] downloading: %s" % track.get("title", base))
        if track.get("source") == "ncs":
            session = requests.Session()
            session.headers.update({
                "User-Agent": _NCS_UA,
                "Accept-Language": "en-US,en;q=0.9",
                "Referer": "https://ncs.io/",
            })
            _ncs_download(session, track, mp3,
                          instrumental=(variant == "inst"))
        elif track.get("source") == "youtube":
            tmpl = str(cdir / (base + ".%(ext)s"))
            cmd = C.ytdlp_cmd() + [
                "--no-playlist", "-f", "bestaudio/best", "-x",
                "--audio-format", "mp3", "--audio-quality", "5",
                "--no-progress", "--newline", "-o", tmpl, track["page_url"]]
            code, out = C.run(cmd, capture=True, timeout=900)
            produced = cdir / (base + ".mp3")
            if code != 0 or not produced.exists():
                for p in cdir.glob(base + ".*"):
                    try:
                        p.unlink()
                    except OSError:
                        pass
                raise RuntimeError("yt-dlp music download failed (exit %s): %s"
                                   % (code, (out or "")[-300:]))
            produced.replace(mp3)
        else:
            raise RuntimeError("unknown music source: %s" % track.get("source"))
        if _probe_duration(mp3) < 10.0:
            mp3.unlink(missing_ok=True)
            raise RuntimeError("music file too short after download")

    if side.exists():
        try:
            start = float(json.loads(side.read_text(encoding="utf-8"))["start"])
        except Exception:  # noqa: BLE001
            start = _leading_silence_start(mp3)
            side.write_text(json.dumps({"start": start}), encoding="utf-8")
    else:
        start = _leading_silence_start(mp3)
        side.write_text(json.dumps({"start": start}), encoding="utf-8")
    return str(mp3), start


# ----------------------------------------------------------------------------
# Public API
# ----------------------------------------------------------------------------

def get_music_for_run(cfg=None, root=None, need_seconds=60.0):
    """Pick a DIFFERENT popular background track for this run.

    Returns {"path": <audio file>, "start_offset": seconds of the track to
    start at, "meta": {...}, "credit": str} or None when every source fails
    (the caller then falls back to the built-in synth bed).
    """
    cfg = cfg or {}
    root = Path(root) if root else Path.cwd()
    need = float(need_seconds)
    mconf = cfg.get("music", {})
    tracks = build_manifest(cfg, root)
    if not tracks:
        return None

    min_dur = float(mconf.get("min_track_seconds", 65))
    max_dur = float(mconf.get("max_track_seconds", 420))
    rotate = float(mconf.get("rotate_days", 21))
    used = _load_used(root)

    def score(t):
        if t.get("source") == "ncs":
            return t.get("spotify_plays", 0) + 400 * t.get("ncs_downloads", 0)
        return t.get("views", 0)

    ranked = sorted(tracks, key=lambda t: -score(t))
    last_err = None
    for t in ranked:
        dur = float(t.get("duration") or 0)
        if dur and (dur < need + 5 or dur > max_dur):
            continue
        if _recently_used(used, t.get("key", ""), rotate):
            continue
        try:
            path, start = _ensure_audio(cfg, root, t, need)
            real_dur = _probe_duration(path)
            if real_dur < need + 3:
                raise RuntimeError("audio too short (%.0fs)" % real_dur)
            # variety: after skipping leading silence, optionally jump into
            # the track so consecutive videos never start at the same beat
            mode = mconf.get("start_mode", "auto")
            if mode == "random" and real_dur > need + 30:
                import random
                lo = max(start, real_dur * 0.15)
                hi = max(lo, real_dur - need - 2)
                start = random.uniform(lo, hi)
            elif mode == "auto":
                pass  # measured music onset
            _mark_used(root, t.get("key", ""))
            meta = dict(t)
            meta["file"] = Path(path).name
            meta["license"] = ("NCS Release - free to use in YouTube videos "
                               "(https://ncs.io)" if t.get("source") == "ncs"
                               else "NoCopyrightSounds free-to-use release")
            return {"path": path, "start_offset": round(max(0.0, start), 3),
                    "meta": meta, "credit": credit_line(t)}
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            C.log("[music] track failed (%s): %s" % (t.get("key"), str(exc)[:140]))
            continue
    if last_err:
        C.log("[music] every candidate failed, last error: %s" % str(last_err)[:200])
    return None


def credit_line(track):
    """Human-readable credit for the YouTube description."""
    if track.get("source") == "ncs":
        artists = " & ".join(track.get("artists", [])[:3]) or "NCS artist"
        return ("Music: \"%s\" - %s (NCS Release) | %s"
                % (track.get("title", ""), artists, track.get("page_url", "")))
    return ("Music: \"%s\" (NoCopyrightSounds) | %s"
            % (track.get("title", ""), track.get("page_url", "")))


if __name__ == "__main__":
    # manual diagnostics: --build-manifest | --pick
    import sys as _sys
    import vf_config
    _cfg = vf_config.load_config()
    _root = vf_config.ROOT
    if "--build-manifest" in _sys.argv:
        ts = build_manifest(_cfg, _root, force=True)
        print("manifest tracks:", len(ts))
        for t in ts[:10]:
            print("  ", t.get("key"), "|", t.get("title"))
    if "--pick" in _sys.argv:
        got = get_music_for_run(_cfg, _root, need_seconds=60.0)
        if got:
            print("PICKED:", got["meta"].get("title"))
            print("FILE:", got["path"])
            print("START:", got["start_offset"])
            print("CREDIT:", got["credit"])
        else:
            print("PICK FAILED (all sources)")
