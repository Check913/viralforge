# -*- coding: utf-8 -*-
"""Vrai scraping multi-backends : l'extraction est faite par des TIERS.

yt-dlp extrait cote client -> une IP datacenter (GitHub Actions) se fait
bloquer ("Sign in to confirm you're not a bot") ou recoit une session
SABR-only. Ici ce sont les BACKENDS (instances Invidious puis Piped) qui
interrogent YouTube depuis LEURS IP et rendent des URLs googlevideo
pretes a telecharger ; nous ne faisons plus qu'un telechargement HTTP
banal avec Range + reprise + verification de taille, puis un merge
ffmpeg (aucun reencodage).

Cascade : N instances Invidious puis N instances Piped, chaque backend
interroge UNE fois (pas de boucle agressive sur les benevoles), timeouts
courts, journalisation de chaque echec pour le diagnostic CI.

local=true (2026-11-20) : l'API Invidious est appelee avec ?local=true ->
les URLs renvoyees passent PAR LE PROXY DE L'INSTANCE (host = instance)
au lieu de googlevideo direct. Verifie en conditions reelles :
chocolatemoo53 (US) 83 formats, GET Range via l'instance -> HTTP 206.
Les octets media ne touchent donc plus jamais notre IP : le mur
datacenter (GitHub Actions) ne s'applique plus au telechargement.
Repli par instance : local=false -> URLs googlevideo directes (residentiel).

Robustesse : reprise sur interruption (Range: bytes=N-), verification
Content-Length, taille attendue, erreurs explicites pour chaque backend.
"""
import shutil
import sys
import tempfile
import time
from pathlib import Path

import requests

import vf_common as C

INVIDIOUS_INSTANCES = [
    "https://yt.chocolatemoo53.com",
    "https://invidious.nerdvpn.de",
    "https://invidious.tiekoetter.com",
    "https://yewtu.be",
    "https://invidious.privacydev.net",
    "https://iv.melmac.space",
    "https://invidious.f5.si",
    "https://invidious.reallyaweso.me",
]

PIPED_HOSTS = [
    "https://pipedapi.kavin.rocks",
    "https://api.piped.private.coffee",
    "https://pipedapi.ducks.party",
    "https://pipedapi.adminforge.de",
    "https://pipedapi.reallyaweso.me",
    "https://pipedapi.leptons.xyz",
]

# itags "plain https" historiques : 137/299=1080p, 298/302=720p60,
# 135=480p, 134=360p ; audio 140=m4a 128k, 251=opus ~128k, 250, 139.
VIDEO_ITAG_PREF = [137, 299, 298, 135, 134, 133]
AUDIO_ITAG_PREF = [140, 251, 250, 139]

_TIMEOUT = 25          # s, par requete API
_CHUNK = 1 << 20       # 1 MiB par bloc de telechargement
_MAX_ATTEMPTS = 6      # tentatives de reprise par fichier
_UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0",
       "Accept": "*/*"}


def _int(v, default=0):
    try:
        return int(str(v).split()[0].replace(",", ""))
    except (ValueError, IndexError, TypeError):
        return default


def _api_get(url):
    r = requests.get(url, headers=_UA, timeout=_TIMEOUT)
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError("API erreur: %s" % str(data.get("error"))[:140])
    return data


def _url_host(u):
    try:
        from urllib.parse import urlparse
        return (urlparse(u).netloc or "").lower()
    except Exception:  # noqa: BLE001
        return ""


def _pick(formats, itags):
    by_itag = {str(f.get("itag")): f for f in formats or []}
    for it in itags:
        f = by_itag.get(str(it))
        if f and f.get("url"):
            return f
    return None


def _ext_of(mime):
    mime = (mime or "").lower()
    return "webm" if "webm" in mime else "mp4"


def _parse_total(headers):
    """Taille totale depuis Content-Range/Content-Length (None si inconnue)."""
    cr = headers.get("Content-Range") or ""
    total = None
    if "/" in cr:
        try:
            total = int(cr.rsplit("/", 1)[1])
        except ValueError:
            total = None
    if total is None:
        cl = headers.get("Content-Length")
        total = int(cl) if cl else None
    return total


def _probe_url(url):
    """Range 0-999 : renvoie (ok, total_octets ou None).

    Double transport : requests d'abord, fallback urllib (stdlib) car
    certains n¦uds googlevideo refusent la pile requests selon la machine
    (proxy/IPv6) alors qu'urllib passe — vérifié 2026-11-20.
    """
    hdrs = dict(_UA, Range="bytes=0-999")
    try:
        r = requests.get(url, headers=hdrs, timeout=_TIMEOUT, stream=True)
        with r:
            if r.status_code in (200, 206):
                return True, _parse_total(r.headers)
    except Exception:
        pass
    try:
        import urllib.request
        req = urllib.request.Request(url, headers=hdrs)
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            if resp.status not in (200, 206):
                return False, None
            return True, _parse_total(resp.headers)
    except Exception:
        return False, None


def _download_with_resume(url, dest, expected=None):
    """Telecharge en streaming avec reprise Range. Retourne le chemin."""
    dest = Path(dest)
    if expected and dest.exists() and dest.stat().st_size >= expected:
        return dest
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        done = dest.stat().st_size if dest.exists() else 0
        headers = dict(_UA)
        if done:
            headers["Range"] = "bytes=%d-" % done
        try:
            stream, status, close_fn = None, None, None
            try:
                r = requests.get(url, headers=headers, timeout=(20, 60),
                                 stream=True)
                stream, status, close_fn = r.raw, r.status_code, r.close
            except requests.RequestException:
                # Fallback urllib : passe la où requests est bloqué
                # (proxy/IPv6 local, vérifié 2026-11-20).
                import urllib.request
                resp = urllib.request.urlopen(
                    urllib.request.Request(url, headers=headers), timeout=60)
                stream, status, close_fn = resp, resp.status, resp.close
            if status not in (200, 206):
                close_fn()
                raise IOError("HTTP %s" % status)
            try:
                # 206 + Range accepté -> on continue le fichier ; sinon
                # (200) le serveur ignore la reprise -> on repart à zéro.
                mode = "ab" if (done and status == 206) else "wb"
                with open(dest, mode) as fh:
                    while True:
                        chunk = stream.read(_CHUNK)
                        if not chunk:
                            break
                        fh.write(chunk)
            finally:
                close_fn()
            got = dest.stat().st_size
            if expected and got < expected * 0.99:
                raise IOError("taille %d < attendu %d" % (got, expected))
            return dest
        except Exception as exc:  # noqa: BLE001
            C.log("[fetch] reprise %d/%d (%s): %s"
                  % (attempt, _MAX_ATTEMPTS, dest.name, str(exc)[:120]))
            time.sleep(2 * attempt)
    raise RuntimeError("telechargement impossible: %s" % dest.name)


def _merge(video, audio, outdir):
    """ffmpeg -c copy -> outdir/source.mp4 (aucun reencodage)."""
    out = Path(outdir) / "source.mp4"
    if out.exists():
        out.unlink()
    cmd = ["ffmpeg", "-y", "-i", str(video), "-i", str(audio),
           "-c", "copy", "-movflags", "+faststart", str(out)]
    code, outp = C.run(cmd, capture=True, timeout=1800)
    if code != 0 or not out.exists():
        raise RuntimeError("merge ffmpeg echoue:\n" + (outp or "")[-600:])
    return out


def _order_vids(vids):
    """Tri : itags preferes d'abord, puis hauteur decroissante."""
    def key(f):
        try:
            return (0, VIDEO_ITAG_PREF.index(int(f.get("itag") or -1)))
        except ValueError:
            pass
        res = f.get("resolution") or f.get("_h") or 0
        digits = "".join(ch for ch in str(res) if ch.isdigit())
        return (1, -int(digits) if digits else 0)
    return sorted(vids, key=key)


def _order_auds(auds):
    def key(f):
        try:
            return (0, AUDIO_ITAG_PREF.index(int(f.get("itag") or -1)))
        except ValueError:
            return (1, -_int(f.get("bitrate")))
    return sorted(auds, key=key)


def _choose_pair(vids, auds, base):
    """Choisit une paire (vf, af, size_v, size_a) resilient.

    1) Sonde jusqu'a 5x5 combinaisons (video, audio) — la connectivite
       googlevideo flappe par noeud/URL (verifie 2026-11-20) ; une seule
       sonde rejetait des paires qui marchent reellement.
    2) Aucune paire sondee OK -> renvoie quand meme la meilleure paire
       SANS tailles attendues (expected=None) : la sonde s'est deja trompee
       alors que le telechargement reel passait. _download_with_resume
       fera foi.
    """
    vids, auds = _order_vids(vids), _order_auds(auds)
    for vf in vids[:5]:
        ok_v, size_v = _probe_url(vf["url"])
        if not ok_v:
            continue
        for af in auds[:5]:
            ok_a, size_a = _probe_url(af["url"])
            if ok_a:
                return vf, af, size_v, size_a
    if vids and auds:
        C.log("[fetch] %s: sondes KO -> paire best-effort sans taille" % base)
        return vids[0], auds[0], None, None
    raise RuntimeError("%s: aucune paire video+audio" % base)


def fetch_via_invidious(host, video_id, max_height=1080, local=True):
    """Une instance Invidious -> meta (video<=max_h + audio) ou leve.

    local=True : ?local=true -> l'instance PROXIFIE le media (URLs
    renvoyees pointant vers elle) ; nos requetes ne touchent plus
    googlevideo. local=False : URLs googlevideo directes.
    """
    base = host.rstrip("/")
    api = "%s/api/v1/videos/%s" % (base, video_id)
    if local:
        api += "?local=true"
    data = _api_get(api)
    adp = data.get("adaptiveFormats") or []
    if not adp:
        raise RuntimeError("%s: aucun adaptiveFormats" % base)

    def h(f):
        res = f.get("resolution") or ""
        digits = ""
        for ch in str(res):
            if ch.isdigit():
                digits += ch
            elif digits:
                break
        return int(digits) if digits else 0

    vids = [f for f in adp
            if "video" in (f.get("type") or "")
            and "audio" not in (f.get("type") or "")
            and h(f) <= max_height and h(f) > 0 and f.get("url")]
    auds = [f for f in adp
            if "audio" in (f.get("type") or "")
            and "video" not in (f.get("type") or "")
            and f.get("url")]
    if not vids or not auds:
        raise RuntimeError("%s: pas de piste video+audio (v=%d a=%d)"
                           % (base, len(vids), len(auds)))
    vf, af, size_v, size_a = _choose_pair(vids, auds, base)
    proxied = _url_host(vf.get("url") or "") == base.split("//", 1)[-1].lower()
    return {
        "host": base,
        "title": data.get("title") or "",
        "duration": float(_int(data.get("lengthSeconds"))),
        "video_url": vf["url"], "video_size": size_v,
        "video_itag": vf.get("itag"), "video_res": vf.get("resolution"),
        "video_ext": _ext_of(vf.get("type")),
        "audio_url": af["url"], "audio_size": size_a,
        "audio_itag": af.get("itag"),
        "audio_ext": _ext_of(af.get("type")) if "webm" in (af.get("type") or "").lower() else "m4a",
        "proxied": proxied,
    }


def fetch_via_piped(host, video_id, max_height=1080):
    """Une instance Piped -> meta (video<=max_h + audio) ou leve."""
    base = host.rstrip("/")
    data = _api_get("%s/streams/%s" % (base, video_id))
    vids, auds = [], []
    for s in data.get("videoStreams") or []:
        if not s.get("url") or s.get("videoOnly") is not True:
            continue
        q = str(s.get("quality") or "")
        digits = ""
        for ch in q:
            if ch.isdigit():
                digits += ch
            elif digits:
                break
        if digits and int(digits) <= max_height:
            s["_h"] = int(digits)
            s["_ext"] = _ext_of(s.get("mimeType"))
            vids.append(s)
    for s in data.get("audioStreams") or []:
        if not s.get("url"):
            continue
        mime = (s.get("mimeType") or "").lower()
        if "mp4" in mime or "m4a" in mime:
            s["_ext"] = "m4a"
        elif "webm" in mime or "opus" in mime:
            s["_ext"] = "webm"
        else:
            continue
        auds.append(s)
    if not vids or not auds:
        raise RuntimeError("%s: pas de piste video+audio (v=%d a=%d)"
                           % (base, len(vids), len(auds)))
    vf, af, size_v, size_a = _choose_pair(vids, auds, base)
    return {
        "host": base,
        "title": data.get("title") or "",
        "duration": float(_int(data.get("duration"))),
        "video_url": vf["url"], "video_size": size_v,
        "video_itag": vf.get("itag"), "video_res": vf.get("quality"),
        "video_ext": vf.get("_ext", "mp4"),
        "audio_url": af["url"], "audio_size": size_a,
        "audio_itag": af.get("itag"),
        "audio_ext": af.get("_ext", "m4a"),
    }


def _backends():
    return ([("invidious", h) for h in INVIDIOUS_INSTANCES]
            + [("piped", h) for h in PIPED_HOSTS])


def _udate(unix_seconds):
    """unix -> YYYYMMDD (ou '')."""
    try:
        import datetime
        ts = float(unix_seconds)
        if ts > 1e12:  # ms (Piped)
            ts /= 1000.0
        if ts > 0:
            return datetime.datetime.utcfromtimestamp(ts).strftime("%Y%m%d")
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return ""


def probe_metadata(video_id):
    """Metadata (titre/chaine/duree/date) via les backends, sans telechargement."""
    errs = []
    for kind, host in _backends():
        try:
            base = host.rstrip("/")
            if kind == "invidious":
                d = _api_get("%s/api/v1/videos/%s" % (base, video_id))
                chan = d.get("author") or ""
                dur = d.get("lengthSeconds") or 0
                udate = _udate(d.get("published"))
            else:
                d = _api_get("%s/streams/%s" % (base, video_id))
                chan = d.get("uploader") or ""
                dur = d.get("duration") or 0
                udate = _udate(d.get("uploaded")) or _udate(d.get("uploadedDate"))
            return {
                "id": video_id,
                "title": d.get("title") or "(untitled)",
                "channel": chan,
                "duration": float(_int(dur)),
                "webpage_url": "https://www.youtube.com/watch?v=" + video_id,
                "upload_date": udate,
            }
        except Exception as exc:  # noqa: BLE001
            errs.append("%s: %s" % (host, str(exc)[:120]))
    raise RuntimeError("metadata impossible sur tous les backends:\n"
                       + "\n".join(errs))


def multi_backend_download(video_id, outdir, max_height=1080):
    """Cascade multi-backends -> outdir/source.mp4. Leve si tout echoue.

    Invidious : essai 1 = URLs proxifiees par l'instance (local=true,
    media via l'instance, aucune requete googlevideo de notre IP) ;
    essai 2 (repli) = URLs googlevideo directes (residentiel).
    """
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    errors = []
    for kind, host in _backends():
        C.log("[fetch] backend %s %s ..." % (kind, host))
        if kind == "invidious":
            plans = [("proxy local=true", True), ("direct googlevideo", False)]
        else:
            plans = [("", None)]
        for label, local_flag in plans:
            tmp = None
            try:
                if local_flag is None:
                    meta = fetch_via_piped(host, video_id, max_height)
                else:
                    meta = fetch_via_invidious(host, video_id, max_height,
                                               local=local_flag)
                C.log("[fetch] essai %s %s OK: %s | itag v=%s (%s) a=%s proxied=%s"
                      % (label or "unique", host, meta["title"][:60],
                         meta["video_itag"], meta["video_res"],
                         meta["audio_itag"], meta.get("proxied")))
                tmp = Path(tempfile.mkdtemp(prefix="vf_fetch_", dir=str(outdir)))
                vpath = _download_with_resume(
                    meta["video_url"], tmp / ("v." + meta["video_ext"]),
                    meta["video_size"])
                apath = _download_with_resume(
                    meta["audio_url"], tmp / ("a." + meta["audio_ext"]),
                    meta["audio_size"])
                src = _merge(vpath, apath, outdir)
                C.log("[fetch] source.mp4 pret (%.1f Mo)"
                      % (src.stat().st_size / 1048576.0))
                return src
            except Exception as exc:  # noqa: BLE001
                errors.append("%s(%s/%s): %s" % (host, kind, label or "unique",
                                                 str(exc)[:200]))
                C.log("[fetch] essai %s %s echoue: %s"
                      % (label or "unique", host, str(exc)[:160]))
            finally:
                if tmp is not None:
                    shutil.rmtree(tmp, ignore_errors=True)
    raise RuntimeError("tous les backends ont echoue:\n" + "\n".join(errors))


if __name__ == "__main__":
    _vid = sys.argv[1]
    _out = sys.argv[2] if len(sys.argv) > 2 else "."
    _src = multi_backend_download(_vid, _out)
    C.log("[fetch] CLI OK: %s" % _src)
