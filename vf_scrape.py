"""ViralForge v2 - niche scraper: find THE best English true-crime video RIGHT NOW.

Pipeline of guarantees (never leave anything to chance):
 1. trusted CLEAN-SOURCE channels first (no burned logos, no burned subtitles:
    verified narrated-documentary channels) - direct channel /videos scrapes
    plus name-targeted searches;
 2. multiple rotating query strategies on YouTube via yt-dlp;
 3. flat-search harvest -> paced full-metadata enrichment of the top subset
    (trusted channels probed first);
 4. strict English filter (language field + heuristics, French is rejected);
 5. strict niche filter (true-crime relevance); talking-head channels avoided;
 6. virality scoring at scrape time (views/day momentum, engagement, recency);
 7. anti-repetition memory (data/used_videos.json);
 8. burned-overlay check for unknown channels (post-download, in bot.py);
 9. escalation ladder until at least one candidate exists:
    trusted+fresh -> fresh strict -> relaxed views -> wide recency -> evergreen
    -> web search (DuckDuckGo, YouTube-only targets).
The winner's YouTube URL feeds the existing ViralForge pipeline unchanged.
"""
import json
import math
import random
import re
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import vf_common as C
import vf_config

# ---------------------------------------------------------------------------
# CLEAN-SOURCE knowledge base (2026-11-18, owner-verified list)
# These channels publish narrated documentaries WITHOUT burned logos or
# burned-in subtitles: the bot can really reuse the footage.
# Talking-head channels are avoided (faces centered = unusable 9:16 crop).
# ---------------------------------------------------------------------------
TRUSTED_CLEAN_CHANNELS = [
    "Dr Insanity", "Rotten Mango", "MrBallen", "Scary Interesting",
    "Explore With Us", "JCS", "Disturban", "FactFaction", "Truly Criminal",
]
AVOID_CHANNELS = [
    "Bailey Sarian", "Kendall Rae", "Annie Elise", "Eleanor Neale",
]
# best-effort direct handles for /videos tab scrapes (failures are skipped)
TRUSTED_CHANNEL_URLS = [
    "https://www.youtube.com/@MrBallen/videos",
    "https://www.youtube.com/@ScaryInteresting/videos",
    "https://www.youtube.com/@RottenMango/videos",
    "https://www.youtube.com/@ExploreWithUs/videos",
    "https://www.youtube.com/@DrInsanity/videos",
    "https://www.youtube.com/@Disturban/videos",
    "https://www.youtube.com/@FactFaction/videos",
    "https://www.youtube.com/@TrulyCriminal/videos",
]
TRUSTED_QUERIES = [
    "Dr Insanity documentary full",
    "MrBallen mystery case",
    "Scary Interesting disturbing case",
    "Explore With Us interrogation",
    "Rotten Mango case documentary",
    "Disturban documentary case",
    "FactFaction case",
    "Truly Criminal documentary",
]

EN_STOP = set("the a an of and or in on at to for with from is are was were be been "
              "this that he she they it his her their case murder killed body police "
              "court trial judge crime documentary mystery unsolved solved missing "
              "kidnapped guilty innocent sentenced evidence suspect victim story".split())
FR_MARKERS = re.compile(
    r"\b(faits divers|affaire|enqu[eê]te|documentaire fr|meurtre|assassin|"
    r"fran[cç]ais|meurtres|vrai crime|police fr|jug[eé]|tribunal fr)\b", re.I)
CRIME_MARKERS = re.compile(
    r"\b(true crime|murder|killed|killer|homicide|unsolved|cold case|missing|"
    r"disappeared|kidnapp|abduct|body|detective|fbi|police|arrest|trial|convicted|"
    r"sentence|prison|crime scene|evidence|victim|tragedy|disaster|the case of|"
    r"what happened to|the disappearance of|the death of|the murder of)\b", re.I)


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
    p = Path(root) / cfg["scrape"]["history_file"]
    p.parent.mkdir(parents=True, exist_ok=True)
    forget = int(cfg["scrape"]["history_forget_days"])
    cutoff = _utcnow().timestamp() - forget * 86400
    hist["used"] = {k: v for k, v in hist.get("used", {}).items()
                    if float(v.get("ts", 0)) >= cutoff} if hist.get("used") else {}
    p.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")


def _pick_queries(cfg, attempt):
    """Deterministic-per-day rotation; attempt 0 prioritizes trusted channels."""
    bank = list(cfg["niche"]["queries"])
    day = int(_utcnow().strftime("%Y%m%d"))
    rng = random.Random(day * 31 + attempt * 977)
    rng.shuffle(bank)
    if attempt == 0:
        return TRUSTED_QUERIES + bank[:8]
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
        return None
    try:
        return json.loads(out.strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        return None


def _is_english(meta, cfg):
    lang = (meta.get("language") or "").lower()
    if lang:
        return lang.startswith("en")
    text = " ".join([meta.get("title") or "", (meta.get("description") or "")[:600],
                     " ".join(meta.get("tags") or [])[:300]])
    if FR_MARKERS.search(text):
        return False
    words = re.findall(r"[a-z']+", text.lower())
    if not words:
        return False
    en_ratio = sum(1 for w in words if w in EN_STOP) / max(8, len(words))
    return en_ratio >= 0.35 or (set(w for w in words) & EN_STOP) and len(words) > 10


def _is_niche(meta):
    text = "%s %s" % (meta.get("title") or "", (meta.get("description") or "")[:400])
    return bool(CRIME_MARKERS.search(text))


def _score(meta, cfg):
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
    vpd = views / age_days
    s_momentum = min(45.0, 45.0 * (math.log10(vpd + 1.0) / 5.0))
    s_engage = min(20.0, (likes / views * 400.0) if views else 0.0)
    s_recency = 25.0 * math.exp(-age_days / 30.0)
    s_rel = 10.0 if CRIME_MARKERS.search(meta.get("title") or "") else 0.0
    if 300 <= dur <= 2400:
        s_shape = 10.0
    elif 120 <= dur <= cfg["scrape"]["max_duration"]:
        s_shape = 6.0
    else:
        s_shape = 0.0
    s_clean = 40.0 if _trusted(meta) else 0.0     # clean-source guarantee
    s_avoid = -25.0 if _avoided(meta) else 0.0    # talking-head channels
    return round(min(100.0, s_momentum + s_engage + s_recency + s_rel + s_shape
                     + s_clean + s_avoid), 1)


def _enrich(cands, cfg, min_views, min_dur, max_dur):
    """Probe candidates (paced), trusted channels FIRST, until enough valid ones."""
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
        trusted = _trusted(meta)
        if not (min_dur <= dur <= max_dur):
            continue
        if views < min_views and not trusted:
            continue
        if not _is_english(meta, cfg):
            continue
        if not _is_niche(meta):
            continue
        meta["webpage_url"] = meta.get("webpage_url") or url
        meta["_score"] = _score(meta, cfg)
        kept.append(meta)
    # trusted clean sources win ties and dominate the ranking
    kept.sort(key=lambda m: (-(_trusted(m)), -m["_score"]))
    return kept


def check_burned_overlay(src_path, sample_n=10):
    """Detect burned logos / burned-in subtitles on a DOWNLOADED video.

    Samples frames across the timeline and looks for zones that are static
    across ALL frames (temporal std ~ 0) with strong text-like edges in the
    corners (logos) or the bottom strip (subtitles). Trusted clean channels
    skip this check. Returns (bad: bool, flagged_zones: list).
    """
    import tempfile
    import shutil
    from PIL import Image
    try:
        import numpy as np
    except ImportError:
        return False, []
    src = str(src_path)
    tmp = Path(tempfile.mkdtemp(prefix="vf_overlay_"))
    try:
        dur = C.ffprobe(src)["duration"] or 0
        if dur <= 0:
            return False, []
        step = max(2.0, dur / (sample_n + 1))
        for i in range(sample_n):
            t = step * (i + 1)
            cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                   "-ss", "%.1f" % t, "-i", src, "-frames:v", "1",
                   "-vf", "scale=480:-2", str(tmp / ("f%02d.png" % i))]
            code, _ = C.run(cmd, capture=True, timeout=60)
            if code != 0:
                return False, []
        files = sorted(tmp.glob("f*.png"))
        if len(files) < 4:
            return False, []
        frames = []
        for f in files:
            g = Image.open(f).convert("L")
            frames.append(np.asarray(g, dtype=np.float32))
        stack = np.stack(frames)                       # (n, h, w)
        h, w = stack.shape[1], stack.shape[2]
        tstd = stack.std(axis=0)                       # temporal std per pixel
        gy, gx = np.gradient(stack.mean(axis=0))
        grad = np.sqrt(gx ** 2 + gy ** 2)              # spatial edges
        zones = {
            "top-left": (slice(0, int(h * 0.20)), slice(0, int(w * 0.30))),
            "top-right": (slice(0, int(h * 0.20)), slice(int(w * 0.70), w)),
            "bottom-left": (slice(int(h * 0.82), h), slice(0, int(w * 0.30))),
            "bottom-right": (slice(int(h * 0.82), h), slice(int(w * 0.70), w)),
            "bottom-center": (slice(int(h * 0.80), h), slice(int(w * 0.30), int(w * 0.70))),
        }
        flagged = []
        for name, (sy, sx) in zones.items():
            z_std = tstd[sy, sx].mean()
            z_grad = grad[sy, sx].mean()
            static_overlay = z_std < 4.0 and z_grad > 14.0
            if name == "bottom-center":
                static_overlay = static_overlay and (grad[sy, sx] > 18).mean() > 0.02
            if static_overlay:
                flagged.append(name)
        bad = len([f for f in flagged if f != "bottom-center"]) >= 2 or \
            ("bottom-center" in flagged and len(flagged) >= 2)
        return bad, flagged
    except Exception as exc:  # noqa: BLE001
        C.log("[scrape] overlay check skipped (%s)" % exc)
        return False, []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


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


def _mark_used(vid, cfg, root, note=""):
    hist = _history(cfg, root)
    hist.setdefault("used", {})[vid] = {"ts": _utcnow().timestamp(), "note": note}
    _save_history(hist, cfg, root)


def discover(cfg=None, root=None, skip_ids=None):
    """Ranked list of valid English true-crime videos (best first). Escalates."""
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
        ("trusted+fresh", int(sc["recency_days"]), int(sc["min_views"]),
         int(sc["min_duration"]), int(sc["max_duration"])),
        ("fresh+strict", int(sc["recency_days"]), int(sc["min_views"]),
         int(sc["min_duration"]), int(sc["max_duration"])),
        ("fresh+relaxed-views", int(sc["recency_days"]), int(sc["min_views"]) // 5,
         int(sc["min_duration"]), int(sc["max_duration"])),
        ("wide-recency", 365, int(sc["min_views"]) // 10,
         int(sc["min_duration"]), int(sc["max_duration"])),
        ("evergreen", 3650, int(sc["min_views"]) // 20,
         int(sc["min_duration"]), int(sc["max_duration"])),
    ]
    ranked = []
    for attempt, (label, rec_days, min_views, min_dur, max_dur) in enumerate(attempts):
        sources = []
        # 0) direct trusted-channel /videos tab scrapes (clean sources first)
        if attempt == 0:
            for ch_url in TRUSTED_CHANNEL_URLS:
                entries = _flat_search(ch_url, 10)
                C.log("  [channel] %-55s -> %d recent" % (ch_url.split("youtube.com/")[-1], len(entries)))
                for e in entries:
                    if e.get("id") and e["id"] not in used:
                        sources.append(e)
        queries = _pick_queries(cfg, attempt)
        if attempt == 4:  # evergreen: classic formulations
            queries = ["true crime full documentary", "true crime cases solved years later",
                       "unsolved mysteries full episode", "real crime documentary 1 hour"] + queries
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
            continue
        # dedup + title-level French filter, trusted first in the probe order
        seen, pool = set(), []
        for e in sources:
            if e["id"] in seen:
                continue
            seen.add(e["id"])
            title = e.get("title") or ""
            if FR_MARKERS.search(title):
                continue
            pool.append(e)
        pool.sort(key=lambda e: -(_trusted(e)))
        pool = pool[: max(int(sc["max_candidates"]), 24)]
        enriched = _enrich(pool, cfg, min_views, min_dur, max_dur)
        if enriched:
            ranked = enriched
            C.log("[scrape] stage '%s' produced %d valid candidate(s)" % (label, len(ranked)))
            break
        C.log("[scrape] stage '%s' produced nothing valid -> escalating" % label)

    if not ranked:
        # FINAL escalation: web-wide search (still YouTube-only targets)
        C.log("[scrape] final escalation: web-wide search (DuckDuckGo site:youtube.com)")
        for q in ("true crime documentary full", "unsolved mystery documentary"):
            for url in _websearch_youtube_links(q, cap=8):
                meta = _probe_meta(url)
                time.sleep(float(sc["pacing_seconds"]))
                if not meta:
                    continue
                dur = float(meta.get("duration") or 0)
                if not (int(sc["min_duration"]) <= dur <= int(sc["max_duration"])):
                    continue
                if _avoided(meta) or not _is_english(meta, cfg) or not _is_niche(meta):
                    continue
                meta["webpage_url"] = meta.get("webpage_url") or url
                meta["_score"] = _score(meta, cfg)
                ranked.append(meta)
            if ranked:
                ranked.sort(key=lambda m: (-(_trusted(m)), -m["_score"]))
                break

    ranked.sort(key=lambda m: (-(_trusted(m)), -m["_score"]))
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
                           "true-crime video found (report: %s)" % report.get("count"))
    best = ranked[0]
    C.log("[scrape] WINNER (%.1f/100, trusted=%s): %s | %s | %s views"
          % (best["_score"], _trusted(best), best.get("title"), best.get("channel"),
             format(int(float(best.get("view_count") or 0)), ",")))
    _mark_used(best["id"], cfg or vf_config.load_config(), root, note=best.get("title", ""))
    return best, ranked


def mark_bad(vid, cfg, root, note="burned overlay / unusable"):
    """Blacklist a candidate whose downloaded source proved unusable."""
    _mark_used(vid, cfg, root, note=note)
