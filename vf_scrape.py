"""ViralForge v2 - niche scraper: find THE best English education & science video RIGHT NOW.

Pipeline of guarantees (never leave anything to chance):
 1. VIDEO-popularity-first, channel-agnostic: the winner is the most viral
    video in the niche RIGHT NOW, whatever the channel - the search looks
    EVERYWHERE (only face-centered "talking-head" channels stay avoided:
    unusable 9:16 crop);
 2. multiple rotating query strategies on YouTube via yt-dlp;
 3. flat-search harvest -> paced full-metadata enrichment of the most-viewed
    subset;
 4. strict English filter (language field + heuristics, French is rejected);
 5. strict niche filter (education & science relevance);
 6. virality scoring at scrape time (absolute views dominant, views/day
    momentum, engagement, recency);
 7. anti-repetition memory (data/used_videos.json) - PERMANENT: forget=0,
    a video used once is NEVER used again;
 8. burned-overlay check on EVERY downloaded video (post-download, in bot.py,
    no trusted bypass): any burned logo / burned-in subtitle = rejected;
 9. escalation ladder until at least one candidate exists:
    popular-year (hot NOW) -> popular-evergreen (all-time) -> fresh-month
    -> relaxed views -> wide-relaxed -> web search (DuckDuckGo, YouTube-only).
The winner's YouTube URL feeds the existing ViralForge pipeline unchanged.
"""
import json
import math
import random
import re
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import vf_common as C
import vf_config

# ---------------------------------------------------------------------------
# CLEAN-SOURCE knowledge base (education & science, owner-curated)
# These channels publish narrated documentaries WITHOUT burned logos or
# burned-in subtitles: the bot can really reuse the footage.
# Talking-head channels are avoided (faces centered = unusable 9:16 crop).
# ---------------------------------------------------------------------------
TRUSTED_CLEAN_CHANNELS = [
    "RealLifeLore", "LEMMiNO", "Astrum", "Cool Worlds", "melodysheep",
    "Natural World Facts", "Branch Education", "Wendover Productions",
    "Real Engineering", "Barely Sociable",
]
AVOID_CHANNELS = [
    "Veritasium", "Vsauce", "Mark Rober", "SmarterEveryDay",
    "Steve Mould", "Be Smart", "SciShow",
]
# best-effort direct handles for /videos tab scrapes (failures are skipped)
TRUSTED_CHANNEL_URLS = [
    "https://www.youtube.com/@RealLifeLore/videos",
    "https://www.youtube.com/@LEMMiNO/videos",
    "https://www.youtube.com/@AstrumSpace/videos",
    "https://www.youtube.com/@CoolWorldsLab/videos",
    "https://www.youtube.com/@melodysheep/videos",
    "https://www.youtube.com/@NaturalWorldFacts/videos",
    "https://www.youtube.com/@BranchEducation/videos",
    "https://www.youtube.com/@WendoverProductions/videos",
    "https://www.youtube.com/@RealEngineering/videos",
    "https://www.youtube.com/@BarelySociable/videos",
]
TRUSTED_QUERIES = [
    "RealLifeLore geography documentary",
    "LEMMiNO documentary",
    "Astrum space documentary",
    "Cool Worlds space documentary",
    "melodysheep science",
    "Natural World Facts deep sea",
    "Branch Education how it works",
    "Wendover Productions documentary",
    "Real Engineering explained",
]

EN_STOP = set("the a an of and or in on at to for with from is are was were be been "
              "this that he she they it his her their science space earth energy human "
              "body universe world learn study explain explained documentary theory "
              "experiment research history school student knowledge fact facts "
              "story how why".split())
FR_MARKERS = re.compile(
    r"\b(faits divers|affaire|enqu[eê]te|documentaire fr|meurtre|assassin|"
    r"fran[cç]ais|meurtres|vrai crime|police fr|jug[eé]|tribunal fr)\b", re.I)
NICHE_MARKERS = re.compile(
    r"\b(science|scientific|scientist\w*|physics|physical|chemistry|chemical|"
    r"biology|biolog\w*|astronomy|astronom\w*|astrophysic\w*|cosmos|cosmic|space|"
    r"universe|galax\w*|planet\w*|asteroid\w*|comet\w*|nebula\w*|black hole\w*|"
    r"quantum\w*|atom\w*|molecule\w*|element\w*|particle\w*|dna|genetic\w*|genes?\w*|"
    r"cell\w*|neuro\w*|brain\w*|psycholog\w*|evolution\w*|dinosaur\w*|species\w*|"
    r"organism\w*|ecosystem\w*|wildlife|ocean\w*|deep sea|marine\w*|earth\w*|"
    r"climate\w*|weather\w*|volcan\w*|earthquake\w*|energy|electric\w*|magnet\w*|"
    r"gravity\w*|math\w*|algebra|geometr\w*|calculus|theorem\w*|equation\w*|"
    r"engineer\w*|technolog\w*|machine\w*|robot\w*|artificial intelligence|\bai\b|"
    r"computer\w*|software|internet|experiment\w*|laborator\w*|research\w*|"
    r"discover\w*|invent\w*|breakthrough\w*|educat\w*|school\w*|universit\w*|"
    r"student\w*|teacher\w*|learn\w*|lesson\w*|classroom\w*|knowledge|intelligen\w*|"
    r"anatomy|medicine|medical|disease\w*|virus\w*|bacteri\w*|documentar\w*|"
    r"explained|explains?\b|explainer|explaining|\bhow\b|\bwhy\b|\bwhat if\b|"
    r"fact\w*|truth about|mystery\w*|unsolved|history of|ancient\w*|"
    r"civilization\w*|empire\w*|world war\w*|century\w*)\b", re.I)

# NEGATIVE niche markers: true-crime vocabulary is a DIFFERENT niche - even a
# title carrying education markers is rejected when crime vocabulary dominates
# (user directive: pure Education & Science, never the old true-crime niche).
NICHE_REJECT_MARKERS = re.compile(
    r"\b(true crime|true-crime|murder\w*|killer\w*|homicide\w*|manslaughter|"
    r"cold case\w*|disappear\w*|kidnap\w*|abduct\w*|interrogat\w*|forensic\w*|"
    r"autops\w*|crime scene|true scary story|unsolved murder)\b", re.I)


def _norm_channel(name):
    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


def _trusted(meta):
    ch = _norm_channel(meta.get("channel") or meta.get("uploader") or "")
    for t in TRUSTED_CLEAN_CHANNELS:
        tn = _norm_channel(t)
        if tn and tn in ch:
            return True
    return False


def _avoided(meta):
    ch = _norm_channel(meta.get("channel") or meta.get("uploader") or "")
    for a in AVOID_CHANNELS:
        an = _norm_channel(a)
        if an and an in ch:
            return True
    return False


def _utcnow():
    return datetime.now(timezone.utc)


def _history(cfg, root):
    p = Path(root) / cfg["scrape"]["history_file"]
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"used": {}}


def _save_history(hist, cfg, root):
    """Persist the used-video memory. forget <= 0 -> NEVER forget
    (permanent anti-reuse: a video used once is banned forever)."""
    p = Path(root) / cfg["scrape"]["history_file"]
    p.parent.mkdir(parents=True, exist_ok=True)
    forget = int(cfg["scrape"]["history_forget_days"])
    used = hist.get("used", {})
    if forget > 0 and used:
        cutoff = _utcnow().timestamp() - forget * 86400
        used = {k: v for k, v in used.items() if float(v.get("ts", 0)) >= cutoff}
    hist["used"] = used
    p.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")


def _pick_queries(cfg, attempt):
    """Deterministic-per-day rotation of the FULL query bank (channel-agnostic:
    the search looks everywhere in the niche, not at specific channels)."""
    bank = list(cfg["niche"]["queries"])
    day = int(_utcnow().strftime("%Y%m%d"))
    rng = random.Random(day * 31 + attempt * 977)
    rng.shuffle(bank)
    return bank


def _flat_search(query, limit, timeout=180):
    """yt-dlp flat search (search results OR a channel /videos tab URL)."""
    cmd = C.ytdlp_cmd() + [
        "--no-warnings", "--flat-playlist", "--ignore-errors",
        "--print", json.dumps({
            "id": "%(id)s", "url": "%(webpage_url)s", "title": "%(title)s",
            "channel": "%(channel)s", "dur": "%(duration)s", "views": "%(view_count)s",
        }),
        "ytsearch%d:%s" % (limit, query) if not query.startswith("http")
        else query,
    ]
    code, out = C.run(cmd, capture=True, timeout=timeout)
    entries = []
    if code != 0 and not out.strip():
        C.log("  flat search failed for %r (exit %s)" % (query, code))
        return entries
    for line in out.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("id") and (e.get("title") or "").lower() != "[private video]":
            entries.append(e)
    return entries


def _probe_meta(url, timeout=120):
    cmd = C.ytdlp_cmd() + ["--no-playlist", "--no-warnings", "-J", url]
    code, out = C.run(cmd, capture=True, timeout=timeout)
    if code != 0:
        C.log("[scrape] probe failed %s (exit %s): %s"
              % (url, code, (out or "").strip()[-220:]))
        return None
    try:
        return json.loads(out.strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        return None


def _is_english(meta, cfg):
    lang = (meta.get("language") or "").lower()
    if lang:
        return lang.startswith("en")
    title = meta.get("title") or ""
    text = " ".join([title, (meta.get("description") or "")[:600],
                     " ".join(meta.get("tags") or [])[:300]])
    if FR_MARKERS.search(text):
        return False
    # An English title is decisive: description/tags noise (hashtags, links,
    # foreign tags) must not veto a clearly English video.
    t_words = re.findall(r"[a-z']+", title.lower())
    if sum(1 for w in t_words if w in EN_STOP) >= 2:
        return True
    words = re.findall(r"[a-z']+", text.lower())
    if not words:
        return False
    en_ratio = sum(1 for w in words if w in EN_STOP) / float(len(words))
    return en_ratio >= 0.18


def _niche_locked(cfg):
    """NICHE LOCK state (default ON): ONE niche, keyword-strict, no bypass."""
    try:
        return bool((cfg.get("niche") or {}).get("niche_lock", True))
    except AttributeError:
        return True


def _is_niche(meta, cfg=None):
    """NICHE-LOCKED strict keyword filter: ONLY education & science pass.

    With the lock on (default), the TITLE itself must carry a niche marker -
    a description-only match is not proof of the niche. There is NO channel
    bypass anywhere: trusted channels only get a small score bonus, they can
    NEVER pull a non-niche video in (user directive: one niche, at all costs)."""
    title = meta.get("title") or ""
    text = "%s %s" % (title, (meta.get("description") or "")[:400])
    # negative markers first: true-crime vocabulary is ALWAYS out of niche
    if NICHE_REJECT_MARKERS.search(title) or NICHE_REJECT_MARKERS.search(text):
        return False
    if not NICHE_MARKERS.search(text):
        return False
    if cfg is not None and _niche_locked(cfg):
        return bool(NICHE_MARKERS.search(title))
    return True


def _score(meta, cfg):
    """VIDEO-popularity-first score (channel-agnostic): the most viral video
    in the niche wins, whatever the channel. Absolute views dominate (45),
    then momentum (20), engagement / recency (15 each) + a 0-6 freshness
    bonus for videos gaining views NOW, shape and niche fit; channel
    cleanliness is only a +3 tie-break, talking-head channels -25."""
    views = float(meta.get("view_count") or 0)
    likes = float(meta.get("like_count") or 0)
    dur = float(meta.get("duration") or 0)
    ud = str(meta.get("upload_date") or "")
    age_days = 3650.0
    if len(ud) == 8:
        try:
            d = datetime.strptime(ud, "%Y%m%d").replace(tzinfo=timezone.utc)
            age_days = max(0.25, (_utcnow() - d).total_seconds() / 86400)
        except ValueError:
            pass
    s_pop = min(45.0, 45.0 * math.log10(views + 1.0) / 7.0)
    vpd = views / age_days
    s_momentum = min(20.0, 20.0 * (math.log10(vpd + 1.0) / 5.0))
    s_engage = min(15.0, (likes / views * 400.0) if views else 0.0)
    s_recency = 15.0 * math.exp(-age_days / 45.0)
    # v3.1 freshness bonus: what the audience is talking about NOW.
    s_fresh_bonus = 6.0 if age_days <= 45 else (3.0 if age_days <= 365 else 0.0)
    s_rel = 10.0 if NICHE_MARKERS.search(meta.get("title") or "") else 0.0
    if 300 <= dur <= 2400:
        s_shape = 10.0
    elif 120 <= dur <= cfg["scrape"]["max_duration"]:
        s_shape = 6.0
    else:
        s_shape = 0.0
    s_clean = 3.0 if _trusted(meta) else 0.0      # clean-source tie-break only
    s_avoid = -25.0 if _avoided(meta) else 0.0    # talking-head channels
    return round(min(100.0, s_pop + s_momentum + s_engage + s_recency + s_fresh_bonus
                     + s_rel + s_shape + s_clean + s_avoid), 1)


def _enrich(cands, cfg, min_views, min_dur, max_dur):
    """Probe the most-viewed candidates (paced) until enough valid ones."""
    kept, seen = [], set()
    for e in cands:
        if len(kept) >= int(cfg["scrape"]["enrich_top"]):
            break
        vid = e.get("id")
        if not vid or vid in seen:
            continue
        seen.add(vid)
        url = e.get("url") or ("https://www.youtube.com/watch?v=" + vid)
        meta = _probe_meta(url)
        time.sleep(float(cfg["scrape"]["pacing_seconds"]))
        if not meta:
            continue
        if meta.get("is_live") or meta.get("live_status") == "is_live":
            continue
        if _avoided(meta):
            continue
        dur = float(meta.get("duration") or 0)
        views = float(meta.get("view_count") or 0)
        if not (min_dur <= dur <= max_dur):
            continue
        if views < min_views:
            continue
        if not _is_english(meta, cfg):
            continue
        if not _is_niche(meta, cfg):
            continue
        meta["webpage_url"] = meta.get("webpage_url") or url
        meta["_score"] = _score(meta, cfg)
        kept.append(meta)
    # VIDEO popularity first: highest score wins, whatever the channel
    kept.sort(key=lambda m: -m["_score"])
    return kept


def _overlay_metrics(png_files):
    """Per-zone overlay evidence over extracted 480px sample frames.

    Returns (flagged, detail):
      flagged  zone names whose static-edge fraction is above the historical
               0.5 %% threshold (unchanged verdict semantics),
      detail   zone -> static-edge fraction (0..1) for the 9 grid cells and
               zone -> share of frames whose bottom strip is text-dense.

    The fraction is the part a montage re-check needs: a burned logo covers
    a measurable share of a 160x90 tile, while a static background only
    grazes the 0.5 %% trigger. Counting zones alone treated both as equal.
    """
    from PIL import Image
    import numpy as np
    frames = []
    for f in png_files:
        g = Image.open(str(f)).convert("L")
        frames.append(np.asarray(g, dtype=np.float32))
    stack = np.stack(frames)                       # (n, h, w)
    h, w = stack.shape[1], stack.shape[2]
    tstd = stack.std(axis=0)                       # temporal std per pixel
    gy, gx = np.gradient(stack.mean(axis=0))
    grad = np.sqrt(gx ** 2 + gy ** 2)              # spatial edges
    tiles = {}
    for iy in range(3):
        for ix in range(3):
            tiles["cell-%d%d" % (iy, ix)] = (
                slice(int(h * iy / 3), int(h * (iy + 1) / 3)),
                slice(int(w * ix / 3), int(w * (ix + 1) / 3)))
    tiles["bottom-strip"] = (slice(int(h * 0.82), h), slice(0, w))
    frame_edge = []
    for fr in stack:
        gyf, gxf = np.gradient(fr)
        gf = np.sqrt(gxf ** 2 + gyf ** 2)
        frame_edge.append(float((gf > 25.0).mean()))
    flagged, detail = [], {}
    for name, (sy, sx) in tiles.items():
        zt, zg = tstd[sy, sx], grad[sy, sx]
        # Per-pixel static edges: no tile-mean gate, so a small logo is
        # NOT diluted by the moving pixels around it.
        static_edges = float(((zg > 18.0) & (zt < 4.0)).mean())
        if name == "bottom-strip":
            hits = 0
            for idx, fr in enumerate(stack):
                gyf, gxf = np.gradient(fr[sy, sx])
                gf = np.sqrt(gxf ** 2 + gyf ** 2)
                f_strip = float((gf > 25.0).mean())
                if f_strip > 0.02 and f_strip > 2.5 * frame_edge[idx]:
                    hits += 1
            detail[name] = round(hits / max(1, len(stack)), 3)
            if hits >= 2:
                flagged.append(name)
            continue
        detail[name] = round(static_edges, 4)
        if static_edges > 0.005:
            flagged.append(name)
    return flagged, detail


def _overlay_verdict(png_files):
    """SHARED STRICT verdict over extracted 480px sample frames.

    3x3 grid over the WHOLE frame + a full-width bottom strip. The per-pixel
    rule flags pixels that are edge-like in the mean frame AND frozen across
    ALL samples, so even a small burned logo is not diluted by the moving
    footage around it. The bottom strip also rejects burned-in subtitles
    whose TEXT changes over time by comparing each sampled frame's strip edge
    density to the SAME frame's whole-frame density. No trusted bypass:
    nothing may show which channel the footage came from. One rule set for
    the whole-source scan AND the per-window montage re-check - no drift.
    """
    flagged, _detail = _overlay_metrics(png_files)
    return bool(flagged), flagged


def check_overlay_window_detail(src_path, t0, t1, sample_n=4):
    """Overlay re-check of ONE source window, with a severity score.

    The whole-source scan samples the FULL timeline sparsely (10 probes over
    up to 20 minutes); a burned watermark can live ONLY inside one chosen
    montage shot and survive it. Every candidate montage window is therefore
    re-scanned on ITS OWN span with window-local dense sampling (no 2 s
    floor - short shots get dense sampling). Same FAIL-CLOSED extraction
    semantics as the source scan (any probe/extract error REJECTS).

    Returns (bad, zones, severity):
      bad       any zone over the historical 0.5 %% trigger,
      zones     the flagged zone names,
      severity  0..1: max static-edge fraction of a flagged cell, or 1.0
                when the bottom strip is flagged (burned subtitles).
                A real burned logo owns a measurable share of a tile; a
                static background only grazes the trigger. The montage
                re-check uses this to grade a candidate instead of
                discarding an entire film over detector noise.
    """
    import tempfile
    import shutil
    try:
        import numpy as np  # noqa: F401  (availability guard, like the source scan)
    except ImportError:
        C.log("[scrape] overlay window check unavailable (numpy missing) - NOT enforced")
        return False, [], 0.0
    src = str(src_path)
    tmp = Path(tempfile.mkdtemp(prefix="vf_overlay_win_"))
    try:
        dur = C.ffprobe(src)["duration"] or 0
        if dur <= 0:
            C.log("[scrape] overlay window FAIL-CLOSED: ffprobe failed on %s" % src)
            return True, ["ffprobe-failed"], 1.0
        a = max(0.0, float(t0))
        b = min(float(t1), dur - 0.05)
        if b - a < 0.35:
            # A window too small to sample cannot be proven clean -> reject.
            C.log("[scrape] overlay window FAIL-CLOSED: span %.2fs too small" % (b - a))
            return True, ["window-too-small"], 1.0
        step = min(2.0, (b - a) / (sample_n + 1))
        for i in range(sample_n):
            t = a + step * (i + 1)
            cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                   "-ss", "%.3f" % t, "-i", src, "-frames:v", "1",
                   "-vf", "scale=480:-2", str(tmp / ("f%02d.png" % i))]
            code, _ = C.run(cmd, capture=True, timeout=60)
            if code != 0:
                C.log("[scrape] overlay window FAIL-CLOSED: extraction failed at %.2fs" % t)
                return True, ["frame-extract-failed@%.2fs" % t], 1.0
        files = sorted(tmp.glob("f*.png"))
        if len(files) < 3:
            C.log("[scrape] overlay window FAIL-CLOSED: only %d/%d frames"
                  % (len(files), sample_n))
            return True, ["insufficient-frames(%d/%d)" % (len(files), sample_n)], 1.0
        flagged, detail = _overlay_metrics(files)
        if "bottom-strip" in flagged:
            sev = 1.0
        else:
            sev = max((detail.get(z, 0.0) for z in flagged), default=0.0)
        return bool(flagged), flagged, round(float(sev), 4)
    except Exception as exc:  # noqa: BLE001
        C.log("[scrape] overlay window FAIL-CLOSED (%s)" % exc)
        return True, ["overlay-check-error"], 1.0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_overlay_window(src_path, t0, t1, sample_n=4):
    """STRICT boolean view of check_overlay_window_detail (compat wrapper)."""
    bad, zones, _sev = check_overlay_window_detail(src_path, t0, t1,
                                                   sample_n=sample_n)
    return bad, zones


def check_burned_overlay(src_path, sample_n=10):
    """Detect burned logos / burned-in subtitles on a DOWNLOADED video.

    Samples frames across the whole timeline and looks for tiles that stay
    pixel-static across ALL samples while holding strong text-like edges:
    a burned logo / watermark (any 3x3 grid tile) or burned-in subtitles
    (bottom strip). STRICT on EVERY video: ANY flagged tile rejects it -
    nothing may prove the source channel. Returns (bad: bool, flagged_zones).
    FAIL-CLOSED: any probe/extraction failure returns bad=True - an unusable
    source is rejected, never silently passed (CI run 44710560465).
    """
    import tempfile
    import shutil
    from PIL import Image
    try:
        import numpy as np
    except ImportError:
        C.log("[scrape] overlay check unavailable (numpy missing) - NOT enforced")
        return False, []
    src = str(src_path)
    tmp = Path(tempfile.mkdtemp(prefix="vf_overlay_"))
    try:
        dur = C.ffprobe(src)["duration"] or 0
        if dur <= 0:
            # FAIL-CLOSED: an unprobeable source must never pass silently.
            C.log("[scrape] overlay check FAIL-CLOSED: ffprobe failed on %s" % src)
            return True, ["ffprobe-failed"]
        step = max(2.0, dur / (sample_n + 1))
        for i in range(sample_n):
            t = step * (i + 1)
            cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                   "-ss", "%.1f" % t, "-i", src, "-frames:v", "1",
                   "-vf", "scale=480:-2", str(tmp / ("f%02d.png" % i))]
            code, _ = C.run(cmd, capture=True, timeout=60)
            if code != 0:
                # FAIL-CLOSED: frame extraction failed at this position -
                # the source is unusable; reject it (auto_mode moves on).
                C.log("[scrape] overlay check FAIL-CLOSED: extraction failed at %.1fs" % t)
                return True, ["frame-extract-failed@%.0fs" % t]
        files = sorted(tmp.glob("f*.png"))
        if len(files) < 4:
            # FAIL-CLOSED: too few decodable sample frames (ffmpeg exits 0
            # with NO output file when -ss lands past the real stream end) -
            # exactly the truncated-mux case behind run 44710560465.
            C.log("[scrape] overlay check FAIL-CLOSED: only %d/10 sample frames" % len(files))
            return True, ["insufficient-frames(%d/10)" % len(files)]
        return _overlay_verdict(files)
    except Exception as exc:  # noqa: BLE001
        # FAIL-CLOSED: an analysis failure REJECTS the candidate instead of
        # silently passing it (bot safety > pipeline convenience).
        C.log("[scrape] overlay check FAIL-CLOSED (%s)" % exc)
        return True, ["overlay-check-error"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_burned_overlay_clip(clip_path, sample_n=8):
    """ZERO-TOLERANCE re-check of the CUT clip (what is actually published).

    The full-source check samples the WHOLE video; a burned watermark can
    exist ONLY inside the kept segment, and the sparse full-source sampling
    can miss one. The clip that will be published is therefore re-scanned on
    its OWN timeline with denser sampling (a frame every few seconds).
    Same verdict logic, same FAIL-CLOSED semantics: any probe/extract error
    rejects the clip (bot.py raises -> auto mode moves to another source).
    """
    return check_burned_overlay(clip_path, sample_n=sample_n)


def _websearch_youtube_links(query, cap=10, timeout=25):
    """Last-resort escalation: DuckDuckGo HTML -> YouTube watch URLs."""
    out = []
    try:
        import requests
        q = urllib.parse.quote("site:youtube.com " + query)
        r = requests.get("https://html.duckduckgo.com/html/?q=" + q,
                         headers={"User-Agent": "Mozilla/5.0 ViralForge scraper"}, timeout=timeout)
        for m in re.finditer(r"watch\?v=([A-Za-z0-9_-]{11})", r.text):
            vid = m.group(1)
            if vid not in out:
                out.append("https://www.youtube.com/watch?v=" + vid)
            if len(out) >= cap:
                break
    except Exception as exc:  # noqa: BLE001
        C.log("  web search failed (%s)" % exc)
    return out


def _mark_used(vid, cfg, root, note="", channel=""):
    hist = _history(cfg, root)
    hist.setdefault("used", {})[vid] = {
        "ts": _utcnow().timestamp(), "note": note, "channel": channel}
    _save_history(hist, cfg, root)


def _views_of(entry):
    """Best-effort view count from a flat-search entry (may be str/None)."""
    try:
        return float(entry.get("views") or 0)
    except (TypeError, ValueError):
        return 0.0


# YouTube Data API v3 discovery fallback (for datacenter IPs like GitHub
# Actions runners, where anonymous yt-dlp requests get bot-blocked).
# Same OAuth credentials as the upload; hard quota guard per process.
_API_SEARCH_CALLS = 0
_API_SEARCH_MAX = 12   # 12 search.list calls x 100 units = 1200 quota units max
_ISO_DUR = re.compile(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?")


def _iso_dur(text):
    """ISO-8601 duration (PT1H2M3S) -> seconds."""
    m = _ISO_DUR.search(text or "")
    if not m:
        return 0.0
    d, h, mi, s = m.groups()
    return float(d or 0) * 86400.0 + float(h or 0) * 3600.0 \
        + float(mi or 0) * 60.0 + float(s or 0)


def _api_discover(cfg, queries, rec_days, min_views, min_dur, max_dur, used,
                  max_calls=4):
    """Discover via YouTube Data API v3 (search.list + videos.list).

    The authorized API is immune to the anonymous-request bot checks that
    block yt-dlp from GitHub Actions IPs. Reuses the upload OAuth token.
    Returns the same meta shape as _probe_meta-based candidates.
    """
    global _API_SEARCH_CALLS
    from googleapiclient.errors import HttpError
    try:
        import vf_upload
        yt = vf_upload.get_service(cfg)
    except Exception as exc:  # noqa: BLE001
        C.log("[scrape][api] service unavailable: %s" % exc)
        return []
    region = str((cfg.get("publish") or {}).get("region_code") or "US")
    ids, seen, searches = [], set(), 0
    stage_calls = 0
    http_fails = 0
    C.log("[scrape][api] %d query(ies) | stage budget %d | global used %d/%d"
          % (len(queries), max_calls, _API_SEARCH_CALLS, _API_SEARCH_MAX))

    def _http_body(exc):
        try:
            return exc.content.decode("utf-8", "replace")[:600]
        except Exception:  # noqa: BLE001
            return str(exc)[:600]
    for q in queries:
        if _API_SEARCH_CALLS >= _API_SEARCH_MAX:
            C.log("[scrape][api] search-call cap reached (%d)" % _API_SEARCH_MAX)
            break
        if stage_calls >= max_calls:
            C.log("[scrape][api] stage budget used (%d call(s)) -> quota left "
                  "for later stages" % max_calls)
            break
        kw = {"part": "id", "type": "video", "q": q, "maxResults": 25,
              "order": "viewCount", "relevanceLanguage": "en",
              "regionCode": region, "safeSearch": "none"}
        if rec_days <= 365:
            after = _utcnow() - timedelta(days=int(rec_days))
            kw["publishedAfter"] = after.strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            resp = yt.search().list(**kw).execute()
        except HttpError as exc:
            _API_SEARCH_CALLS += 1
            stage_calls += 1
            http_fails += 1
            C.log("[scrape][api] search.list FAILED %r status=%s body=%s"
                  % (q[:50], getattr(exc, "status_code", "?"), _http_body(exc)))
            if http_fails >= 3:
                C.log("[scrape][api] ABORT: search.list keeps failing "
                      "(status=%s) -> check YouTube Data API v3 enablement, "
                      "quota and token scope" % getattr(exc, "status_code", "?"))
                return []
            continue
        except Exception as exc:  # noqa: BLE001
            C.log("[scrape][api] search.list error %r: %s" % (q[:50], exc))
            continue
        _API_SEARCH_CALLS += 1
        stage_calls += 1
        searches += 1
        for it in resp.get("items") or []:
            vid = (it.get("id") or {}).get("videoId")
            if vid and vid not in seen and vid not in used:
                seen.add(vid)
                ids.append(vid)
        time.sleep(0.4)
    C.log("[scrape][api] %d search call(s) -> %d unique candidate id(s)"
          % (searches, len(ids)))
    if not ids:
        return []
    metas = []
    for i in range(0, len(ids), 50):
        batch = ids[i:i + 50]
        try:
            resp = yt.videos().list(
                part="snippet,statistics,contentDetails",
                id=",".join(batch)).execute()
        except HttpError as exc:
            C.log("[scrape][api] videos.list FAILED status=%s body=%s"
                  % (getattr(exc, "status_code", "?"), _http_body(exc)))
            continue
        for it in resp.get("items") or []:
            sn = it.get("snippet") or {}
            st = it.get("statistics") or {}
            cd = it.get("contentDetails") or {}
            try:
                views = float(st.get("viewCount") or 0)
            except (TypeError, ValueError):
                views = 0.0
            try:
                likes = float(st.get("likeCount") or 0)
            except (TypeError, ValueError):
                likes = 0.0
            metas.append({
                "id": it.get("id"),
                "title": sn.get("title") or "",
                "description": sn.get("description") or "",
                "channel": sn.get("channelTitle") or "",
                "view_count": views,
                "like_count": likes,
                "duration": _iso_dur(cd.get("duration")),
                "language": sn.get("defaultAudioLanguage")
                or sn.get("defaultLanguage") or "",
                "upload_date": (sn.get("publishedAt") or "")[:10].replace("-", ""),
                "tags": sn.get("tags") or [],
                "webpage_url": "https://www.youtube.com/watch?v=%s" % it.get("id"),
                "_api": True,
            })
    kept = []
    for meta in metas:
        vid = meta.get("id")
        dur = float(meta.get("duration") or 0)
        views = float(meta.get("view_count") or 0)
        why = None
        if (meta.get("liveBroadcastContent") or "") == "live":
            why = "live"
        elif not (min_dur <= dur <= max_dur):
            why = "duration=%s outside [%s,%s]" % (dur, min_dur, max_dur)
        elif views < min_views:
            why = "views=%s < %s" % (int(views), int(min_views))
        elif _avoided(meta):
            why = "avoided channel"
        elif not _is_english(meta, cfg):
            why = "not english"
        elif not _is_niche(meta, cfg):
            why = "not niche"
        if why:
            C.log("[scrape][api] reject %s: %s" % (vid, why))
            continue
        meta["_score"] = _score(meta, cfg)
        kept.append(meta)
    kept.sort(key=lambda m: -m["_score"])
    C.log("[scrape][api] %d/%d valid after strict filters" % (len(kept), len(metas)))
    return kept


def discover(cfg=None, root=None, skip_ids=None):
    """Ranked list of valid English education & science videos (best first). Escalates."""
    cfg = cfg or vf_config.load_config()
    root = Path(root) if root else vf_config.ROOT
    sc = cfg["scrape"]
    hist = _history(cfg, root)
    used = set(hist.get("used", {}))
    if skip_ids:
        used |= set(skip_ids)
    started = _utcnow().timestamp()

    attempts = [
        # (label, recency_days, min_views, min_dur, max_dur)
        # v3.1 MOMENTUM-FIRST: videos that are hot RIGHT NOW outrank all-time
        # evergreen classics - proven current demand beats eternal classics
        # (the audience moves on; a 7-year-old mega-hit is not "the most
        # popular video of the moment"). Evergreen stays as the fallback.
        ("popular-year", 365, int(sc["min_views"]),
         int(sc["min_duration"]), int(sc["max_duration"])),
        ("popular-evergreen", 3650, int(sc["min_views"]),
         int(sc["min_duration"]), int(sc["max_duration"])),
        ("fresh-month", int(sc["recency_days"]), int(sc["min_views"]),
         int(sc["min_duration"]), int(sc["max_duration"])),
        ("fresh+relaxed-views", int(sc["recency_days"]), int(sc["min_views"]) // 5,
         int(sc["min_duration"]), int(sc["max_duration"])),
        ("wide-relaxed", 365, int(sc["min_views"]) // 10,
         int(sc["min_duration"]), int(sc["max_duration"])),
    ]
    ranked = []
    for attempt, (label, rec_days, min_views, min_dur, max_dur) in enumerate(attempts):
        sources = []
        queries = _pick_queries(cfg, attempt)
        if attempt == 0:  # momentum-first: current-year formulations first
            queries = ["science documentary 2026", "space explained 2026",
                       "science explained this year", "new science discovery"] + queries
        C.log("[scrape] stage %d/%d (%s): %d sources + %d rotating queries"
              % (attempt + 1, len(attempts), label, len(sources), len(queries)))
        for qi, q in enumerate(queries):
            raw = _flat_search(q, 12)
            if qi < 3:
                C.log("  [%02d] %-46r -> %d hits" % (qi + 1, q, len(raw)))
            for e in raw:
                vid = e.get("id")
                if vid and vid not in used:
                    sources.append(e)
            if len(sources) >= int(sc["max_candidates"]) * 2:
                break
        if not sources:
            # yt-dlp search returned nothing (e.g. datacenter IP bot-check)
            # -> authorized YouTube Data API fallback for the SAME stage.
            api = _api_discover(cfg, queries, rec_days, min_views, min_dur,
                                max_dur, used, max_calls=4)
            if api:
                ranked = api
                C.log("[scrape] stage '%s' (yt-dlp empty -> API) produced %d "
                      "valid candidate(s)" % (label, len(ranked)))
                break
            continue
        # dedup + title-level French filter, MOST-VIEWED first in probe order
        seen, pool = set(), []
        for e in sources:
            if e["id"] in seen:
                continue
            seen.add(e["id"])
            title = e.get("title") or ""
            if FR_MARKERS.search(title):
                continue
            pool.append(e)
        pool.sort(key=lambda e: -_views_of(e))
        pool = pool[: max(int(sc["max_candidates"]), 24)]
        enriched = _enrich(pool, cfg, min_views, min_dur, max_dur)
        if not enriched:
            # every yt-dlp probe failed or was filtered out (bot-check on
            # datacenter IPs) -> authorized YouTube Data API fallback.
            api = _api_discover(cfg, queries, rec_days, min_views, min_dur,
                                max_dur, used, max_calls=4)
            if api:
                enriched = api
                C.log("[scrape] stage '%s' (API fallback) produced %d "
                      "valid candidate(s)" % (label, len(enriched)))
        if enriched:
            ranked = enriched
            C.log("[scrape] stage '%s' produced %d valid candidate(s)" % (label, len(ranked)))
            break
        C.log("[scrape] stage '%s' produced nothing valid -> escalating" % label)

    if not ranked:
        # FINAL escalation: web-wide search (still YouTube-only targets)
        C.log("[scrape] final escalation: web-wide search (DuckDuckGo site:youtube.com)")
        for q in ("science documentary full", "educational documentary full"):
            for url in _websearch_youtube_links(q, cap=8):
                meta = _probe_meta(url)
                time.sleep(float(sc["pacing_seconds"]))
                if not meta:
                    continue
                vid = meta.get("id")
                if vid and vid in used:
                    C.log("[scrape][web] skip already-used video %s (%s)"
                          % (vid, (meta.get("title") or "")[:60]))
                    continue
                dur = float(meta.get("duration") or 0)
                if not (int(sc["min_duration"]) <= dur <= int(sc["max_duration"])):
                    continue
                if _avoided(meta) or not _is_english(meta, cfg) or not _is_niche(meta, cfg):
                    continue
                meta["webpage_url"] = meta.get("webpage_url") or url
                meta["_score"] = _score(meta, cfg)
                ranked.append(meta)
            if ranked:
                ranked.sort(key=lambda m: -m["_score"])
                break

    # DEFENSE IN DEPTH: whatever source produced these candidates, never hand
    # pick_best a video the anti-reuse memory already contains.
    if used:
        before = len(ranked)
        ranked = [m for m in ranked
                  if not (m.get("id") and m.get("id") in used)]
        if len(ranked) != before:
            C.log("[scrape] final anti-reuse sweep: dropped %d already-used "
                  "candidate(s)" % (before - len(ranked)))

    ranked.sort(key=lambda m: -m["_score"])
    report = {
        "scraped_at": _utcnow().isoformat(),
        "elapsed_s": round(_utcnow().timestamp() - started, 1),
        "niche": cfg["niche"]["name"],
        "language": cfg["niche"]["language"],
        "count": len(ranked),
        "ranked": [{
            "id": m.get("id"), "url": m.get("webpage_url"), "title": m.get("title"),
            "channel": m.get("channel"), "views": m.get("view_count"),
            "likes": m.get("like_count"), "duration": m.get("duration"),
            "upload_date": m.get("upload_date"), "score": m.get("_score"),
            "trusted_clean": _trusted(m),
        } for m in ranked[:12]],
    }
    rep_path = Path(root) / sc["report_file"]
    rep_path.parent.mkdir(parents=True, exist_ok=True)
    rep_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return ranked, report


def pick_best(cfg=None, root=None):
    """Best candidate or raise. Marks it used."""
    ranked, report = discover(cfg, root)
    if not ranked:
        raise RuntimeError("scrape exhausted every strategy: no valid English "
                           "education & science video found (report: %s)" % report.get("count"))
    best = ranked[0]
    # Light channel diversity: if the top candidate's channel already dominates
    # the used-history, prefer the best candidate from a different channel.
    try:
        ch_counts = {}
        for info in _history(cfg, root).get("used", {}).values():
            ch = _norm_channel((info or {}).get("channel") or "")
            if ch:
                ch_counts[ch] = ch_counts.get(ch, 0) + 1
        top_ch = max(ch_counts, key=lambda k: ch_counts[k]) if ch_counts else ""
        if top_ch and _norm_channel(best.get("channel")) == top_ch \
                and ch_counts[top_ch] >= 3:
            alt = next((m for m in ranked[1:]
                        if _norm_channel(m.get("channel")) != top_ch), None)
            if alt:
                C.log("[scrape] channel diversity: '%s' already used %d time(s) "
                      "-> switching to %s | %s"
                      % (top_ch, ch_counts[top_ch], alt.get("channel"),
                         alt.get("title", "")[:60]))
                best = alt
    except Exception as exc:  # noqa: BLE001
        C.log("[scrape] channel diversity skipped (%s)" % exc)
    C.log("[scrape] WINNER (%.1f/100, most popular in the niche): %s | %s | %s views"
          % (best["_score"], best.get("title"), best.get("channel"),
             format(int(float(best.get("view_count") or 0)), ",")))
    _mark_used(best["id"], cfg or vf_config.load_config(), root,
               note=best.get("title", ""), channel=best.get("channel", ""))
    return best, ranked


def mark_bad(vid, cfg, root, note="burned overlay / unusable"):
    """Blacklist a candidate whose downloaded source proved unusable."""
    _mark_used(vid, cfg, root, note=note)


# ---------------------------------------------------------------------------
# MOVIE NICHE (user directive): the bot takes THE best trending US movie,
# then THE most striking part of that film, and builds the edit on it.
# Sources live on trusted clip channels; discovery is driven by the US
# trending ranking (vf_movies), NOT by a fixed query bank.
#
# IMPORTANT: nothing is marked used at discovery/pick time - the caller marks
# the source ONLY after a successful render (a failed attempt must not burn
# a source or a trending movie; the SCENE memory in vf_scenes is the
# granularity that matters).
# ---------------------------------------------------------------------------
MOVIE_TRUSTED_CHANNELS = [
    "Movieclips", "JoBlo Movie Clips", "Rotten Tomatoes Coming Soon",
    "TopMovieClips", "Fandango", "IGN", "Screen Rant", "Looper Clips",
    "Warner Bros. Pictures", "Universal Pictures", "Sony Pictures",
    "Marvel Entertainment", "Marvel Studios", "Paramount Pictures",
    "20th Century Studios", "Walt Disney Studios", "Lionsgate Movies",
    "Focus Features", "A24",
]

# viral EDIT channels are also acceptable sources (scene-quality footage)
MOVIE_EDIT_CHANNELS = ["Legacy Edit", "edit", "4K Edit", "Cine_edit"]

# obvious NON-clip results (video-essay/recap channels) - dropped BEFORE the
# paced probing to save quota and time.
# v5: AI-SLOP markers added (the production defect - fake "movie" uploads
# built from AI-generated images, e.g. the 'Narrative Motion Studio' source):
# they advertise themselves as "AI film/movie", "generated", "concept trailer",
# "fan film" or by tool names. "AI" alone is NOT matched (real films carry it:
# 'A.I. Rising'...) - only when tied to generation/fake-film wording.
_MOVIE_AI_SLOP = (
    r"narrative motion|a\.?i\.?[- ]?(generated|film|movie|short|version)|"
    r"(generated|made) (by|with) (ai|midjourney|sora)|concept (trailer|film)|"
    r"fan (film|made)|midjourney|sora[- ]?(generated|film|movie)")
MOVIE_REJECT_TITLE = re.compile(
    r"\b(theory|explained|recap|recaps|review|reaction|breakdown|"
    r"ending explai|full movie|everything wrong|trivia|top \d+|"
    r"ranked|tier list|watch along|commentary)\b|" + _MOVIE_AI_SLOP, re.I)

_MOVIE_KINDS = ["clip", "scene", "trailer", "edit"]  # = vf_movies.search_queries order
_MOVIE_KIND_BONUS = {"clip": 9.0, "scene": 8.0, "trailer": 3.0, "edit": 5.0,
                     "full": 12.0}

# FULL-MOVIE mode (kinds=["full"]): the source IS the film itself (>=
# full_min_duration), so fan packaging must be rejected INSTEAD of "full movie"
# uploads (which MOVIE_REJECT_TITLE would drop).
_FULL_REJECT_TITLE = re.compile(
    r"\b(reaction|review|recap|explained|breakdown|commentary|tier list|"
    r"watch along|everything wrong|trailer|teaser|clip|scene|edit|amv|"
    r"soundtrack|score|behind the scenes|making of|cast|interview|"
    r"game movie|gameplay|longplay|playthrough|walkthrough|compilation|"
    r"top \d+|ranked)\b|" + _MOVIE_AI_SLOP, re.I)

# Junk CHANNEL names: gameplay/longplay channels upload "(Game Movie)"
# compilations and montage packs whose title can look like a real film
# (CI evidence: run 47190408320 burned a whole run on a gameplay upload).
# NOTE: applied to the NORMALIZED channel (spaces stripped, "Best Games"
# -> "bestgames"), so NO word boundaries: distinctive tokens must match
# inside concatenated names. Trusted studio names contain none of them.
_JUNK_CHANNEL_RE = re.compile(
    r"(games?|gaming|gameplay|walkthroughs?|longplays?|playthroughs?|"
    r"compilations?|top\s*\d+)", re.I)
_FULL_PART_PAT = re.compile(r"\bpart\s+(?:one|two|three|1|2|3)\b", re.I)


def _movie_channel_ok(entry):
    ch = _norm_channel(entry.get("channel") or entry.get("uploader") or "")
    if not ch:
        return False
    for t in MOVIE_TRUSTED_CHANNELS:
        tn = _norm_channel(t)
        if tn and tn in ch:
            return True
    return False


def _movie_name_key(title):
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", (title or "").lower())).strip()


def _movie_title_hit(entry, movie_title):
    """All significant words of the trending movie name appear in the title."""
    words = [w for w in _movie_name_key(movie_title).split() if len(w) >= 3]
    if not words:
        return False
    t = _movie_name_key(entry.get("title"))
    return all(w in t for w in words[:4])


def _movie_score(meta, movie_title, kind="clip"):
    """Virality + scene-fit score for a movie source candidate."""
    views = float(meta.get("view_count") or 0)
    score = 8.0 * math.log10(max(views, 10.0))          # absolute reach
    if _movie_channel_ok(meta):
        score += 25.0                                    # trusted clip channel
    if _movie_title_hit(meta, movie_title):
        score += 20.0                                    # matches the trending movie
    score += _MOVIE_KIND_BONUS.get(kind, 3.0)
    dur = float(meta.get("duration") or 0)
    if kind == "full":
        ft = (meta.get("title") or "").lower()
        if "full movie" in ft:
            score += 10.0                                # actual film upload
        if dur >= 3600.0:
            score += 6.0                                 # feature-length runtime
        if _FULL_PART_PAT.search(ft):
            score -= 8.0                                 # split "part 1/2" upload
    elif 180.0 <= dur <= 600.0:                          # clip-length sweet spot
        score += 10.0
    elif dur < 180.0:
        score += 4.0                                     # trailer/short scene
    try:
        dt = datetime.strptime((meta.get("upload_date") or ""), "%Y%m%d")
        age_days = max(0.0, (_utcnow() - dt.replace(tzinfo=timezone.utc)).total_seconds() / 86400.0)
        if age_days <= 60.0:
            score += 15.0                                # hot RIGHT NOW
        elif age_days <= 365.0:
            score += 8.0
    except ValueError:
        pass
    eng = float(meta.get("like_count") or 0)
    if views > 0:
        score += min(6.0, 100.0 * eng / views)           # engagement bonus
    # v6 QUALITY-FIRST: a 4K upload of the SAME film beats a 1080p one. The
    # Short is a 9:16 crop (~56 % of a 16:9 width), so 1080p yields a 607px
    # wide crop (below Shorts' 1080) while 2160p yields 1215px. Height is a
    # probe field: unknown (0) is neutral, never penalized.
    h = int(float(meta.get("height") or 0))
    if h >= 2160:
        score += 14.0
    elif h >= 1440:
        score += 8.0
    elif h >= 1080:
        score += 3.0
    elif h and h < 720:
        score -= 10.0
    return round(score, 1)


def discover_movies(cfg=None, root=None, batch_n=None, limit_per_query=8,
                    only_title=None, kinds=None):
    """Movie-mode source discovery, driven by the US trending ranking.

    For every movie of the rotating trending batch: trusted clip-channel
    searches -> cheap prefilter (reject video-essays, keep trusted channels
    and real title matches) -> paced full-metadata probing of the most
    viewed subset -> English/duration/channel gates -> ranked best-first.

    Returns (ranked, batch_movies). NEVER marks anything used.
    """
    cfg = cfg or vf_config.load_config()
    root = Path(root) if root else vf_config.ROOT
    mv = cfg.get("movies") or {}
    kinds = [str(k).strip().lower() for k in (kinds or []) if str(k).strip()]
    is_full = kinds == ["full"]
    if only_title:
        batch = [{"title": only_title}]
    else:
        import vf_movies
        trend = vf_movies.discover_cached()
        if not trend:
            raise RuntimeError(
                "movie discovery: no US trending movies found (every signal failed)")
        if batch_n:
            n = int(batch_n)
        elif is_full:
            n = int(mv.get("full_batch_n", 8))
        else:
            n = int(mv.get("per_run", 3))
        batch = vf_movies.next_batch(trend, n=n)
    hist = _history(cfg, root)
    used = set(hist.get("used", {}))
    min_dur = float(mv.get("min_source_duration", 90))
    max_dur = float(mv.get("max_source_duration", 1200))
    if is_full:
        # The full film itself: kind-aware duration gates, not clip gates.
        min_dur = float(mv.get("full_min_duration", 2400))
        max_dur = float(mv.get("full_max_duration", 14400))

    raw = []
    for movie in batch:
        title = (movie.get("title") or "").strip()
        if not title:
            continue
        if is_full:
            pairs = [("full", q) for q in
                     vf_movies.full_movie_queries(title, movie.get("year"))]
        else:
            pairs = list(zip(_MOVIE_KINDS, vf_movies.search_queries(title)))
        for kind, q in pairs:
            entries = _flat_search(q, limit_per_query)
            for e in entries:
                vid = e.get("id")
                if not vid:
                    continue
                # Full movies stay reusable across runs (scene-level anti-reuse
                # lives in used_scenes), so the used-vid filter is clip-only.
                if not is_full and vid in used:
                    continue
                raw.append(dict(e, movie=title, kind=kind))
            if kind in ("clip", "scene", "full"):
                time.sleep(0.5)                          # pacing
    dedup = {}
    for e in raw:
        dedup.setdefault(e["id"], e)
    C.log("[scrape] movie raw candidates: %d (batch=%s)"
          % (len(dedup), [m.get("title") for m in batch]))

    pre = []
    for e in dedup.values():
        t = e.get("title") or ""
        if e.get("kind") == "full":
            if _FULL_REJECT_TITLE.search(t):
                continue
            ch = _norm_channel(e.get("channel") or e.get("uploader") or "")
            if ch and _JUNK_CHANNEL_RE.search(ch):
                continue
        elif MOVIE_REJECT_TITLE.search(t):
            continue
        if _movie_channel_ok(e) or _movie_title_hit(e, e.get("movie")):
            pre.append(e)
    pre.sort(key=_views_of, reverse=True)
    probe_n = int(mv.get("probe_max", 10))
    ranked = []
    lowq = 0
    for e in pre[:probe_n]:
        meta = _probe_meta("https://www.youtube.com/watch?v=" + e["id"])
        if not meta:
            continue
        dur = float(meta.get("duration") or 0)
        if dur < min_dur or dur > max_dur:
            continue
        # v5.1 IMAGE-QUALITY FLOOR: reject KNOWN too-low probe heights
        # BEFORE any download (the user saw blurry sources). Unknown
        # height (0) passes - run_pipeline_movie re-checks post-download.
        mh = int(float(meta.get("height") or 0))
        min_h = int(mv.get("min_source_height", 720) or 0)
        if min_h > 0 and mh and mh < min_h:
            lowq += 1
            continue
        if not _is_english(meta, cfg):
            continue
        if _avoided(meta):
            continue
        if not _movie_channel_ok(meta) and not _movie_title_hit(meta, e.get("movie")):
            continue
        m = {
            "id": e["id"],
            "url": "https://www.youtube.com/watch?v=" + e["id"],
            "title": meta.get("title") or e.get("title"),
            "channel": meta.get("channel") or meta.get("uploader") or "",
            "duration": dur,
            "view_count": meta.get("view_count") or 0,
            "upload_date": meta.get("upload_date") or "",
            "movie": e.get("movie"),
            "kind": e.get("kind"),
            # v5.1: Most-Replayed heatmap + probe height carried to the
            # pipeline (fallback metadata keeps the audience signal even if
            # the pipeline's own probe fails).
            "heatmap": meta.get("heatmap") or [],
            "height": mh,
        }
        m["_score"] = _movie_score(meta, e.get("movie"), kind=e.get("kind") or "clip")
        ranked.append(m)
        time.sleep(0.6)                                  # paced probing
    if lowq:
        C.log("[scrape] image-quality floor: %d candidate(s) skipped (<%dp)"
              % (lowq, int(mv.get("min_source_height", 720) or 0)))
    ranked.sort(key=lambda m: -m["_score"])
    C.log("[scrape] movie ranking: %d valid source(s)" % len(ranked))
    for i, m in enumerate(ranked[:5], start=1):
        C.log("  #%02d %6.1f %-46s | %s | %.0fs | for '%s'"
              % (i, m["_score"], (m.get("title") or "")[:46],
                 m.get("channel"), m.get("duration") or 0, m.get("movie")))
    return ranked, batch


def pick_best_movie(cfg=None, root=None, skip_ids=None, only_title=None,
                    kinds=None):
    """Best movie source candidate or raise. Does NOT mark it used."""
    ranked, _batch = discover_movies(cfg, root, only_title=only_title, kinds=kinds)
    if skip_ids:
        ranked = [r for r in ranked if r["id"] not in set(skip_ids)]
    if not ranked:
        kind_word = "full movie" if (kinds and list(kinds) == ["full"]) else "clip"
        raise RuntimeError(
            "movie scrape exhausted: no valid %s source found for the "
            "trending batch" % kind_word)
    best = ranked[0]
    C.log("[scrape] MOVIE WINNER (%.1f/100): %s | %s | %s views | movie '%s'"
          % (best["_score"], best.get("title"), best.get("channel"),
             format(int(float(best.get("view_count") or 0)), ","),
             best.get("movie")))
    return best, ranked


def mark_used(vid, cfg=None, root=None, note="", channel=""):
    """Public: mark a source used (ONLY on successful renders)."""
    cfg = cfg or vf_config.load_config()
    root = Path(root) if root else vf_config.ROOT
    _mark_used(vid, cfg, root, note=note, channel=channel)
