# -*- coding: utf-8 -*-
"""ViralForge v7 - OMNI acquisition layer: "obtain everything available".

Objectif (directive utilisateur) : que le bot dispose de TOUT ce qui est
publiquement accessible sur un film, pas seulement d'un pic sonore.

Ce module est un AGRÉGATEUR : chaque fournisseur est isolé, mis en cache,
limité en débit et fail-open. Un fournisseur mort ne coûte qu'un log ; le
dossier reste utilisable avec ce qui a répondu.

Fournisseurs VÉRIFIÉS le 2026-12-09 depuis cet hôte
(HTTP + contenu réellement parsés) :
  - wikidata        ids structurés (IMDb, RT, budget, box-office, durée...)
  - wikipedia       article : sections Plot / Reception / Controversy / Box office
  - wikiquote       RÉPLIQUES CULTES canoniques -> ancrage de scène précis
  - rottentomatoes  scores presse + audience
  - metacritic      metascore + note utilisateurs
  - justwatch       popularité US + où le film est légalement disponible
  - internetarchive métrages du domaine public (footage réel, 4K parfois)
  - googletrends / googlenews / boxofficemojo (via vf_movies)
  - reddit (PullPush/OAuth) + commentaires YouTube (via vf_buzz)

Fournisseurs TESTÉS ET BLOQUÉS depuis une IP datacenter (documentés, pas
câblés pour ne pas mentir sur les capacités) : IMDb quotes (202 vide),
Letterboxd (403), Fandom (403), TV Tropes (403), Subslikescript (challenge),
IMSDb (catalogue partiel).

Portée : uniquement des surfaces PUBLIQUES et des sources LÉGALES. Aucun site
de piratage, aucun contournement de DRM : "tout" signifie toutes les données
publiques + les catalogues légaux, pas le contenu sous licence.
"""
import gzip
import hashlib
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

ROOT = Path(__file__).resolve().parent
UA = "ViralForge/7.0 (movie research bot; contact: channel-owner)"

_CACHE_DIR = ROOT / "data" / "omni_cache"
_CACHE_V = "v7.4"      # bump = invalide les caches d'un parseur corrige
_TTL = {"wikidata": 168.0, "wikipedia": 72.0, "wikiquote": 168.0,
        "rt": 24.0, "mc": 24.0, "jw": 12.0, "ia": 168.0}
# Politesse par hôte (secondes entre deux requêtes). Wikimedia est strict :
# dépasser son budget = blocage immédiat de l'IP.
_PACE = {"en.wikipedia.org": 1.0, "en.wikiquote.org": 1.0,
         "www.wikidata.org": 1.0, "query.wikidata.org": 1.0,
         "www.rottentomatoes.com": 1.0, "www.metacritic.com": 1.0,
         "www.justwatch.com": 1.0, "archive.org": 0.6}
_LAST = {}
_COOLDOWN = {}   # host -> timestamp avant lequel on ne rejoue pas (429)

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_WIKI_LINK = re.compile(r"\[\[(?:[^|\]]*\|)?([^\]]+)\]\]")
_WIKI_TPL = re.compile(r"\{\{[^{}]*\}\}")


# ------------------------------------------------------------------ engine --

def _pace(host):
    now = time.time()
    wait = _PACE.get(host, 0.4) - (now - _LAST.get(host, 0.0))
    wait = max(wait, _COOLDOWN.get(host, 0.0) - now)
    if wait > 0:
        time.sleep(min(wait, 25.0))
    _LAST[host] = time.time()


def _cache_file(key):
    raw = "%s|%s" % (_CACHE_V, key)
    return _CACHE_DIR / ("%s.json" % hashlib.sha1(raw.encode()).hexdigest()[:20])


def _cached(key, ttl, producer, guard=None):
    """Cache disque TTL. `producer()` n'est appelé qu'en cas de miss.

    `guard(data)` False = résultat partiel (fournisseur coupé en route) :
    on le rend à l'appelant mais on ne l'écrit PAS, sinon un unique 429
    condamnerait le film pour toute la durée du TTL.
    """
    path = _cache_file(key)
    try:
        blob = json.loads(path.read_text(encoding="utf-8"))
        if time.time() - float(blob.get("ts") or 0) < ttl * 3600:
            return blob.get("data")
    except (OSError, ValueError, json.JSONDecodeError):
        pass
    data = producer()
    if data and (guard is None or guard(data)):
        try:
            _CACHE_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"ts": time.time(), "data": data},
                                       ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
    return data


def _http(url, data=None, timeout=30, retries=2, accept=None, meta=None):
    """GET/POST robuste : gzip, pacing, backoff, respect du 429. '' si KO.

    `meta` (dict optionnel) reçoit l'URL finale après redirections.
    """
    host = urllib.parse.urlparse(url).netloc
    headers = {"User-Agent": UA, "Accept": accept or "*/*",
               "Accept-Language": "en-US,en;q=0.9",
               "Accept-Encoding": "gzip"}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        data = data.encode() if isinstance(data, str) else data
    last = ""
    for attempt in range(retries + 1):
        _pace(host)
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                if meta is not None:
                    meta["url"] = resp.geturl()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return raw.decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            last = "HTTP %s" % exc.code
            if exc.code == 429:
                # Wikimedia/RT renvoient un 429 court : on attend AVANT de
                # rejouer, sinon le blocage s'aggrave (et on ne cache rien).
                try:
                    wait = float(exc.headers.get("Retry-After") or 0)
                except (TypeError, ValueError):
                    wait = 0.0
                wait = min(max(wait, 4.0 * (attempt + 1)), 25.0)
                _COOLDOWN[host] = time.time() + wait
                C.log("[omni] 429 %s -> pause %.0fs" % (host, wait))
                continue
            if exc.code in (403, 404, 410):
                break                     # inutile d'insister
            if exc.code < 500:
                break
        except Exception as exc:  # noqa: BLE001
            last = str(exc)[:120]
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    C.log("[omni] %s KO (%s)" % (url.split("?")[0][-70:], last))
    return ""


def _json(url, data=None, timeout=30, accept="application/json"):
    raw = _http(url, data=data, timeout=timeout, accept=accept)
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        C.log("[omni] JSON illisible: %s" % url.split("?")[0][-60:])
        return {}


_STYLE_RE = re.compile(r"<(style|script)\b.*?</\1>", re.S | re.I)
_EDIT_RE = re.compile(r"\[\s*edit[^\]]*\]", re.I)
_NOTE_RE = re.compile(r"\[\s*(?:\d{1,3}|[a-z])\s*\]")
_CITEERR_RE = re.compile(r"Cite error:.*?(?=\.\s|$)", re.S)


def _text(fragment):
    """HTML -> texte propre (CSS, [edit], notes de bas de page retires)."""
    t = _STYLE_RE.sub(" ", fragment or "")
    t = _TAG_RE.sub(" ", t)
    t = html.unescape(t)
    t = _EDIT_RE.sub(" ", t)
    t = _NOTE_RE.sub(" ", t)
    t = _CITEERR_RE.sub(" ", t)
    t = t.replace("\u200b", " ").replace("\xa0", " ")
    # les balises retirees laissent un espace avant la ponctuation
    # ("worm</p>." -> "worm .") : on le recolle.
    t = re.sub(r"\s+([.,;:!?])", r"\1", t)
    return _WS_RE.sub(" ", t).strip()


def _words(s):
    return re.findall(r"[a-z0-9']+", (s or "").lower())


# ------------------------------------------------------------ titre propre --
# Les uploads "Full Movie" polluent le titre :
#   "Falcon Rising (2014) Michael Jai White, Neal McDonough | Full Movie"
# Envoyé tel quel, ce titre fait répondre 404 à TOUS les fournisseurs
# (observé run 48439909946 : wikipedia/RT/justwatch/archive = 0 résultat,
#  dossier phrases=0 contra=0.00). On isole donc le vrai titre + l'année
# AVANT toute requête ; sans ça la couche de recherche entière est morte.

_TITLE_NOISE = re.compile(
    r"\b(full\s*(movie|film)|complete\s*(movie|film)|full[\s-]*length|"
    r"official\s*(video|trailer|movie)|full\s*hd|4k|2160p|1080p|720p|"
    r"eng(lish)?\s*sub(titles)?|free\s*movie|movie\s*in\s*english)\b",
    re.I)
_YEAR_PAREN = re.compile(r"\(\s*((?:19|20)\d{2})\s*\)")
_YEAR_LOOSE = re.compile(r"(?:^|\s)((?:19|20)\d{2})(?=\s+\S)")


def split_movie_title(raw, year=None):
    """Sépare un titre d'upload brut en (titre du film, année).

    >>> split_movie_title("Falcon Rising (2014) Michael Jai White, "
    ...                   "Neal McDonough | Full Movie")
    ('Falcon Rising', 2014)
    >>> split_movie_title("Dune: Part Two | Official Trailer", 2024)
    ('Dune: Part Two', 2024)
    >>> split_movie_title("Blade Runner 2049")
    ('Blade Runner 2049', None)
    """
    if not isinstance(raw, str):
        return ("", year)
    s = html.unescape(raw).strip().strip('"\'')
    # 1) couper les ajouts de l'uploadeur après un pipe
    s = re.split(r"\s*[|]\s*", s)[0].strip()
    # 2) année entre parenthèses = non ambiguë ("Titre (2014) Acteurs")
    found = None
    head = None
    m = _YEAR_PAREN.search(s)
    if m:
        found, head = int(m.group(1)), s[:m.start()]
    else:
        # 3) année nue seulement si du texte la suit (acteurs/qualité),
        #    pour ne pas casser "Blade Runner 2049" ni "1917".
        m = _YEAR_LOOSE.search(s)
        if m:
            found, head = int(m.group(1)), s[:m.start()]
    body = head if head is not None else s
    # 4) retirer un suffixe fait uniquement de bruit ("- Full Movie")
    parts = re.split(r"\s+[-–—]\s+", body)
    while len(parts) > 1 and _TITLE_NOISE.search(parts[-1]):
        rest = _TITLE_NOISE.sub("", parts[-1]).strip(" -–—,.")
        if len(rest) > 12:
            break
        parts.pop()
    body = " - ".join(parts)
    # 5) bruit restant + ponctuation pendante
    body = _TITLE_NOISE.sub(" ", body)
    body = re.sub(r"[\s]*[-–—,:;]+\s*$", "", body)
    body = _WS_RE.sub(" ", body).strip()
    if year is None:
        year = found
    return (body or s.strip(), year)


# ---------------------------------------------------------------- wikidata --

_PROP = {"imdb": "P345", "rt": "P1258", "metacritic": "P1712",
         "box_office": "P2142", "budget": "P2130", "duration": "P2047",
         "released": "P577", "genre": "P136", "director": "P57",
         "cast": "P161", "country": "P495", "language": "P364",
         "title": "P1476"}


def _claim_value(claim):
    """Valeur exploitable d'une déclaration Wikidata (str/number/entity id)."""
    try:
        dv = claim["mainsnak"]["datavalue"]
    except (KeyError, TypeError):
        return None
    kind, val = dv.get("type"), dv.get("value")
    if kind == "string":
        return val
    if kind == "quantity":
        try:
            return float(val["amount"])
        except (KeyError, TypeError, ValueError):
            return None
    if kind == "time":
        return str(val.get("time") or "")[1:5]        # année
    if kind == "wikibase-entityid":
        return val.get("id")
    return None


def _entity_claims(qid, props):
    url = ("https://www.wikidata.org/w/api.php?action=wbgetentities&ids=%s"
           "&props=claims&format=json&formatversion=2" % qid)
    data = _json(url)
    ent = ((data.get("entities") or {}).get(qid) or {})
    claims = ent.get("claims") or {}
    out = {}
    for name, prop in props.items():
        vals = []
        for claim in claims.get(prop) or []:
            if claim.get("rank") == "deprecated":
                continue
            v = _claim_value(claim)
            if v not in (None, ""):
                vals.append(v)
        if vals:
            out[name] = vals[0] if name not in ("genre", "cast", "director",
                                                "country") else vals
    return out


def _labels(qids):
    """Q-ids -> libellés anglais (une seule requête)."""
    qids = [q for q in dict.fromkeys(qids) if q][:40]
    if not qids:
        return {}
    url = ("https://www.wikidata.org/w/api.php?action=wbgetentities&ids=%s"
           "&props=labels&languages=en&format=json&formatversion=2"
           % "|".join(qids))
    data = _json(url)
    out = {}
    for qid, ent in (data.get("entities") or {}).items():
        lab = ((ent.get("labels") or {}).get("en") or {}).get("value")
        if lab:
            out[qid] = lab
    return out


def wikidata_movie(title, year=None):
    """Fiche structurée du film (ids, budget, box-office, durée, casting)."""
    key = "wd|%s|%s" % (title, year)

    def build():
        q = _json("https://www.wikidata.org/w/api.php?action=wbsearchentities"
                  "&search=%s&language=en&format=json&limit=5&type=item"
                  % urllib.parse.quote(title or ""))
        best = None
        for hit in (q.get("search") or []):
            desc = ((hit.get("display") or {}).get("description") or {}).get("value", "")
            if not re.search(r"\bfilm\b", desc, re.I):
                continue
            if year and str(year) not in desc and str(year) not in json.dumps(hit):
                continue
            best = hit.get("id")
            break
        if not best:
            hits = q.get("search") or []
            best = hits[0].get("id") if hits else None
        if not best:
            return {}
        data = _entity_claims(best, _PROP)
        data["qid"] = best
        for field in ("genre", "cast", "director", "country"):
            if isinstance(data.get(field), list):
                names = _labels(data[field])
                data[field] = [names.get(q, q) for q in data[field]][:12]
        if "duration" in data:
            try:
                data["runtime_min"] = round(float(data["duration"]))
            except (TypeError, ValueError):
                pass
        return data

    return _cached(key, _TTL["wikidata"], build)


# --------------------------------------------------------------- wikipedia --

def _wiki_api(host, params):
    url = "https://%s/w/api.php?%s" % (host, urllib.parse.urlencode(params))
    return _json(url)


def _wiki_search(host, query, limit=4):
    """Titres de pages probables sur `host` (recherche plein texte)."""
    data = _wiki_api(host, {"action": "query", "list": "search",
                            "srsearch": query, "srlimit": limit,
                            "format": "json", "formatversion": 2})
    out = []
    for hit in ((data.get("query") or {}).get("search") or []):
        title = hit.get("title")
        if title and title not in out:
            out.append(title)
    return out


def _wiki_page_titles(title, host="en.wikipedia.org"):
    """Candidats de page : titre exact, '(film)', puis résultats de recherche."""
    cands = [title, "%s (film)" % title]
    cands += _wiki_search(host, "%s film" % title, 4)
    seen, out = set(), []
    for cand in cands:
        if cand and cand.lower() not in seen:
            seen.add(cand.lower())
            out.append(cand)
    return out


def _wiki_fulltext(host, page):
    """HTML complet d'un article en UNE requête + titre canonique."""
    data = _wiki_api(host, {"action": "parse", "page": page, "prop": "text",
                            "disabletoc": "1", "redirects": "1",
                            "format": "json", "formatversion": 2})
    node = data.get("parse") or {}
    raw = node.get("text")
    if isinstance(raw, dict):
        raw = raw.get("*")
    return (raw or ""), (node.get("title") or page)


_HEAD_RE = re.compile(r"<h([23])\b[^>]*\bid=\"([^\"]+)\"[^>]*>", re.I)
_WP_ROLES = (
    ("plot", ("plot", "premise", "synopsis", "story")),
    ("cast", ("cast",)),
    ("production", ("production", "filming")),
    ("release", ("release", "marketing")),
    ("reception", ("reception", "critical response", "reviews")),
    ("box office", ("box office",)),
    ("controversy", ("controversy", "censorship", "censure", "backlash")),
    ("analysis", ("analysis", "themes")),
    ("legacy", ("legacy", "impact", "sequel")),
)


def _split_sections(raw):
    """Découpe l'HTML d'un article en {titre de section: texte} (ordre source).

    UNE requête par article au lieu d'une par section : c'est ce qui évite
    les 429 de l'API MediaWiki (budget par IP) et garde le Plot entier.
    """
    raw = _STYLE_RE.sub(" ", raw or "")
    marks = list(_HEAD_RE.finditer(raw))
    out = {}
    for i, mark in enumerate(marks):
        head = html.unescape(mark.group(2)).replace("_", " ").lower().strip()
        end = marks[i + 1].start() if i + 1 < len(marks) else len(raw)
        close = raw.find("</h%s>" % mark.group(1), mark.end())
        start = close + 5 if close > 0 else mark.end()
        body = _text(raw[start:end])
        if not head or len(body) < 40:
            continue
        out[head] = (out[head] + " " + body) if head in out else body
    return out


def wikipedia_film(title, year=None):
    """Article complet -> sections utiles (Plot entier, Reception, etc.)."""
    key = "wp|%s|%s" % (title, year)

    def build():
        for page in _wiki_page_titles(title):
            raw, canon = _wiki_fulltext("en.wikipedia.org", page)
            if not raw:
                continue
            found = _split_sections(raw)
            if not found:
                continue
            out = {"page": canon, "sections": {}}
            used = set()
            for role, needles in _WP_ROLES:
                for head, body in found.items():
                    if head in used or not any(n in head for n in needles):
                        continue
                    used.add(head)
                    out["sections"][role] = head
                    out[role] = body[:12000 if role == "plot" else 6000]
                    break
            if out.get("plot") or out.get("reception"):
                out["url"] = ("https://en.wikipedia.org/wiki/%s"
                              % urllib.parse.quote(canon.replace(" ", "_")))
                return out
        return {}

    return _cached(key, _TTL["wikipedia"], build,
                   guard=lambda d: bool(d.get("plot")
                                        and (d.get("reception")
                                             or d.get("release"))))


# --------------------------------------------------------------- wikiquote --

def _clean_wikitext(line):
    t = _WIKI_LINK.sub(r"\1", line)
    t = _WIKI_TPL.sub("", t)
    t = re.sub(r"\[\[File:[^\]]*\]\]", "", t, flags=re.I)
    t = re.sub(r"'{2,}", "", t)
    t = re.sub(r"<ref[^>]*>.*?</ref>", "", t, flags=re.S | re.I)
    t = re.sub(r"</?[a-z][^>]*>", "", t, flags=re.I)
    return _WS_RE.sub(" ", html.unescape(t)).strip(" \t:;,-–—\"“”")


_WQ_SKIP = ("taglines", "cast", "external links", "see also", "references",
            "quotes about", "about", "further reading", "bibliography")
_WQ_CREDIT = ("written by", "directed by", "based on", "screenplay by")


def _split_quote(body, cap=28):
    """Garde la réplique ENTIÈRE ; ne coupe que si elle dépasse `cap` mots.

    Une phrase complète est ce qui s'ancre le mieux dans un transcript :
    la découper en fragments de 4 mots produisait des collisions partout.
    """
    if len(_words(body)) <= cap:
        return [body]
    chunks, cur = [], []
    for sent in re.split(r"(?<=[.!?])\s+", body):
        if cur and len(_words(" ".join(cur + [sent]))) > cap:
            chunks.append(" ".join(cur))
            cur = [sent]
        else:
            cur.append(sent)
    if cur:
        chunks.append(" ".join(cur))
    out = []
    for chunk in chunks:
        words = chunk.split()
        while len(words) > cap:      # phrase run-on sans ponctuation : on
            out.append(" ".join(words[:cap]))   # fenetre par paquets de cap
            words = words[cap:]
        if words:
            out.append(" ".join(words))
    return out


def _parse_wikiquote(wt):
    """Wikitext Wikiquote -> répliques prêtes à être ancrées dans un transcript."""
    out, seen, section = [], set(), ""
    for raw in (wt or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        head = re.match(r"^==+\s*([^=]+?)\s*==+$", line)
        if head:
            section = head.group(1).strip().lower()
            continue
        if section and any(s in section for s in _WQ_SKIP):
            continue
        if line.startswith(("{{", "[[File:", "[[Image:", "{|", "|", "!")):
            continue
        if not line.startswith(("*", ":")):
            continue
        body = line.lstrip("*:; ").strip()
        body = re.sub(r"\[[^\]]{1,80}\]", " ", body)   # [to Gurney], [in Chakobsa]
        body = _clean_wikitext(body)
        body = re.sub(r"^[A-Z][A-Za-z .'’-]{1,24}:\s*", "", body)
        if len(body) < 18 or body.lower().startswith(_WQ_CREDIT):
            continue
        # residus de liens imbriques ("... a cerebral ] ] of ] ...") : la
        # replique est mutilee, elle ne peut pas s'ancrer dans un transcript.
        if "[" in body or "]" in body:
            continue
        for cand in _split_quote(body):
            w = _words(cand)
            if not (5 <= len(w) <= 30):
                continue
            sig = " ".join(w)
            if sig in seen:
                continue
            seen.add(sig)
            out.append(cand.strip())
    return out


_PAGE_PAREN = re.compile(r"\((?:[^()]{0,20})\)")


def page_matches(page, title):
    """La page parle-t-elle vraiment de CE film ?

    Wikiquote n'a pas de page pour la plupart des films : la recherche
    renvoie alors des pages SANS RAPPORT ("Falcon Rising" -> "Science
    fiction", "Dexter's Laboratory"). Les parser produit 80 fausses
    repliques qui empoisonnent l'ancrage de scene (observe run 48439909946).
    """
    def toks(s):
        s = (s or "").lower().replace("–", "-")
        s = _PAGE_PAREN.sub(" ", s)          # "Heat (1995 film)" -> "heat"
        s = s.replace("&", " and ")
        return {w for w in _words(s) if len(w) > 2}

    want = toks(title)
    return bool(want) and want <= toks(page)


def wikiquote_lines(title, year=None):
    """RÉPLIQUES canoniques du film (source d'ancrage la plus fiable)."""
    key = "wq|%s|%s" % (title, year)

    def build():
        for page in _wiki_page_titles(title, host="en.wikiquote.org"):
            if not page_matches(page, title):
                C.log("[omni] wikiquote: page %r ignoree (pas ce film)" % page)
                continue
            data = _wiki_api("en.wikiquote.org", {
                "action": "parse", "page": page, "prop": "wikitext",
                "redirects": "1", "format": "json", "formatversion": 2})
            node = data.get("parse") or {}
            wt = node.get("wikitext") or ""
            if isinstance(wt, dict):
                wt = wt.get("*") or ""
            if not wt or "{{delete" in wt[:300].lower():
                continue
            lines = _parse_wikiquote(wt)
            if len(lines) >= 4:
                # Trace POSITIVE (audit) : sans elle, un run ne montrait que
                # les pages rejetees et il etait impossible de savoir quelle
                # page avait fourni les repliques (run 48444211568 : 80
                # repliques, aucune ligne sur leur origine).
                C.log("[omni] wikiquote: page %r retenue - %d repliques"
                      % (page, len(lines)))
                return lines[:80]
        return []

    return _cached(key, _TTL["wikiquote"], build, guard=lambda d: len(d) >= 4)


# ------------------------------------------------------- scores / offers --

def rt_scores(title):
    """Scores Rotten Tomatoes (presse + audience)."""
    slug = re.sub(r"[^a-z0-9]+", "_", (title or "").lower()).strip("_")
    key = "rt|%s" % slug

    def build():
        for url in ("https://www.rottentomatoes.com/m/%s" % slug,
                    "https://www.rottentomatoes.com/m/%s" % slug.replace("_", "")):
            page = _http(url, timeout=25)
            if not page or "audienceScore" not in page:
                continue
            out = {}
            m = re.search(r'"audienceScore":\{[^}]*?"scorePercent":"(\d+)%', page)
            if m:
                out["audience"] = int(m.group(1))
            m = re.search(r'"criticsScore":\{[^}]*?"scorePercent":"(\d+)%', page)
            if m:
                out["critics"] = int(m.group(1))
            if not out:
                pcts = re.findall(r'"scorePercent":"(\d+)%"', page)
                if len(pcts) >= 2:
                    out = {"critics": int(pcts[0]), "audience": int(pcts[1])}
            if out:
                out["url"] = url
                return out
        return {}

    return _cached(key, _TTL["rt"], build)


def mc_scores(title):
    """Metacritic : metascore presse + note utilisateurs (0-10)."""
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    key = "mc|%s" % slug

    def build():
        page = _http("https://www.metacritic.com/movie/%s/" % slug, timeout=25)
        if not page:
            return {}
        out = {}
        m = (re.search(r'"metaScore":\s*(\d{1,3})', page)
             or re.search(r"Metascore\s+(\d{1,3})\b", page))
        if m:
            out["metascore"] = int(m.group(1))
        m = re.search(r'"userScore":\s*(\d{1,4})', page)
        if m:
            val = int(m.group(1))
            out["user"] = round(val / 100.0, 2) if val > 10 else float(val)
        return out

    return _cached(key, _TTL["mc"], build)


def jw_popular(limit=60):
    """Films populaires US + où les regarder légalement (JustWatch)."""
    key = "jw|popular"

    def build():
        page = _http("https://www.justwatch.com/us/movies?sort_by=popular",
                     timeout=30)
        if not page:
            return []
        seen, out = set(), []
        for m in re.finditer(r'href="/us/movie/([a-z0-9-]+)"[^>]*>', page):
            slug = m.group(1)
            if slug in seen or len(slug) < 2:
                continue
            seen.add(slug)
            out.append({"title": slug.replace("-", " ").title(), "slug": slug})
            if len(out) >= limit:
                break
        return out

    return _cached(key, _TTL["jw"], build)


_JW_KNOWN = frozenset(name.lower() for name in (
    "Amazon Video", "Amazon Prime Video", "Prime Video", "Apple TV",
    "Apple TV+", "Apple TV Store", "Netflix", "Max", "HBO Max", "Hulu",
    "Disney+", "Disney Plus", "Paramount+", "Paramount Plus", "Peacock",
    "Peacock Premium", "YouTube", "YouTube Premium", "Google Play Movies",
    "Fandango at Home", "Vudu", "Tubi TV", "Tubi", "Pluto TV", "Freevee",
    "Starz", "Showtime", "MGM+", "MGM Plus", "Crackle", "Plex", "Kanopy",
    "Hoopla", "Spectrum On Demand", "DirecTV", "Xfinity", "Sling TV",
    "AMC+", "BET+", "BritBox", "Mubi", "The Criterion Channel",
    "Magnolia Selects", "Kino Now", "FlixFling", "Philo", "FuboTV",
    "The Roku Channel", "Roku", "Redbox", "Microsoft Store", "Shudder",
    "Sundance Now", "IFC Films Unlimited", "OVID.tv", "TNT", "TBS",
    "TCM", "Cinemax", "EPIX", "History Vault", "PBS", "Lionsgate Play",
    "MovieSphere", "Hi-YAH!", "Topic", "Kino Film Collection"))


def jw_offers(title):
    """Disponibilité légale US (abonnement / location / achat).

    JustWatch redirige souvent vers `<slug>-<annee>` : on lit l'URL finale
    renvoyée par la requête et on n'accepte que des NOMS de plateformes
    connus (sinon l'alt des affiches/acteurs polluait la liste).
    """
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    key = "jw|offers|%s" % slug

    def build():
        meta = {}
        page = _http("https://www.justwatch.com/us/movie/%s" % slug,
                     timeout=25, meta=meta)
        if not page:
            return {}
        names = []
        for alt in re.findall(r'alt="([^"]{2,32})"', page):
            name = html.unescape(alt).strip()
            if name.lower() in _JW_KNOWN and name not in names:
                names.append(name)
        if not names:
            return {}
        return {"url": meta.get("url") or
                       "https://www.justwatch.com/us/movie/%s" % slug,
                "providers": names}

    return _cached(key, _TTL["jw"], build)


# ------------------------------------------------------- archive.org footage --

def archive_feature(title, year=None, limit=5):
    """Métrage du DOMAINE PUBLIC correspondant (footage réel, URL directe)."""
    key = "ia|%s|%s" % (title, year)

    def build():
        safe = re.sub(r'["\\]', "", title or "")
        q = 'title:("%s") AND collection:(feature_films OR classic_tv)' % safe
        url = ("https://archive.org/advancedsearch.php?q=%s"
               "&fl%%5B%%5D=identifier&fl%%5B%%5D=title&fl%%5B%%5D=year"
               "&fl%%5B%%5D=downloads&sort%%5B%%5D=downloads+desc&rows=%d"
               "&output=json" % (urllib.parse.quote(q), limit))
        data = _json(url, timeout=35)
        docs = ((data.get("response") or {}).get("docs") or [])
        out = []
        for doc in docs:
            ident = doc.get("identifier")
            if not ident:
                continue
            meta = _json("https://archive.org/metadata/%s" % ident, timeout=30)
            best = None
            for f in (meta.get("files") or []):
                name = f.get("name") or ""
                if not name.lower().endswith((".mp4", ".m4v", ".mkv", ".webm")):
                    continue
                h = int(float(f.get("height") or 0))
                if not best or h > best["height"]:
                    best = {"file": name, "height": h,
                            "size": int(float(f.get("size") or 0))}
            if not best:
                continue
            out.append({"source": "archive.org", "identifier": ident,
                        "title": doc.get("title") or ident,
                        "year": doc.get("year") or "",
                        "url": "https://archive.org/download/%s/%s"
                               % (ident, urllib.parse.quote(best["file"])),
                        "height": best["height"], "size": best["size"],
                        "license": "public-domain / archive collection"})
        out.sort(key=lambda x: -x["height"])
        return out

    return _cached(key, _TTL["ia"], build)


# ------------------------------------------------------------- discovery --

_WIKI_FILM_ROW = re.compile(
    r'<i>\s*<a[^>]+title="([^"]+)"[^>]*>([^<]+)</a>', re.S)


def wikipedia_film_list(year=None):
    """Tous les films américains listés pour l'année (source de découverte)."""
    year = int(year or time.gmtime().tm_year)
    key = "wplist|%d" % year

    def build():
        page = _http("https://en.wikipedia.org/wiki/List_of_American_films_of_%d"
                     % year, timeout=45)
        if not page:
            return []
        out, seen = [], set()
        for _title_attr, label in _WIKI_FILM_ROW.findall(page):
            clean = _text(label)
            if not clean or clean.lower() in seen or len(clean) > 70:
                continue
            seen.add(clean.lower())
            out.append(clean)
        return out[:400]

    titles = _cached(key, _TTL["wikipedia"], build)
    C.log("[omni] wikipedia list %d: %d film(s)" % (year, len(titles)))
    return titles


_YEAR_TAIL = re.compile(r"\b(19\d{2}|20\d{2})\b")


def discovery_titles(limit=120):
    """"Scrape tout" côté découverte : union de toutes les listes chaudes.

    Chaque entrée porte une `year` quand elle est connue : le release gate
    de vf_movies refuse un film sans année (c'est ce qui bloque les faux
    "full movie" de films pas encore sortis).
    """
    out, seen = [], set()
    this_year = time.gmtime().tm_year

    def add(name, items, year=""):
        n = 0
        for item in items:
            if isinstance(item, dict):
                title = item.get("title") or ""
                yr = str(item.get("year") or year or "")
            else:
                title, yr = item, str(year or "")
            if not yr:
                hit = _YEAR_TAIL.search(title or "")
                if hit:
                    yr = hit.group(1)
            key = (title or "").strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            out.append({"title": title.strip(), "from": name,
                        "year": str(yr or "")})
            n += 1
        C.log("[omni] discovery %-14s +%d" % (name, n))

    add("wikipedia", wikipedia_film_list(this_year), this_year)
    add("justwatch", jw_popular())
    return out[:limit]


# --------------------------------------------------------------- dossier --

def _dedupe(items, cap=80):
    out, seen = [], set()
    for it in items or []:
        it = (it or "").strip()
        key = " ".join(_words(it))
        if len(key) < 12 or key in seen:
            continue
        seen.add(key)
        out.append(it)
        if len(out) >= cap:
            break
    return out


def dossier(title, year=None, root=None):
    """TOUT ce que le web public dit du film, en un seul objet.

    Retour (clés absentes = fournisseur muet) :
      wikidata / wikipedia / scores{rt,mc} / offers / footage / phrases /
      controversy / moments
    """
    import vf_buzz as B

    # Tout fournisseur reçoit le titre PROPRE : "Falcon Rising (2014) Michael
    # Jai White, Neal McDonough | Full Movie" -> ("Falcon Rising", 2014).
    # Sans cela, tous les fournisseurs répondent 404 (run 48439909946).
    raw_title, title, year = title, *split_movie_title(title, year)
    out = {"title": title, "year": year}
    if raw_title and raw_title.strip() != title:
        out["raw_title"] = raw_title
    C.log("[omni] cle de recherche: %r (%s) <- %r"
          % (title, year or "?", raw_title))
    out["wikidata"] = wikidata_movie(title, year)
    out["wikipedia"] = wikipedia_film(title, year)
    for key, fn in (("rt", rt_scores), ("mc", mc_scores)):
        val = fn(title)
        if val:
            out.setdefault("scores", {})[key] = val
    offers = jw_offers(title)
    if offers:
        out["offers"] = offers
    footage = archive_feature(title, year)
    if footage:
        out["footage"] = footage

    # RÉPLIQUES : Wikiquote (canonique) + Reddit/YouTube (ce dont on parle).
    phrases = list(wikiquote_lines(title, year))
    try:
        buzz = B.movie_deep_buzz(title, year, root=root or ROOT)
        phrases += list(buzz.get("quotes") or [])
        out["buzz"] = {k: buzz.get(k) for k in
                       ("matches", "upvotes", "controversy", "source")}
    except Exception as exc:  # noqa: BLE001
        C.log("[omni] buzz indisponible: %s" % str(exc)[:100])
    out["phrases"] = _dedupe(phrases)

    # POLÉMIQUE + ZONES : Wikipédia (Reception/Controversy) + Reddit.
    wp = out.get("wikipedia") or {}
    corpus = [wp.get(k) or "" for k in ("reception", "controversy",
                                       "release", "box office")]
    try:
        import vf_buzz as B2
        out["controversy"] = B2.controversy_score(corpus)
        out["moments"] = B2.moment_hints(corpus)
    except Exception:  # noqa: BLE001
        out["controversy"] = 0.0
        out["moments"] = {}
    C.log("[omni] dossier %r: phrases=%d contra=%.2f zones=%s footage=%d "
          "offers=%d"
          % (title, len(out["phrases"]), out["controversy"],
             ",".join(sorted(out["moments"])) or "none",
             len(out.get("footage") or []),
             len((out.get("offers") or {}).get("providers") or [])))
    return out


def merge_buzz(buzz, omni, cap=140):
    """Fusionne un dossier omni dans l'objet `buzz` lu par vf_scenes.

    - quotes : Reddit/YouTube d'abord (ce dont on parle), Wikiquote ensuite
      (formulation exacte -> ancrage précis), dédupliqué, plafonné à `cap` ;
    - moments : SOMME des zones (deux sources qui pointent la fin = signal) ;
    - controversy : max des deux mesures (aucune source ne dilue l'autre).
    """
    out = dict(buzz or {})
    merged = list(out.get("quotes") or [])
    seen = {" ".join(_words(q)) for q in merged}
    for phrase in (omni or {}).get("phrases") or []:
        key = " ".join(_words(phrase))
        if not key or key in seen:
            continue
        seen.add(key)
        merged.append(phrase)
    out["quotes"] = merged[:cap]
    zones = dict(out.get("moments") or {})
    for zone, hits in ((omni or {}).get("moments") or {}).items():
        zones[zone] = int(zones.get(zone) or 0) + int(hits or 0)
    out["moments"] = zones
    out["controversy"] = max(float(out.get("controversy") or 0.0),
                             float((omni or {}).get("controversy") or 0.0))
    if omni:
        out["omni"] = {
            "wikipedia": (omni.get("wikipedia") or {}).get("page") or "",
            "scores": omni.get("scores") or {},
            "offers": (omni.get("offers") or {}).get("providers") or [],
            "public_domain_footage": len(omni.get("footage") or []),
        }
    return out


def health():
    """Etat des fournisseurs (une sonde légère, sans casser un run)."""
    probes = {
        "wikidata": lambda: bool(wikidata_movie("Dune: Part Two", 2024)),
        "wikipedia": lambda: bool(wikipedia_film("Dune: Part Two", 2024)),
        "wikiquote": lambda: bool(wikiquote_lines("Pulp Fiction")),
        "rottentomatoes": lambda: bool(rt_scores("Dune: Part Two")),
        "metacritic": lambda: bool(mc_scores("Dune: Part Two")),
        "justwatch": lambda: bool(jw_popular(3)),
        "archive.org": lambda: bool(archive_feature("Nosferatu", 1922, 2)),
    }
    report = {}
    for name, probe in probes.items():
        try:
            report[name] = "ok" if probe() else "empty"
        except Exception as exc:  # noqa: BLE001
            report[name] = "fail:%s" % str(exc)[:60]
        C.log("[omni] health %-14s %s" % (name, report[name]))
    return report


if __name__ == "__main__":
    import sys
    # Console Windows cp1252 : un dossier contenant une apostrophe typographique
    # ("’") ou un caractere CJK faisait planter le print. Ce n'est pas une
    # panne de recherche, seulement de l'affichage -> on force UTF-8.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) > 1 and sys.argv[1] == "--health":
        print(json.dumps(health(), ensure_ascii=False, indent=2))
    elif len(sys.argv) > 1:
        name = sys.argv[1]
        yr = sys.argv[2] if len(sys.argv) > 2 else None
        print(json.dumps(dossier(name, yr), ensure_ascii=False, indent=2)[:20000])
    else:
        print(json.dumps(discovery_titles(40), ensure_ascii=False, indent=2))
