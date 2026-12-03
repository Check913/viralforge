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
                "overview": (it.get("overview") or "")[:300],
                "popularity": float(it.get("popularity") or 0.0),
                "ranks": [],
            })["ranks"].append((kind, rank, weight))
        time.sleep(0.4)
    C.log("[movies] TMDB: %d unique title(s)" % len(out))
    return out


# ------------------------------------------------------------------ merge --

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
    ranked = []
    for e in table.values():
        if not e.get("title") or not e["sources"]:
            continue
        e["score"] = round(e["score"], 1)
        ranked.append(e)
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
    """Fresh-enough cached ranking, else discover and persist."""
    if not force:
        cached = load_cache(root)
        if cached:
            C.log("[movies] cache fresh (%d movie(s) from %s)"
                  % (len(cached["movies"]), cached.get("generated_at", "?")))
            return cached["movies"]
    movies = discover_movies()
    if movies:
        save_cache(movies, root)
    return movies


def next_batch(movies, n=3):
    """Rotating window over the ranking: run 1 -> #1-3, run 2 -> #4-6, ...

    A cursor file (data/movie_cursor.json) survives runs, so successive runs
    cover the WHOLE trend chart instead of hammering only #1 (and the scene
    anti-reuse memory lets the same movie return with a NEW striking part).
    """
    root = Path(__file__).parent
    cur_path = root / "data" / "movie_cursor.json"
    try:
        cur = int(json.loads(cur_path.read_text(encoding="utf-8")).get("cursor", 0))
    except (OSError, ValueError, json.JSONDecodeError):
        cur = 0
    n = max(1, min(int(n), len(movies)))
    batch = [movies[(cur + i) % len(movies)] for i in range(n)]
    cur_path.parent.mkdir(exist_ok=True)
    cur_path.write_text(json.dumps({"cursor": (cur + n) % max(1, len(movies))}),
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


def full_movie_queries(movie_title):
    """YouTube source queries targeting FULL movie uploads, not clips.

    The pro edit pipeline needs the actual film so montage shots are taken
    from the movie itself (a part that touched the audience across the whole
    runtime), never from a fan-made "clip/scene/edit" excerpt.
    """
    t = movie_title.strip()
    return [
        "%s full movie english" % t,
        "%s full movie" % t,
        "%s free full movie" % t,
    ]


if __name__ == "__main__":
    print("ViralForge movies: US trending discovery")
    ms = discover_cached()
    print(json.dumps({"count": len(ms), "top3": [m["title"] for m in ms[:3]]},
                     ensure_ascii=False))
