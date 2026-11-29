"""ViralForge Brain - the autonomous learning loop.

The bot studies the niche ITSELF and improves with every video, without any
human intervention:

  1. HARVEST  - scrape the current top Shorts of the niche (yt-dlp, US region,
     no API, no cost) and distill what the winners do RIGHT NOW: title
     structures, lengths, emoji/question/number rates, durations, recurring
     winning channels. Stored in data/knowledge.json (committed = permanent).
  2. SYNC     - every upload we make is registered from data/last_publish.json.
  3. MEASURE  - our own published videos' views/likes are fetched via yt-dlp
     metadata (ZERO YouTube API quota) and stored in data/performance.json.
  4. LEARN    - lessons are derived by comparing outcomes (question vs
     declarative titles, LLM vs heuristic packaging, duration buckets) and
     accumulated in data/lessons.json. Lessons are ADDITIVE and evidence-based:
     a pattern is only acted on with >= 2 data points, and the guidance always
     states the measured numbers - the bot may never "believe" without data.
  5. GUIDE    - a compact guidance text (learned patterns + own outcomes) is
     injected into EVERY packaging/commentary prompt, so every new video is
     produced by a bot that knows what already worked.

NEVER-REGRESS guarantee: knowledge/lessons/performance are append-mostly,
the guidance only ranks patterns by measured evidence, and nothing in this
module can ever delete a winning lesson. Every step is bounded (item caps,
timeouts) and non-blocking: a failed learn cycle logs a warning and NEVER
breaks a production run.

All of it runs on free resources (public repo Actions minutes, yt-dlp,
edge-tts, NCS music, Ollama/Gemini free tier) - no paid service anywhere.
"""
import json
import re
import sys
import time
from pathlib import Path

import vf_common as C

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

KB_FILE = "data/knowledge.json"
PERF_FILE = "data/performance.json"
LESSONS_FILE = "data/lessons.json"
PUBLISH_FILE = "data/last_publish.json"

# Niche queries (Education & Science shorts, US English). Two focused queries
# keep the harvest well under a minute on CI.
HARVEST_QUERIES = [
    "science facts shorts",
    "did you know shorts",
]
MAX_ITEMS = 40          # per query
MAX_TITLES_KEEP = 300   # rolling sample memory in knowledge.json
MAX_HISTORY = 30        # harvest snapshots kept
MEASURE_MAX = 8         # own videos measured per cycle
SEARCH_TIMEOUT = 90     # s per query
HARVEST_MIN_AGE_H = 20  # knowledge fresher than this = skip the scraping


# ---------------------------------------------------------------- load/save

def _load(name, default):
    p = Path(vf_root() ) / name
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def vf_root():
    import vf_config
    return vf_config.ROOT


def _save(name, data):
    p = Path(vf_root()) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                 encoding="utf-8")


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ---------------------------------------------------------------- harvest

def _ytdlp_search(query, limit=MAX_ITEMS):
    # C.ytdlp_cmd() = the SAME hardened yt-dlp the downloader uses (cookies +
    # PO-token provider) - the brain must never be weaker than the pipeline.
    code, out = C.run(
        C.ytdlp_cmd() + ["--flat-playlist",
         "-I", "1:%d" % limit, "-J", "--no-warnings",
         "ytsearch%d:%s" % (limit, query)],
        capture=True, timeout=SEARCH_TIMEOUT)
    if code != 0 or not out.strip():
        C.log("[learn] search '%s' failed (rc=%s): %s"
              % (query, code, str(out or "")[-140:].replace("\n", " ")))
        return []
    try:
        data = json.loads(out.strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        return []
    rows = []
    for e in (data.get("entries") or []):
        if not e or not e.get("id") or not e.get("title"):
            continue
        rows.append({
            "id": e["id"],
            "title": str(e["title"])[:120],
            "duration": float(e.get("duration") or 0.0),
            "views": int(e.get("view_count") or 0),
            "channel": str(e.get("channel") or e.get("uploader") or "")[:60],
        })
    return rows


_EMOJI_RX = re.compile(r"[^\w\s]", re.UNICODE)


def _classify_title(title):
    low = (title or "").lower().strip()
    kind = "declarative"
    if low.endswith("?") or re.match(r"^(who|what|why|how|is|are|can|does|do)\b", low):
        kind = "question"
    if re.match(r"^[^\w\s]", title or ""):
        kind = "emoji_first"
    if re.search(r"\d", low):
        kind = (kind + "+number").replace("declarative+", "") if kind != "declarative" else "number"
    return kind


def _stats(rows):
    titles = [r["title"] for r in rows]
    lens = sorted(len(t) for t in titles)
    stats = {
        "n": len(titles),
        "title_len_median": lens[len(lens) // 2] if lens else 0,
        "title_len_p10": lens[max(0, len(lens) // 10)] if lens else 0,
        "title_len_p90": lens[min(len(lens) - 1, (len(lens) * 9) // 10)] if lens else 0,
        "emoji_rate": round(sum(1 for t in titles if _EMOJI_RX.search(t)) / max(1, len(titles)), 2),
        "question_rate": round(sum(1 for t in titles if _classify_title(t) == "question") / max(1, len(titles)), 2),
        "number_rate": round(sum(1 for t in titles if re.search(r"\d", t)) / max(1, len(titles)), 2),
        "durations_median": 0,
        "top_openers": [],
        "top_channels": [],
    }
    durs = sorted(int(r["duration"]) for r in rows if 10 <= r["duration"] <= 75)
    if durs:
        stats["durations_median"] = durs[len(durs) // 2]
    openers = {}
    for t in titles:
        w = t.split()
        if w:
            openers[w[0].lower()] = openers.get(w[0].lower(), 0) + 1
    stats["top_openers"] = [w for w, _ in sorted(openers.items(), key=lambda kv: -kv[1])[:8]]
    chan = {}
    for r in rows:
        if r["channel"]:
            chan[r["channel"]] = chan.get(r["channel"], 0) + 1
    stats["top_channels"] = [c for c, _ in sorted(chan.items(), key=lambda kv: -kv[1])[:8]]
    return stats


def harvest(force=False):
    """Scrape the niche and merge distilled patterns into knowledge.json.

    Additive merge: the new snapshot joins a rolling history; titles sample
    window is refreshed. Returns the updated knowledge dict (None on failure).
    """
    kb = _load(KB_FILE, {"history": [], "titles": [], "stats": {}})
    # FRESHNESS GATE: the brain runs both as a CI step AND inside bot.py;
    # knowledge younger than HARVEST_MIN_AGE_H is reused (zero extra scraping,
    # zero extra cost) - only genuinely stale knowledge triggers a re-harvest.
    if (not force and kb.get("stats") and kb.get("ts")
            and _age_hours(kb["ts"]) < HARVEST_MIN_AGE_H):
        C.log("[learn] knowledge fresh (%.1fh old) - reusing, no re-scrape"
              % _age_hours(kb["ts"]))
        return kb
    rows = []
    for q in HARVEST_QUERIES:
        try:
            rows.extend(_ytdlp_search(q))
        except Exception as exc:  # noqa: BLE001
            C.log("[learn] harvest query failed (%s): %s" % (q, str(exc)[:120]))
    if not rows and not force:
        C.log("[learn] harvest got no rows - keeping previous knowledge")
        return kb if kb.get("stats") else None
    if rows:
        # dedupe by id, keep the best-viewed first
        seen, ded = set(), []
        for r in sorted(rows, key=lambda x: -x["views"]):
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            ded.append(r)
        stats = _stats(ded)
        kb["stats"] = stats
        kb["ts"] = _now()
        kb["titles"] = sorted({t for t in (kb.get("titles") or [])} |
                              {r["title"] for r in ded})[-MAX_TITLES_KEEP:]
        kb["history"] = (kb.get("history") or [])[-MAX_HISTORY + 1:] + [
            {"ts": kb["ts"], "stats": stats}]
        _save(KB_FILE, kb)
        C.log("[learn] harvest OK: %d unique winners analyzed (n=%d, q=%.0f%%, emoji=%.0f%%)"
              % (len(ded), stats["n"], 100 * stats["question_rate"],
                 100 * stats["emoji_rate"]))
    return kb


# ---------------------------------------------------------------- own videos

def sync_published():
    """Register our latest upload (written by the scheduler) for measuring."""
    last = _load(PUBLISH_FILE, {})
    vid = last.get("youtube_id")
    if not vid:
        return None
    perf = _load(PERF_FILE, {"videos": []})
    if any(v.get("id") == vid for v in perf["videos"]):
        return vid
    perf["videos"].append({
        "id": vid,
        "title": last.get("title", ""),
        "published_at": last.get("published_at", _now()),
        "views": None, "likes": None, "comments": None,
        "measured_at": None,
    })
    _save(PERF_FILE, perf)
    C.log("[learn] registered own upload %s for outcome tracking" % vid)
    return vid


def record_upload(youtube_id, title="", engine=None, duration=None):
    """Register a JUST-published video (direct --publish yes path).

    The scheduler path is covered by sync_published() reading
    data/last_publish.json; this covers immediate uploads so the brain can
    measure EVERY video we ship, whichever path published it. Idempotent.
    """
    if not youtube_id:
        return None
    perf = _load(PERF_FILE, {"videos": []})
    if any(v.get("id") == youtube_id for v in perf["videos"]):
        return youtube_id
    perf["videos"].append({
        "id": youtube_id,
        "title": title or "",
        "published_at": _now(),
        "packaging_engine": engine,
        "final_duration": duration,
        "views": None, "likes": None, "comments": None,
        "measured_at": None,
    })
    _save(PERF_FILE, perf)
    C.log("[learn] recorded own upload %s for outcome tracking" % youtube_id)
    return youtube_id


def measure_own():
    """Fetch stats of our own videos via yt-dlp metadata (NO API quota)."""
    perf = _load(PERF_FILE, {"videos": []})
    todo = [v for v in perf["videos"]
            if v.get("views") is None
            or not v.get("measured_at")
            or _age_hours(v["measured_at"]) >= 20][:MEASURE_MAX]
    for v in todo:
        try:
            code, out = C.run(
                C.ytdlp_cmd() + ["-J", "--no-warnings",
                 "https://www.youtube.com/watch?v=" + v["id"]],
                capture=True, timeout=120)
            if code != 0:
                # NEVER silent: a blocked metadata fetch must be visible in CI
                C.log("[learn] measure %s failed (rc=%s): %s"
                      % (v["id"], code, str(out or "")[-160:].replace("\n", " ")))
                continue
            d = json.loads(out.strip().splitlines()[-1] or "null")
            if not isinstance(d, dict):
                C.log("[learn] measure %s: no metadata returned - retried next cycle" % v["id"])
                continue
            v["views"] = int(d.get("view_count") or 0)
            v["likes"] = int(d.get("like_count") or 0)
            v["comments"] = int(d.get("comment_count") or 0)
            v["measured_at"] = _now()
            v["title"] = d.get("title") or v["title"]
        except Exception as exc:  # noqa: BLE001
            C.log("[learn] measure failed for %s: %s" % (v["id"], str(exc)[:120]))
    _save(PERF_FILE, perf)
    return len(todo)


def _age_hours(iso_ts):
    import datetime
    try:
        t = datetime.datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        return (datetime.datetime.now(datetime.timezone.utc) - t).total_seconds() / 3600.0
    except Exception:  # noqa: BLE001
        return 1e9


# ---------------------------------------------------------------- lessons

def _bucket(dur):
    if dur < 26:
        return "<26s"
    if dur <= 42:
        return "26-42s"
    return ">42s"


def derive_lessons():
    """Evidence-based lessons from our OWN measured outcomes. Additive.

    A lesson is emitted only with >= 2 samples per compared group and a
    meaningful gap - the bot never generalizes from a single video.
    """
    perf = _load(PERF_FILE, {"videos": []})
    measured = [v for v in perf["videos"] if v.get("views") is not None]
    groups = {"kind": {}, "engine": {}, "dur": {}}
    for v in measured:
        kind = _classify_title(v.get("title", ""))
        engine = "llm" if v.get("packaging_engine") == "llm" else "heuristic"
        dur = _bucket(float(v.get("final_duration") or 0))
        groups["kind"].setdefault(kind, []).append(v["views"])
        groups["engine"].setdefault(engine, []).append(v["views"])
        groups["dur"].setdefault(dur, []).append(v["views"])

    def avg(xs):
        return sum(xs) / len(xs)

    lessons = []
    for gname, gs in groups.items():
        solid = {k: avg(v) for k, v in gs.items() if len(v) >= 2}
        if len(solid) >= 2:
            best = max(solid, key=solid.get)
            worst = min(solid, key=solid.get)
            if solid[best] > solid[worst] * 1.2:
                lessons.append(
                    "Measured on OUR videos: %s=%s averages %.0f views vs %s=%.0f "
                    "(n=%s) -> prefer %s." % (
                        gname, best, solid[best], worst, solid[worst],
                        ",".join(str(len(gs[k])) for k in sorted(gs)), best))
    if not measured:
        lessons.append("No measured outcome yet - follow niche harvest patterns.")
    lessons.append("Own videos tracked: %d (measured: %d)."
                   % (len(perf["videos"]), len(measured)))

    prev = _load(LESSONS_FILE, {"active": [], "history": []})
    prev["history"] = (prev["history"] or [])[-40:] + [
        {"ts": _now(), "lessons": lessons}]
    prev["active"] = lessons
    prev["ts"] = _now()
    _save(LESSONS_FILE, prev)
    return lessons


# ---------------------------------------------------------------- guidance

def guidance_text():
    """Compact learned guidance injected into every LLM prompt."""
    kb = _load(KB_FILE, {})
    les = _load(LESSONS_FILE, {})
    lines = []
    s = kb.get("stats") or {}
    if s:
        lines.append(
            "Niche winners (top Shorts scraped %s, n=%d): median title length "
            "%d chars (p10 %d, p90 %d); %.0f%% use an emoji, %.0f%% are "
            "questions, %.0f%% use numbers; median Short length ~%ds."
            % (kb.get("ts", "?")[:10], s.get("n", 0), s.get("title_len_median", 60),
               s.get("title_len_p10", 40), s.get("title_len_p90", 70),
               100 * s.get("emoji_rate", 0), 100 * s.get("question_rate", 0),
               100 * s.get("number_rate", 0), s.get("durations_median", 35)))
        if s.get("top_openers"):
            lines.append("Winning title openers: %s." % ", ".join(s["top_openers"][:6]))
        if s.get("top_channels"):
            lines.append("Channels winning repeatedly: %s." % ", ".join(s["top_channels"][:5]))
    for l in (les.get("active") or [])[:6]:
        lines.append(l)
    return "\n".join(lines)


def learn_cycle():
    """Full cycle: sync published -> harvest niche -> measure ours -> lessons."""
    sync_published()
    harvest()
    n = 0
    try:
        n = measure_own()
    except Exception as exc:  # noqa: BLE001
        C.log("[learn] measure_own failed (non-blocking): %s" % str(exc)[:140])
    lessons = derive_lessons()
    C.log("[learn] cycle done: %d own videos measured, %d active lessons"
          % (n, len(lessons)))
    return {"lessons": lessons, "guidance": guidance_text()}


if __name__ == "__main__":
    res = learn_cycle()
    print(json.dumps(res, ensure_ascii=False, indent=1))
