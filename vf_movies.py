# -*- coding: utf-8 -*-
"""ViralForge v4 - MOVIE NICHE pivot: discover the most TRENDING movies in the
UNITED STATES right now (the film the bot should edit TODAY).

Directive (user): the bot must scrape the web to find the best trending US
movie, then pick THE most striking part of that film and build the edit on it.
The same film may be reused when several striking parts exist - but never the
same part (enforced by vf_scenes.used-window overlap checks, not here).

Signal cascade (all verified reachable 2026-12-02):
  1. TMDB  /trending/movie/day + /week + /movie/now_playing (region=US,
     language=en-US) - the social-trend gold standard. Free key: env
     TMDB_API_KEY or tmdb_key.txt (repo root / C:/temp/viralforge / ~/.viralforge).
     Absent key -> skipped silently, keyless sources still deliver.
  2. BoxOfficeMojo weekend chart (NO key, HTML table - verified parse 56 rows).
  3. Google Trends RSS geo=US (NO key - verified: currently carries
     "spider-man brand new day netflix" among the US top queries).
  4. Google News RSS US "movie" headlines (NO key - verified 200) as a
     name-frequency boost.

Output: data/trending_movies.json - {"ts", "region": "US", "movies": [
  {"title", "year", "score", "sources", "tmdb_rank_day/week", "popularity",
   "overview", "bom_rank", "trends_hit", "news_hits"}...]} ranked best-first,
cached (TREND_CACHE_HOURS) and committed by the CI like the rest of data/.

Failures are graceful: each source failure logs and yields [] - the merge
still returns whatever sources answered (a partial ranking beats no run).
"""
import html
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import vf_common as C

TREND_CACHE_HOURS = 10.0
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

_BOM_ROW = re.compile(
    r'<td[^>]*mojo-field-type-release[^>]*>\s*<a[^>]*href="[^"]*"[^>]*>\s*([^<]+?)\s*</a>', re.S)
_RSS_TITLE = re.compile(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", re.S)
_YEAR_PAT = re.compile(r"\b(19|20)\d{2}\b")


def _norm(title):
    """Loose comparable key: lowercase, alnum+spaces only, 'the ' dropped."""
    t = re.sub(r"[^a-z0-9 ]+", " ", (title or "").lower())
    t = re.sub(r"\s+", " ", t).strip()
    if t.startswith("the "):
        t = t[4:]
    return t.strip()


def _fetch(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


# ---------------------------------------------------------------- sources --

def from_boxofficemojo():
    """US weekend box office (theatrical heat) - keyless, rank-ordered."""
    try:
        page = _fetch("https://www.boxofficemojo.com/weekend/")
    except Exception as exc:  # noqa: BLE001
        C.log("[movies] boxofficemojo failed: %s" % str(exc)[:120])
        return []
    seen, out = set(), []
    for raw in _BOM_ROW.findall(page):
        title = html.unescape(raw).strip()
        key = _norm(title)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(title)
        if len(out) >= 40:
            break
    C.log("[movies] boxofficemojo: %d title(s)" % len(out))
    return out


def from_google_trends():
    """Current US trending search queries - keyless social-pulse bonus."""
    try:
        xml = _fetch("https://trends.google.com/trending/rss?geo=US")
    except Exception as exc:  # noqa: BLE001
        C.log("[movies] google trends failed: %s" % str(exc)[:120])
        return []
    titles = [html.unescape(t).strip() for t in _RSS_TITLE.findall(xml)][1:]
    C.log("[movies] google trends US: %d quer(ies)" % len(titles))
    return titles


def from_google_news():
    """US movie headlines - keyless buzz proxy (name-frequency boost)."""
    try:
        xml = _fetch("https://news.google.com/rss/search?q=movie&hl=en-US"
                     "&gl=US&ceid=US:en")
    except Exception as exc:  # noqa: BLE001
        C.log("[movies] google news failed: %s" % str(exc)[:120])
        return []
    titles = [html.unescape(t).strip() for t in _RSS_TITLE.findall(xml)][1:]
    C.log("[movies] google news US: %d headline(s)" % len(titles))
    return titles


def _tmdb_headers_and_params():
    key = (os.environ.get("TMDB_API_KEY") or "").strip()
    if not key:
        for cand in (Path(__file__).parent / "tmdb_key.txt",
                     Path("C:/temp/viralforge/tmdb_key.txt"),
                     Path.home() / ".viralforge" / "tmdb_key.txt"):
            if cand.is_file():
                try:
                    key = cand.read_text(encoding="utf-8").strip().splitlines()[0].strip()
                except OSError:
                    key = ""
                if key:
                    break
    if not key:
        return None, None
    if len(key) > 40 or key.startswith("eyJ"):
        return {"Authorization": "Bearer " + key}, {}
    return {"User-Agent": UA}, {"api_key": key}


def from_tmdb():
    """TMDB trending day+week and now_playing, region US (needs free key)."""
    headers, params = _tmdb_headers_and_params()
    if not headers:
        C.log("[movies] TMDB: no key (TMDB_API_KEY / tmdb_key.txt) - skipped")
        return {}
    import urllib.parse
    out = {}
    for kind, weight in (("trending/movie/day", 3),
                         ("trending/movie/week", 2),
                         ("movie/now_playing", 1)):
        url = ("https://api.themoviedb.org/3/%s?language=en-US&region=US&"
               % kind) + urllib.parse.urlencode(params)
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:  # noqa: BLE001
            C.log("[movies] TMDB %s failed: %s" % (kind, str(exc)[:120]))
            continue
        for rank, it in enumerate(data.get("results") or [], start=1):
            title = (it.get("title") or it.get("original_title") or "").strip()
            if not title:
                continue
            year = (it.get("release_date") or "")[:4]
            out.setdefault(_norm(title), {
                "title": title, "year": year,
                "release_date": (it.get("release_date") or ""),
                "overview": (it.get("overview") or "")[:300],
                "popularity": float(it.get("popularity") or 0.0),
                "ranks": [],
            })["ranks"].append((kind, rank, weight))
        time.sleep(0.4)
    C.log("[movies] TMDB: %d unique title(s)" % len(out))
    return out


# ------------------------------------------------------------ entity logic --
_STOP_TOKENS = {"the", "and", "official", "movie", "trailer", "film",
                "part", "hd", "4k", "full", "video", "watch", "free"}


def _tokens(title):
    """Significant lowercase tokens of a movie title (stop words dropped)."""
    return {w for w in re.findall(r"[a-z0-9]+", (title or "").lower())
            if len(w) >= 3 and w not in _STOP_TOKENS}


def _same_movie(a, b):
    """True when two titles refer to the same film (token overlap).

    Fixes the production bug behind 5 'Moonwalker' videos in ~34 h:
    'Michael Jackson - Moonwalker' and 'Moonwalker' carry different _norm
    keys, so the old ranking held TWO entries for ONE film and the rotating
    batch kept re-serving it. Jaccard-style overlap on significant tokens:
    the smaller set mostly contained in the other one means the same movie.
    """
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    return len(ta & tb) / min(len(ta), len(tb)) >= 0.6


def _consolidate(table):
    """Merge table entries that are the same movie under different keys."""
    keep = []
    for key, e in list(table.items()):
        target = None
        for k2, e2 in keep:
            if _same_movie(e.get("title") or "", e2.get("title") or ""):
                target = (k2, e2)
                break
        if target is None:
            keep.append((key, e))
            continue
        _, t2 = target
        t2["score"] = t2.get("score", 0.0) + e.get("score", 0.0)
        t2["sources"] = sorted(set(t2.get("sources") or [])
                               | set(e.get("sources") or []))
        for f in ("bom_rank", "trends_hit", "news_hits",
                  "tmdb_rank_day", "tmdb_rank_week"):
            if e.get(f) and not t2.get(f):
                t2[f] = e[f]
        t2["popularity"] = max(t2.get("popularity") or 0.0,
                               e.get("popularity") or 0.0)
        if len(e.get("title") or "") > len(t2.get("title") or ""):
            t2["title"] = e["title"]
        table.pop(key, None)


def _is_released(movie):
    """Usable only when US audiences can already WATCH the film.

    Cuts the class of defects where the only YouTube sources of an UNRELEASED
    movie are fake 'full movie' AI uploads (Toy Story 5, Spider-Man BND...
    seen in data/last_production.json). Evidence ladder: an explicit TMDB
    release date in the past = out; a past year = out; the CURRENT year needs
    corroboration that it is actually in theaters/streaming (BoxOfficeMojo
    chart or TMDB now_playing); no year at all = only BOM corroboration.
    """
    today = datetime.now(timezone.utc).date()
    rd = (movie.get("release_date") or "").strip()
    if rd:
        try:
            return datetime.strptime(rd, "%Y-%m-%d").date() <= today
        except ValueError:
            pass
    year = str(movie.get("year") or "").strip()[:4]
    if year.isdigit():
        y = int(year)
        if y < today.year:
            return True
        if y > today.year:
            return False
        # current year: real availability must be corroborated
        return bool(movie.get("bom_rank")) \
            or "now_playing" in (movie.get("sources") or [])
    return bool(movie.get("bom_rank"))


# ------------------------------------------------------- per-movie cooldown --

def _cursor_path(root=None):
    """Rotation cursor file - injectable for tests (never touch repo state)."""
    root = Path(root) if root else Path(__file__).parent
    return root / "data" / "movie_cursor.json"


def _runs_path(root=None):
    root = Path(root) if root else Path(__file__).parent
    return root / "data" / "movie_runs.json"


def _load_runs(root=None):
    try:
        return json.loads(_runs_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}


def record_movie_run(title, root=None):
    """Cooldown bookkeeping - call AFTER a successful render of this movie.

    bot.py calls this so the same film cannot be re-picked by next_batch
    until the cooldown expires (a re-run WITH a different striking part is
    still possible later - scene-level anti-reuse lives in vf_scenes).
    """
    path = _runs_path(root)
    path.parent.mkdir(exist_ok=True)
    runs = _load_runs(root)
    key = _norm(title)
    e = runs.get(key) or {"runs": 0}
    e["runs"] = int(e.get("runs") or 0) + 1
    e["ts"] = time.time()
    e["last_title"] = title
    runs[key] = e
    path.write_text(json.dumps(runs, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    return e


def _cooling_down(entry, cooldown_h):
    try:
        return (time.time() - float((entry or {}).get("ts") or 0)) \
            < float(cooldown_h) * 3600.0
    except (TypeError, ValueError):
        return False


# --------------------------------------------------------- trailer velocity --

def trailer_velocity(movie_title):
    """Views-per-day of the top '{title} official trailer' YouTube result.

    The chart-based cascade above can lag a viral trailer by days; trailer
    velocity is the fastest measurable 'people care RIGHT NOW' signal.
    One paced yt-dlp metadata probe per call (NO download, no API quota).
    Returns 0.0 on any failure - the bonus is opportunistic, never blocking.
    VF_TRAILER_VELOCITY=0 disables (e.g. quota-preservation runs).
    """
    if os.environ.get("VF_TRAILER_VELOCITY", "1") == "0":
        return 0.0
    q = "ytsearch1:%s official trailer" % (movie_title or "").strip()
    try:
        import yt_dlp
        opts = {"quiet": True, "no_warnings": True, "skip_download": True,
                "socket_timeout": 20}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(q, download=False)
        entries = (info or {}).get("entries") or []
        e = entries[0] if entries else None
        if not e:
            return 0.0
        views = float(e.get("view_count") or 0)
        ts = float(e.get("timestamp") or e.get("release_timestamp") or 0)
        if views <= 0 or ts <= 0:
            return 0.0
        age_days = max(1.0, (time.time() - ts) / 86400.0)
        return views / age_days
    except Exception as exc:  # noqa: BLE001
        C.log("[movies] trailer velocity failed (%s): %s"
              % ((movie_title or "")[:40], str(exc)[:90]))
        return 0.0


# ------------------------------------------------------------------ merge --

def _movies_cfg():
    """Merged [movies] config (DEFAULTS + TOML) - best effort, never raises."""
    try:
        import vf_config
        return ((vf_config.load_config() or {}).get("movies") or {})
    except Exception:  # noqa: BLE001
        return {}


def _apply_year_policy(ranked, min_year=0, boost=True):
    """Recency policy (v5.1): drop films older than min_year, boost fresh hits.

    The user kept getting OLD movies edited while RECENT favorites trended.
    Bonus (boost=True): +18 for the current or previous year ('hot'), +10
    within 3 years ('recent') - enough to flip a tie, never enough to wash
    out the multi-source chart consensus. Unknown years pass unboosted (the
    release gate already vetted them). boost=False = DROP-ONLY mode for the
    CACHE path (a v5.1 cache was already boosted at discovery time -
    re-boosting would double-count). Returns (kept, dropped_titles).
    """
    this_year = time.gmtime().tm_year
    kept, dropped = [], []
    for e in ranked:
        try:
            y = int(str(e.get("year") or "")[:4])
        except (TypeError, ValueError):
            y = 0
        if min_year and y and y < min_year:
            dropped.append(e.get("title") or "?")
            continue
        if boost and y >= this_year - 1:
            e["score"] = round(float(e.get("score") or 0.0) + 18.0, 1)
            e["recency"] = "hot"
        elif boost and y >= this_year - 3:
            e["score"] = round(float(e.get("score") or 0.0) + 10.0, 1)
            e["recency"] = "recent"
        kept.append(e)
    return kept, dropped


def from_reddit():
    """Fils US qui parlent des films en ce moment (vf_buzz, best-effort).

    Renvoie [] si Reddit/PullPush sont injoignables : la decouverte garde
    alors ses signaux historiques (BOM, Trends, News, TMDB).
    """
    try:
        import vf_buzz
        return vf_buzz.from_reddit()
    except Exception as exc:  # noqa: BLE001
        C.log("[movies] reddit sweep KO: %s" % str(exc)[:120])
        return []


def _match_thread(thread_title, keys):
    """Cle du film le plus LONG present dans un titre de fil.

    "Dune" matche 'Dune Part Two' ? Non : on garde la cle la plus longue
    contenue, sinon le fil 'Dune Part Two ending' alimenterait 'Dune'.
    """
    t = " %s " % _norm(thread_title)
    best = ""
    for k in keys:
        if len(k) < 4:
            continue
        if (" %s " % k) in t and len(k) > len(best):
            best = k
    return best


def discover_movies(max_movies=25):
    """Merge every reachable signal into one ranked US trending list."""
    table = {}
    for i, title in enumerate(from_boxofficemojo(), start=1):
        e = table.setdefault(_norm(title), {"title": title, "sources": [],
                                            "score": 0.0})
        e["bom_rank"] = i
        e["score"] += max(0.0, 25.0 - i) * 2.0
        e["sources"].append("bom")
    trends = [_norm(t) for t in from_google_trends() if t]
    headlines = [_norm(h) for h in from_google_news() if h]
    for key, e in table.items():
        if any(key and key in t for t in trends):
            e["trends_hit"] = True
            e["score"] += 25.0
            e["sources"].append("trends")
        hits = sum(1 for h in headlines if key and key in h)
        if hits:
            e["news_hits"] = hits
            e["score"] += min(16.0, hits * 4.0)
            e["sources"].append("news")
    for key, tm in from_tmdb().items():
        e = table.setdefault(key, {"title": tm["title"], "sources": [],
                                   "score": 0.0})
        e.setdefault("year", tm.get("year") or "")
        e.setdefault("overview", tm.get("overview") or "")
        e["popularity"] = tm.get("popularity", e.get("popularity", 0.0))
        e["sources"].append("tmdb")
        for kind, rank, weight in tm.get("ranks", []):
            e["score"] += max(0.0, 30.0 - rank) * weight
            if kind == "trending/movie/day":
                e["tmdb_rank_day"] = rank
            elif kind == "trending/movie/week":
                e["tmdb_rank_week"] = rank
    # OMNI (v7): catalogue large hors charts - liste Wikipedia des films US
    # de l'annee + popularite US JustWatch. Un titre ne rentre comme NOUVEAU
    # candidat que si son annee de sortie est connue et passee (le release gate
    # reste seul juge) ; les autres enrichissent un film deja classe.
    if _movies_cfg().get("omni_discovery", True):
        try:
            import vf_omni
            budget = int(_movies_cfg().get("omni_discovery_max", 40) or 0)
            this_year = time.gmtime().tm_year
            added = enriched = 0
            for item in vf_omni.discovery_titles(limit=140):
                key = _norm(item.get("title") or "")
                if not key:
                    continue
                if key in table:
                    if item.get("from") == "justwatch":
                        table[key]["score"] = round(
                            table[key].get("score", 0.0) + 8.0, 1)
                        table[key].setdefault("sources", []).append("justwatch")
                        enriched += 1
                    continue
                year = str(item.get("year") or "")
                if (added >= budget or not year.isdigit()
                        or int(year) > this_year
                        or item.get("from") != "justwatch"):
                    continue
                table[key] = {"title": item["title"].strip(), "year": year,
                              "sources": ["omni_justwatch"], "score": 10.0}
                added += 1
            C.log("[movies] omni: +%d hors charts, %d enrichi(s) JustWatch"
                  % (added, enriched))
        except Exception as exc:  # noqa: BLE001
            C.log("[movies] omni discovery unavailable (%s)" % str(exc)[:100])

    # REDDIT BUZZ + CONTROVERSY (v6, US-first): ce dont les Americains
    # PARLENT et se DISPUTENT, pas seulement ce qui est au box-office. Un
    # balayage unique (5 fils) est apparie aux candidats par titre ; le
    # score recompense le volume ET la polemique (une polemique = du clic).
    rthreads = from_reddit() if _movies_cfg().get("reddit_buzz", True) else []
    if rthreads:
        keys = list(table)
        by_movie = {}
        for t in rthreads:
            k = _match_thread(t["title"], keys)
            if k:
                by_movie.setdefault(k, []).append(t)
        for k, rows in by_movie.items():
            e = table.get(k)
            if not e:
                continue
            e["reddit_mentions"] = len(rows)
            e["reddit_upvotes"] = int(sum(r["score"] for r in rows))
            import vf_buzz
            contra = vf_buzz.controversy_score(
                [r["title"] + " " + r["text"] for r in rows])
            e["controversy"] = contra
            # log : 1 fil a 500 upvotes < 6 fils a 300 (consensus > coup)
            bump = min(45.0, 14.0 * len(rows) ** 0.5
                       + 0.9 * (e["reddit_upvotes"] ** 0.5) / 3.0)
            e["score"] = round(e["score"] + bump + 18.0 * contra, 1)
            e["sources"].append("reddit")
        C.log("[movies] reddit: %d thread(s) -> %d movie(s) scored"
              % (len(rthreads), len(by_movie)))
        for k, rows in sorted(by_movie.items(),
                              key=lambda kv: -len(kv[1]))[:5]:
            C.log("  reddit %-30s %2d fil(s) contra=%.2f | %s"
                  % (table[k].get("title", k)[:30], len(rows),
                     table[k].get("controversy") or 0.0,
                     rows[0]["title"][:60]))
    _consolidate(table)   # one film must never hold two ranking entries
    ranked = []
    dropped = []
    for e in table.values():
        if not e.get("title") or not e["sources"]:
            continue
        if not _is_released(e):
            dropped.append(e.get("title") or "?")
            continue
        e["score"] = round(e["score"], 1)
        ranked.append(e)
    if dropped:
        C.log("[movies] release gate dropped %d (unreleased/no watchable "
              "release): %s" % (len(dropped), ", ".join(dropped[:6])
                                + ("..." if len(dropped) > 6 else "")))
    # RECENCY POLICY (v5.1): apply BEFORE velocity probing so the paced
    # trailer probes follow the recency-boosted ranking.
    _min_year = int(_movies_cfg().get("min_year", 2015) or 0)
    ranked, ydrop = _apply_year_policy(ranked, _min_year)
    if ydrop:
        C.log("[movies] year policy dropped %d (before %s): %s"
              % (len(ydrop), _min_year or "any", ", ".join(ydrop[:5])
                 + ("..." if len(ydrop) > 5 else "")))
    # TRAILER VELOCITY (top candidates, 1 paced probe each): converts 'on a
    # chart' into 'audiences are watching it right now'. Bonus is capped so
    # one mega-trailer cannot wash out multi-source chart consensus.
    vel_n = int(os.environ.get("VF_VELOCITY_TOP", "12"))
    for e in ranked[:max(0, vel_n)]:
        vpd = trailer_velocity(e.get("title") or "")
        if vpd > 0:
            e["trailer_vpd"] = int(vpd)
            e["score"] = round(e["score"] + min(40.0, vpd / 4000.0), 1)
            e["sources"].append("trailer_velocity")
            time.sleep(0.8)          # paced probing
    ranked.sort(key=lambda e: (-e["score"], (e.get("bom_rank") or 99)))
    ranked = ranked[:max_movies]
    C.log("[movies] merged ranking: %d movie(s)" % len(ranked))
    for i, e in enumerate(ranked[:8], start=1):
        C.log("  #%02d %6.1f %-38s (%s) via %s"
              % (i, e["score"], e["title"][:38], e.get("year") or "?",
                 ",".join(sorted(set(e["sources"])))))
    return ranked


def load_cache(root=None):
    root = Path(root) if root else Path(__file__).parent
    path = root / "data" / "trending_movies.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        ts = float(data.get("ts") or 0)
        if time.time() - ts < TREND_CACHE_HOURS * 3600 and data.get("movies"):
            return data
    except (OSError, ValueError, json.JSONDecodeError):
        pass
    return None


def save_cache(movies, root=None):
    root = Path(root) if root else Path(__file__).parent
    path = root / "data" / "trending_movies.json"
    path.parent.mkdir(exist_ok=True)
    payload = {"ts": time.time(), "region": "US",
               "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "movies": movies}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    return path


def discover_cached(force=False, root=None):
    """Fresh-enough cached ranking, else discover and persist.

    The release gate ALSO applies to the cache: a ranking written before a
    code update (or by a run whose signals disagreed) must never re-serve an
    unreleased film for TREND_CACHE_HOURS - the cache is convenience, not a
    bypass of the watchability contract.
    """
    if not force:
        cached = load_cache(root)
        if cached:
            keep = [m for m in cached["movies"] if _is_released(m)]
            if len(keep) != len(cached["movies"]):
                C.log("[movies] cache: release gate dropped %d stale/unreleased "
                      "entr(y/ies)" % (len(cached["movies"]) - len(keep)))
            # v5.1: the year policy must hold on the CACHE path too - a cache
            # written before the policy existed (or by a run whose discovery
            # lacked years) would otherwise re-serve pre-min_year films for
            # TREND_CACHE_HOURS ('The Holiday' 2006 re-batched at 16:06).
            # Drop-only: a v5.1 cache was already boosted at discovery.
            _min_year = int(_movies_cfg().get("min_year", 2015) or 0)
            if _min_year:
                keep, ydrop = _apply_year_policy(keep, _min_year, boost=False)
                if ydrop:
                    C.log("[movies] cache: year policy dropped %d (before %s): %s"
                          % (len(ydrop), _min_year, ", ".join(ydrop[:5])
                             + ("..." if len(ydrop) > 5 else "")))
            C.log("[movies] cache fresh (%d movie(s) from %s)"
                  % (len(keep), cached.get("generated_at", "?")))
            return keep
    movies = discover_movies()
    if movies:
        save_cache(movies, root)
    return movies


def next_batch(movies, n=3, cooldown_hours=20.0):
    """Rotating window over the ranking, WITH a per-movie cooldown.

    Cursor file data/movie_cursor.json survives runs so successive runs
    cover the WHOLE chart. Cooldown bookkeeping lives in data/movie_runs.json
    (record_movie_run is called by bot.py after each successful render): a
    movie just edited is skipped until the cooldown expires, and same-movie
    title variants cannot dodge it (_same_movie collapse inside the window).
    When every candidate is cooling down, availability wins: the batch is
    padded with the LEAST recently run movies (never the same film twice).
    """
    root = Path(__file__).parent
    cur_path = _cursor_path(root)
    try:
        cur = int(json.loads(cur_path.read_text(encoding="utf-8")).get("cursor", 0))
    except (OSError, ValueError, json.JSONDecodeError):
        cur = 0
    n = max(1, min(int(n), len(movies)))
    runs = _load_runs(root)
    fresh = [m for m in movies
             if not _cooling_down(runs.get(_norm(m.get("title") or "")),
                                  cooldown_hours)]
    batch, seen = [], []

    def _take(pool):
        for i in range(len(pool)):
            m = pool[(cur + i) % len(pool)]
            t = m.get("title") or ""
            if any(_same_movie(t, s) for s in seen):
                continue
            batch.append(m)
            seen.append(t)
            if len(batch) >= n:
                return True
        return False

    _take(fresh)
    if len(batch) < n:
        # availability beats freshness: pad with least-recently-run movies
        cooling = [m for m in movies if m not in fresh]
        cooling.sort(key=lambda m: float(
            (runs.get(_norm(m.get("title") or "")) or {}).get("ts") or 0))
        _take(cooling)
    cur_path.parent.mkdir(exist_ok=True)
    cur_path.write_text(
        json.dumps({"cursor": (cur + max(1, len(batch))) % max(1, len(movies))}),
        encoding="utf-8")
    return batch


def search_queries(movie_title):
    """YouTube source queries for one movie (clips > trailer > edit styles).

    Built from the research: viral scene sources live under 'Movieclips',
    'JoBlo Movie Clips', 'Rotten Tomatoes Coming Soon' and studio channels;
    the edit-aesthetic angle is the '[4K] {Movie} Edit' family.
    """
    t = movie_title.strip()
    return [
        "%s movie clip" % t,
        "%s movie scene" % t,
        "%s trailer 4k" % t,
        "%s edit 4k" % t,
    ]


def full_movie_queries(movie_title, year=None):
    """YouTube source queries targeting FULL movie uploads, not clips.

    The pro edit pipeline needs the actual film so montage shots are taken
    from the movie itself (a part that touched the audience across the whole
    runtime), never from a fan-made "clip/scene/edit" excerpt. The year
    (when known from discovery) pins the ACTUAL film: 'Movie 2025 full
    movie' stops the search drifting to remakes or same-name older films
    (the 'toujours de vieux films' complaint).
    """
    t = movie_title.strip()
    y = str(year or "").strip()
    qs = ["%s full movie english" % t,
          "%s full movie" % t,
          "%s free full movie" % t]
    if y and y.isdigit():
        qs.insert(0, "%s %s full movie" % (t, y))
        qs.append("%s %s full movie english" % (t, y))
    return qs


if __name__ == "__main__":
    print("ViralForge movies: US trending discovery")
    ms = discover_cached()
    print(json.dumps({"count": len(ms), "top3": [m["title"] for m in ms[:3]]},
                     ensure_ascii=False))
