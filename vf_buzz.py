# -*- coding: utf-8 -*-
"""ViralForge v6 - AUDIENCE BUZZ & CONTROVERSY engine (US-first).

Objectif (directive utilisateur) : savoir quel film les Americains commentent
et se DISPUTENT MAINTENANT, puis savoir OU dans le film se trouve le moment
dont tout le monde parle (la scene polemique / culte), pour construire le
Short sur CE moment et pas sur un pic sonore quelconque.

Deux contrats :

1. `from_reddit()` alimente la DECOUVERTE (vf_movies.discover_movies) avec un
   balayage unique des fils US qui comptent (r/movies, r/boxoffice,
   r/MovieDetails, r/TrueFilm, r/moviescirclejerk). Aucune requete par film :
   5 requetes suffisent pour classer 25 candidats -> cout constant.

2. `movie_deep_buzz(title)` est appele UNIQUEMENT pour le film retenu :
   il ramene les discussions du film + leurs commentaires, en extrait les
   repliques citees ("..."), et calcule un indice de polemique. Ces repliques
   sont ensuite ancrees dans le transcript du film par
   `phrase_anchors()` -> timestamps exacts de la scene dont on parle
   (consomme par vf_scenes.score_windows, parametre `phrases`).

Echelle de fournisseurs (le premier qui repond gagne, tout est fail-open) :
  1. Reddit API officielle OAuth (REDDIT_CLIENT_ID/REDDIT_CLIENT_SECRET) :
     fonctionne depuis les IP datacenter / CI. Chemin recommande.
  2. PullPush (api.pullpush.io) : archive Reddit keyless, accessible depuis
     les IP datacenter (verifie 2026-12-09 : HTTP 200).
  3. Reddit public .json : ne fonctionne QUE depuis une IP residentielle
     (verifie 2026-12-09 : 403 depuis ce reseau) -> dernier recours.
  4. Commentaires YouTube du trailer (yt-dlp, keyless) : substitut d'opinion
     quand Reddit est totalement injoignable.

Aucun secret n'est logue. Chaque echec est journalise puis ignore : un signal
manquant ne doit jamais arreter une production.
"""
import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import vf_common as C

UA = "ViralForge/6.0 (+movie trend research; contact: channel owner)"
CACHE_TTL_H = 6.0
_HTTP_TIMEOUT = 25

# Fils US qui portent le debat public sur les films. Le poids reflete la
# qualite du signal : r/movies = masse, r/boxoffice = chaleur commerciale,
# r/MovieDetails = scenes precises, r/TrueFilm = analyse, circlejerk =
# polemique pure (utile pour detecter ce qui fait scandale, jamais pour
# choisir un film : poids faible).
SUBS = (
    ("movies", 3.0),
    ("boxoffice", 2.2),
    ("MovieDetails", 1.8),
    ("TrueFilm", 1.2),
    ("moviescirclejerk", 0.8),
)

# Lexique de POLEMIQUE (anglais US). Chaque famille pese differemment :
# un "backlash" pese plus qu'un "unpopular opinion".
_CONTROVERSY = (
    (3.0, ("backlash", "outrage", "boycott", "banned", "censored",
           "walked out", "walkout", "refund")),
    (2.0, ("controversial", "controversy", "divided", "split the audience",
           "worst", "ruined", "disaster", "hate", "furious", "offended")),
    (1.2, ("overrated", "underrated", "unpopular opinion", "plot hole",
           "deleted scene", "cut scene", "alternate ending", "ending explained",
           "debate", "argue", "disagree", "flop")),
)
_NEGATIVE = ("worst", "hate", "ruined", "disaster", "boring", "flop",
             "garbage", "terrible", "awful", "refund", "walked out")

_QUOTE_RE = re.compile(r"[“\"]([^“”\"]{14,160})[”\"]")
# Mots "de dialogue" : une vraie replique en contient presque toujours un.
_COMMON = {"you", "me", "the", "a", "is", "are", "to", "i", "we", "my",
           "your", "not", "dont", "don", "cant", "can", "what", "why",
           "how", "this", "that", "it", "and", "of", "in", "on", "for",
           "with", "he", "she", "they", "was", "were", "will", "be"}

# Zones du film dont parlent les fils : c'est la carte "ou est le debat"
# (une polemique sur la FIN ne se monte pas sur l'acte 1).
_ZONES = (
    ("ending", ("ending", "final scene", "last scene", "final shot",
                "third act", "climax", "finale", "end of the movie",
                "how it ends", "conclusion")),
    ("opening", ("opening scene", "first scene", "intro", "cold open",
                 "opening credits", "first five minutes")),
    ("credits", ("post credit", "post-credits", "after credits",
                 "mid credits", "mid-credits", "stinger")),
    ("middle", ("midpoint", "second act", "halfway", "the scene where",
                "that scene", "this scene")),
)
_SAYS_RE = re.compile(
    r"\b(?:when|where)\s+(?:he|she|they|[A-Z][a-z]+)\s+"
    r"(?:says?|said|yells?|shouts?|delivers?)\s*,?\s*[\"“]?([^.!?\n\"”]{14,140})",
    re.I)

# Mots vides : une replique n'est jamais batie QUE la-dessus.
_STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "is", "are",
         "was", "were", "it", "that", "this", "you", "i", "me", "my", "your",
         "he", "she", "they", "we", "for", "with", "at", "as", "be", "but"}


# ------------------------------------------------------------------ utils --

def _norm(text):
    """Cle comparable : minuscules, alphanumerique + espaces."""
    t = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())
    return re.sub(r"\s+", " ", t).strip()


def _words(text):
    return [w for w in _norm(text).split() if w]


def _http(url, headers=None, data=None, timeout=_HTTP_TIMEOUT):
    req = urllib.request.Request(url, data=data,
                                 headers=headers or {"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _json(url, headers=None, data=None, timeout=_HTTP_TIMEOUT):
    return json.loads(_http(url, headers=headers, data=data, timeout=timeout))


# --------------------------------------------------------------- providers --

def _creds():
    """(client_id, client_secret) depuis l'env ou reddit_creds.txt.

    Format fichier : deux lignes (id puis secret) ou 'id=...\\nsecret=...'.
    """
    cid = (os.environ.get("REDDIT_CLIENT_ID") or "").strip()
    sec = (os.environ.get("REDDIT_CLIENT_SECRET") or "").strip()
    if cid and sec:
        return cid, sec
    for cand in (Path(__file__).resolve().parent / "reddit_creds.txt",
                 Path("C:/temp/viralforge/reddit_creds.txt"),
                 Path.home() / ".viralforge" / "reddit_creds.txt"):
        try:
            lines = [l.strip() for l in cand.read_text(encoding="utf-8",
                                                       errors="replace").splitlines()]
        except OSError:
            continue
        vals = {}
        plain = []
        for line in lines:
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip().lower()] = v.strip().strip('"').strip("'")
            else:
                plain.append(line.strip().strip('"').strip("'"))
        cid = vals.get("client_id") or vals.get("id") or (plain[0] if plain else "")
        sec = vals.get("client_secret") or vals.get("secret") or \
            (plain[1] if len(plain) > 1 else "")
        if cid and sec:
            return cid, sec
    return "", ""


_TOKEN = {"value": "", "ts": 0.0}


def _oauth_token():
    """Token client_credentials (mis en cache ~50 min). '' si indisponible."""
    cid, sec = _creds()
    if not cid or not sec:
        return ""
    if _TOKEN["value"] and time.time() - _TOKEN["ts"] < 3000:
        return _TOKEN["value"]
    import base64
    auth = base64.b64encode(("%s:%s" % (cid, sec)).encode()).decode()
    body = urllib.parse.urlencode({"grant_type": "client_credentials"}).encode()
    try:
        data = _json("https://www.reddit.com/api/v1/access_token",
                     headers={"User-Agent": UA, "Authorization": "Basic " + auth,
                              "Content-Type": "application/x-www-form-urlencoded"},
                     data=body)
    except Exception as exc:  # noqa: BLE001
        C.log("[buzz] reddit oauth KO: %s" % str(exc)[:120])
        return ""
    tok = (data.get("access_token") or "").strip()
    if tok:
        _TOKEN.update(value=tok, ts=time.time())
        C.log("[buzz] reddit oauth OK (scope client_credentials)")
    return tok


def _reddit_oauth(sub, limit=100, t="week"):
    tok = _oauth_token()
    if not tok:
        return None
    url = ("https://oauth.reddit.com/r/%s/top?t=%s&limit=%d&raw_json=1"
           % (urllib.parse.quote(sub), t, min(limit, 100)))
    data = _json(url, headers={"User-Agent": UA, "Authorization": "Bearer " + tok})
    return _children(data)


def _reddit_public(sub, limit=100, t="week"):
    url = ("https://www.reddit.com/r/%s/top.json?t=%s&limit=%d&raw_json=1"
           % (urllib.parse.quote(sub), t, min(limit, 100)))
    data = _json(url, headers={"User-Agent": UA, "Accept": "application/json"})
    return _children(data)


def _children(data):
    out = []
    for ch in (data or {}).get("data", {}).get("children", []) or []:
        d = ch.get("data") or {}
        if d.get("title"):
            out.append(d)
    return out


def _pullpush(q=None, sub=None, size=100, days=45, kind="submission",
              link_id=None):
    """PullPush (archive Reddit keyless) : fenetre `since` en epoch.

    Mesures du 2026-12-09 : `after=8d` renvoie HTTP 400, `since=<epoch>`
    fonctionne. L'archive s'arretait alors vers 2026-10-13 (~8 semaines de
    retard) : ce fournisseur sert donc aux REPLIQUES et au contexte
    historique, pas a la fraicheur (OAuth / commentaires YouTube pour ca).
    """
    params = {"size": min(size, 100), "sort": "desc", "sort_type": "score",
              "since": int(time.time() - max(1, int(days)) * 86400)}
    if q:
        params["q"] = q
    if sub:
        params["subreddit"] = sub
    if link_id:
        params["link_id"] = link_id          # t3_<id> : commentaires DU fil
    url = "https://api.pullpush.io/reddit/search/%s/?%s" % (
        kind, urllib.parse.urlencode(params))
    data = _json(url, timeout=40)
    return data.get("data") or []


def _sub_top(sub, limit=100, t="week"):
    """Ladder OAuth -> PullPush -> public .json. [] si tout echoue."""
    try:
        got = _reddit_oauth(sub, limit=limit, t=t)
        if got:
            return got, "reddit_oauth"
    except Exception as exc:  # noqa: BLE001
        C.log("[buzz] oauth r/%s KO: %s" % (sub, str(exc)[:100]))
    try:
        got = _pullpush(sub=sub, size=limit, days=8)
        if got:
            newest = max(float(g.get("created_utc") or 0) for g in got)
            age_d = (time.time() - newest) / 86400.0 if newest else 0.0
            if age_d > 10.0:
                C.log("[buzz] r/%s: pullpush archive is %.0f day(s) old"
                      % (sub, age_d))
            return got, "pullpush"
    except Exception as exc:  # noqa: BLE001
        C.log("[buzz] pullpush r/%s KO: %s" % (sub, str(exc)[:100]))
    try:
        got = _reddit_public(sub, limit=limit, t=t)
        if got:
            return got, "reddit_public"
    except Exception as exc:  # noqa: BLE001
        C.log("[buzz] reddit public r/%s KO: %s" % (sub, str(exc)[:100]))
    return [], "none"


# ---------------------------------------------------------------- discovery --

def from_reddit(limit_per_sub=100, days=8):
    """Un balayage -> liste de fils US, best-first (alimente la decouverte).

    Retour : [{"sub", "title", "score", "comments", "permalink", "text",
    "created"}]. Aucune requete par film : cout constant (~5 requetes).
    """
    out, seen = [], set()
    for sub, weight in SUBS:
        posts, src = _sub_top(sub, limit=limit_per_sub)
        if posts:
            C.log("[buzz] r/%s: %d post(s) via %s" % (sub, len(posts), src))
        for p in posts:
            key = str(p.get("id") or p.get("name") or p.get("title"))
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "sub": p.get("subreddit") or sub,
                "title": html.unescape(str(p.get("title") or "")),
                "score": int(float(p.get("score") or 0)),
                "comments": int(float(p.get("num_comments") or 0)),
                "permalink": p.get("permalink") or "",
                "text": html.unescape(str(p.get("selftext") or ""))[:2000],
                "created": float(p.get("created_utc") or 0),
                "weight": float(weight),
            })
        time.sleep(0.6)                      # pacing entre fils
    out.sort(key=lambda p: -(p["score"] + 0.5 * p["comments"]))
    C.log("[buzz] reddit sweep: %d unique thread(s)" % len(out))
    return out


def controversy_score(texts):
    """Indice de polemique 0..1 sur un ensemble de textes (pondere)."""
    joined = " ".join(t or "" for t in texts).lower()
    if not joined.strip():
        return 0.0
    hits = 0.0
    for weight, terms in _CONTROVERSY:
        for term in terms:
            n = joined.count(term)
            if n:
                hits += weight * min(3, n)
    # normalisation : 12 points = polemique maximale

    return round(min(1.0, hits / 12.0), 3)


def moment_hints(texts):
    """Poids par ZONE du film d'apres ce dont parlent les fils (0..1).

    Un fil "the ending of X is a mess" pese sur `ending` : la scene a monter
    est dans le dernier acte, pas au milieu. Retour : {"ending": 0.6, ...}
    normalise sur le max, {} si aucun indice.
    """
    joined = " ".join(t or "" for t in texts).lower()
    raw = {}
    for zone, terms in _ZONES:
        n = sum(joined.count(t) for t in terms)
        if n:
            raw[zone] = float(n)
    if not raw:
        return {}
    top = max(raw.values())
    return {k: round(v / top, 3) for k, v in raw.items()}


def _thread_matches(title, movie_norm):
    """Le fil parle-t-il du film ? (nom complet present, pas un mot isole)."""
    if not movie_norm:
        return False
    t = _norm(title)
    return movie_norm in t or all(w in t for w in movie_norm.split()[:3])


def _buzz_for_movie(movie, threads):
    """Agrege les fils qui mentionnent UN film (appele par la decouverte)."""
    norm = _norm(movie)
    if not norm:
        return None
    mine = [p for p in threads if _thread_matches(p["title"], norm)]
    if not mine:
        return None
    up = sum(p["score"] * p["weight"] for p in mine)
    com = sum(p["comments"] * p["weight"] for p in mine)
    contra = controversy_score([p["title"] + " " + p["text"] for p in mine])
    # echelle log : 1 fil a 500 upvotes ne doit pas ecraser 6 fils a 300.
    buzz = min(100.0, 18.0 * (len(mine) ** 0.5) + 6.0 * (up ** 0.5) / 3.0
               + 4.0 * (com ** 0.5) / 3.0 + 22.0 * contra)
    return {"mentions": len(mine), "upvotes": round(up, 1),
            "comments": int(com), "controversy": contra,
            "buzz": round(buzz, 1),
            "threads": [p["title"][:140] for p in mine[:5]]}


# ------------------------------------------------------- deep buzz (1 film) --

def _looks_like_dialogue(q, w):
    """Vraie replique vs bruit (liste de noms, URL, titre de video).

    Mesure terrain : les commentaires YouTube citaient surtout des noms de
    casting en majuscules ("JOSEPH ADAM SCHLATTER") et des "who's here
    after...". Une replique de film contient un mot de dialogue courant.
    """
    low = q.lower()
    if "http" in low or q.count("#") > 0:
        return False
    # bruit de commentaire social, jamais du dialogue de film
    if any(b in low for b in ("trailer", "who s here", "who's here",
                              "full movie", "subscribe", "like and",
                              "first comment")):
        return False
    if not (4 <= len(w) <= 18):
        return False
    # liste de noms : tous les mots commencent par une majuscule
    if all(t[:1].isupper() for t in q.split() if t[:1].isalpha()):
        return False
    return bool(set(w) & _COMMON)


def _quotes_from(texts):
    """Repliques citees dans des commentaires (dedup, ordre d'apparition)."""
    out, seen = [], set()
    for t in texts:
        t = html.unescape(t or "")
        for rx in (_QUOTE_RE, _SAYS_RE):
            for m in rx.finditer(t):
                q = m.group(1).strip(" .,;:-—\"“”")
                w = _words(q)
                if not _looks_like_dialogue(q, w):
                    continue
                key = " ".join(w)
                if key in seen:
                    continue
                seen.add(key)
                out.append(q.strip())
    return out[:24]


def _comments_for(permalink, limit=80):
    """Commentaires d'un fil (OAuth -> PullPush -> public). [] si echec."""
    if not permalink:
        return []
    pid = (permalink.rstrip("/").split("/")[-1] or "").strip()
    tok = _oauth_token()
    if tok and pid:
        try:
            url = ("https://oauth.reddit.com/comments/%s?limit=%d&depth=2"
                   "&sort=top&raw_json=1" % (pid, min(limit, 100)))
            data = _json(url, headers={"User-Agent": UA,
                                       "Authorization": "Bearer " + tok})
            return _comments_out(data)
        except Exception as exc:  # noqa: BLE001
            C.log("[buzz] oauth comments KO: %s" % str(exc)[:100])
    # PullPush commentaires : teste le 2026-12-09, `link_id=t3_<id>` repond
    # 200 mais avec un index VIDE sur les fils recents (archive partielle) ->
    # branche retiree : elle ne pouvait produire que du bruit ou rien.
    if pid:
        try:
            url = ("https://www.reddit.com/comments/%s.json?limit=%d&depth=2"
                   "&sort=top&raw_json=1" % (pid, min(limit, 100)))
            data = _json(url, headers={"User-Agent": UA,
                                       "Accept": "application/json"})
            return _comments_out(data)
        except Exception as exc:  # noqa: BLE001
            C.log("[buzz] public comments KO: %s" % str(exc)[:100])
    return []


def _comments_out(data):
    """Extrait les corps de commentaires d'une reponse [listing, listing]."""
    out = []
    try:
        listing = data[1] if isinstance(data, list) and len(data) > 1 else data
        stack = list((listing or {}).get("data", {}).get("children", []) or [])
        while stack:
            d = (stack.pop(0) or {}).get("data") or {}
            body = d.get("body")
            if body and body not in ("[deleted]", "[removed]"):
                out.append(str(body))
            rep = d.get("replies")
            if isinstance(rep, dict):
                stack += rep.get("data", {}).get("children", []) or []
    except (AttributeError, TypeError, IndexError):
        return out
    return out


def youtube_comments_buzz(movie_title, max_comments=120):
    """Substitut keyless : commentaires du trailer officiel (yt-dlp).

    Utilise seulement si Reddit n'a rien donne. Best-effort total : toute
    erreur (yt-dlp absent, bot-check) rend {'comments': []}.
    """
    q = "ytsearch1:%s official trailer" % (movie_title or "").strip()
    try:
        import yt_dlp
        opts = {"quiet": True, "no_warnings": True, "skip_download": True,
                "getcomments": True, "socket_timeout": 25,
                "extractor_args": {"youtube": {"max_comments": [
                    str(max_comments), "all", "10"]}}}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(q, download=False) or {}
        entries = info.get("entries") or [info]
        e = entries[0] or {}
        rows = [str(c.get("text") or "") for c in (e.get("comments") or [])
                if c.get("text")]
        C.log("[buzz] youtube comments: %d for %r" % (len(rows),
                                                      (movie_title or "")[:40]))
        return {"comments": rows, "title": e.get("title") or "",
                "views": int(e.get("view_count") or 0)}
    except Exception as exc:  # noqa: BLE001
        C.log("[buzz] youtube comments KO (%s): %s"
              % ((movie_title or "")[:30], str(exc)[:100]))
        return {"comments": [], "title": "", "views": 0}


def movie_deep_buzz(title, year=None, cfg=None, root=None):
    """Buzz + polemique + repliques pour UN film (le film retenu).

    Cache disque (data/buzz_cache.json, CACHE_TTL_H) : la CI est facturee au
    temps, un meme film ne doit pas re-interroger Reddit a chaque run.
    """
    root = Path(root) if root else Path(__file__).parent
    key = _norm("%s %s" % (title or "", year or ""))
    cache = _load_cache(root)
    hit = cache.get(key)
    if hit and time.time() - float(hit.get("ts") or 0) < CACHE_TTL_H * 3600:
        C.log("[buzz] cache hit for %r" % (title or ""))
        return hit["data"]
    phrases = " ".join([w for w in _words(title) if w not in _STOP]
                       or _words(title)[:2])
    threads, corpus, src = [], [], "none"
    norm = _norm(title)
    # PullPush est LENT et imprécis sur les titres courts (mesure : 'Dune'
    # seul = timeout > 45 s, résultats génériques). On ne l'interroge que
    # sur un nom suffisamment discriminant, et on filtre la pertinence
    # APRÈS coup : un fil qui ne nomme pas le film n'apporte pas de réplique.
    if phrases and len(_words(phrases)) >= 2:
        try:
            rows = _pullpush(q=phrases, size=40, days=400)
            if rows:
                cand = [{"title": html.unescape(str(r.get("title") or "")),
                         "score": int(float(r.get("score") or 0)),
                         "comments": int(float(r.get("num_comments") or 0)),
                         "permalink": r.get("permalink") or "",
                         "text": html.unescape(str(r.get("selftext") or ""))[:1500]}
                        for r in rows]
                threads = [t for t in cand if _thread_matches(t["title"], norm)]
                C.log("[buzz] pullpush: %d row(s) -> %d relevant"
                      % (len(cand), len(threads)))
                if threads:
                    src = "pullpush"
        except Exception as exc:  # noqa: BLE001
            C.log("[buzz] deep pullpush KO: %s" % str(exc)[:100])
    if not threads:
        tok = _oauth_token()
        if tok and phrases:
            try:
                url = ("https://oauth.reddit.com/search?q=%s&sort=top&t=month"
                       "&limit=40&raw_json=1" % urllib.parse.quote(phrases))
                data = _json(url, headers={"User-Agent": UA,
                                           "Authorization": "Bearer " + tok})
                threads = [{"title": html.unescape(str(d.get("title") or "")),
                            "score": int(float(d.get("score") or 0)),
                            "comments": int(float(d.get("num_comments") or 0)),
                            "permalink": d.get("permalink") or "",
                            "text": html.unescape(str(d.get("selftext") or ""))[:1500]}
                           for d in _children(data)]
                src = "reddit_oauth"
            except Exception as exc:  # noqa: BLE001
                C.log("[buzz] deep oauth KO: %s" % str(exc)[:100])
    corpus = [t["title"] + "\n" + t["text"] for t in threads]
    # commentaires des 3 fils les plus chauds : c'est LA que vivent les
    # repliques citees ("the scene where he says ...").
    for t in sorted(threads, key=lambda x: -(x["score"] + x["comments"]))[:3]:
        corpus += _comments_for(t.get("permalink"))
        time.sleep(0.4)
    if not corpus:
        yt = youtube_comments_buzz(title)
        corpus = yt.get("comments") or []
        if corpus:
            src = (src + "+youtube_comments").lstrip("+")
    data = {"matches": len(threads),
            "upvotes": sum(t["score"] for t in threads),
            "controversy": controversy_score(corpus),
            "moments": moment_hints([t["title"] for t in threads] + corpus),
            "quotes": _quotes_from(corpus),
            "source": src}
    cache[key] = {"ts": time.time(), "data": data}
    _save_cache(cache, root)
    C.log("[buzz] deep %r: %d thread(s) src=%s controversy=%.2f quotes=%d"
          % ((title or "")[:40], len(threads), src, data["controversy"],
             len(data["quotes"])))
    return data


# ------------------------------------------------------------------- cache --

def _cache_path(root):
    return Path(root) / "data" / "buzz_cache.json"


def _load_cache(root=None):
    try:
        return json.loads(_cache_path(root or Path(__file__).parent)
                          .read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}


def _save_cache(cache, root=None):
    p = _cache_path(root or Path(__file__).parent)
    try:
        p.parent.mkdir(exist_ok=True)
        p.write_text(json.dumps(cache, ensure_ascii=False, indent=1),
                     encoding="utf-8")
    except OSError as exc:
        C.log("[buzz] cache write KO: %s" % str(exc)[:80])


# --------------------------------------------------------- quote anchoring --

def phrase_anchors(transcript, phrases, min_ratio=0.75, max_span=10.0):
    """Ancre des repliques dans le film -> [(start, end, phrase, ratio)].

    Le transcript vient de Whisper sur le FILM ENTIER : chaque mot porte son
    timestamp. Une replique citee sur Reddit ("I am your father") est donc
    localisable a la seconde, meme si la citation est approximative : on
    tolere 25 % de mots differents (min_ratio) et on garde la meilleure
    fenetre. C'est ce qui transforme "le film fait polemique" en "la scene
    est a 01:23:40".
    """
    words = []
    for w in (transcript or {}).get("words", []):
        try:
            ws, we = float(w["start"]), float(w["end"])
        except (KeyError, TypeError, ValueError):
            continue
        tok = _norm(str(w.get("word") or w.get("w") or ""))
        if tok:
            words.append((tok, ws, we))
    if not words:
        C.log("[buzz] ancrage: AUCUN mot ASR - 0/%d replique(s)"
              % len(phrases or []))
        return []
    anchors = []
    top = (0.0, "")
    for ph in phrases or []:
        pw = _words(ph)
        if len(pw) < 3:
            continue
        best = (0.0, None)
        n = len(pw)
        for i in range(0, len(words) - n + 1):
            seg = [w[0] for w in words[i:i + n]]
            hit = sum(1 for a, b in zip(pw, seg) if a == b)
            ratio = hit / n
            if ratio > best[0] + 1e-9:
                best = (ratio, i)
        ratio, idx = best
        if ratio > top[0]:
            top = (ratio, ph[:70])
        if idx is None or ratio < min_ratio:
            continue
        a = words[idx][1]
        b = min(a + max_span, words[idx + n - 1][2] + 1.0)
        anchors.append({"start": round(a, 2), "end": round(b, 2),
                        "phrase": ph[:120], "ratio": round(ratio, 3)})
    anchors.sort(key=lambda x: x["start"])
    # DIAGNOSTIC (run 48444211568 : "0 ancre" sans explication). Le meilleur
    # ratio obtenu dit si l'echec vient du SEUIL (ratio 0.6-0.74 : baisser ou
    # shingler) ou du SIGNAL (ratio ~0 : la source ne parle pas -> dialogue
    # gate dans bot.py).
    C.log("[buzz] ancrage: %d/%d replique(s), meilleur ratio=%.2f %r"
          % (len(anchors), len(phrases or []), top[0], top[1]))
    return anchors


def anchor_windows(anchors, window_len=45.0, dur=None, lead=0.38):
    """Fenetres dont le HEAD est place AVANT l'ancre (arc hook->scene).

    Une scene polemique doit etre AMENEE : 38 % de la fenetre avant la
    replique, le reste apres. C'est la meme logique que les pics de replay.
    """
    out = []
    for a in anchors or []:
        s = max(0.0, a["start"] - window_len * lead)
        if dur:
            s = min(s, max(0.0, dur - window_len))
        out.append({"start": round(s, 2), "end": round(s + window_len, 2),
                    "phrase": a.get("phrase") or "",
                    "ratio": a.get("ratio") or 0.0})
    return out


if __name__ == "__main__":
    import sys
    title = sys.argv[1] if len(sys.argv) > 1 else "Dune"
    year = sys.argv[2] if len(sys.argv) > 2 else None
    print("buzz sweep:", len(from_reddit()))
    print(json.dumps(movie_deep_buzz(title, year), ensure_ascii=False, indent=2))
