"""ViralForge v2 - YouTube publishing via the official API.

Adapted from the battle-tested AutoPipe upload stack (resumable upload, US
localization, channel-country alignment, captions, playlist, pinned comment),
as a standalone module with zero AutoPipe imports.
"""
import datetime as dt
import json
import time
from pathlib import Path

import vf_common as C

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]
DESC_MAX_BYTES = 4900  # YouTube API limit is 5000 bytes (not chars)

# ----------------------------------------------------------- quota rotation
# Allocation YouTube Data API par defaut = ~10 000 unites/jour PAR projet
# Google Cloud. Une publication reelle coute :
#   videos.insert 1600 + captions.insert 400 + commentThreads.insert 50
#   + thumbnails.set 50 + lists ~10  =>  ~2 100 unites  ->  ledger 2 200.
# 24 publications/jour exigent donc ~6 projets (ou une extension de quota
# approuvee par Google). Le ledger partage (data/quota_state.json, commite
# par le workflow) suit l'usage par projet d'un run CI a l'autre.
COST_PUBLISH = 2200          # unites debitees au ledger par publication
SCRAPE_MARGIN = 300          # marge fallback search.list (100 unites/appel)
DAILY_QUOTA_DEFAULT = 10000  # allocation quotidienne par defaut par projet

# projet actif de CE process (pose par select_project, lu par get_service)
_ACTIVE_PROJECT = {}


def _utcnow():
    return dt.datetime.now(dt.timezone.utc)


def _truncate_bytes(s, limit=DESC_MAX_BYTES):
    b = str(s or "").encode("utf-8")
    if len(b) <= limit:
        return str(s or "")
    cut = b[:limit]
    while cut:
        try:
            return cut.decode("utf-8")
        except UnicodeDecodeError:
            cut = cut[:-1]
    return ""


def fit_tags(tags):
    """Dedup + 500-byte total budget (the REAL API limit, quotes included)."""
    out, total, seen = [], 0, set()
    for t in (tags or []):
        if isinstance(t, str):
            for piece in t.split(","):
                piece = piece.strip()
                if not piece or piece.lower() in seen:
                    continue
                seen.add(piece.lower())
                add = piece if not out else "," + piece
                if total + len(add.encode("utf-8")) > 480:
                    continue
                out.append(piece)
                total += len(add.encode("utf-8"))
    return out


# --------------------------------------------------------------------- geo

_geo_cache = {}


def check_exit_country(cfg, root=None, force=False):
    """Prove (or report) the effective egress country seen by YouTube.

    strict -> raise unless US ; warn -> log only ; off -> skip.
    Result cached per egress for geo_check_ttl_min minutes.
    """
    net = cfg["network"]
    mode = str(net.get("geo_check", "warn")).lower()
    if mode == "off":
        return {"ok": True, "skipped": True, "country": None}
    url = net.get("geo_check_url")
    expected = str(net.get("geo_expected_country", "US")).upper()
    proxy = str(net.get("upload_proxy") or "").strip()
    key = proxy or "direct"
    now = time.time()
    ttl = float(net.get("geo_check_ttl_min", 30)) * 60
    if not force and key in _geo_cache and now - _geo_cache[key]["ts"] < ttl:
        return _geo_cache[key]["res"]
    res = {"ok": False, "country": None, "ip": None, "egress": key}
    try:
        import requests
        proxies = {"http": proxy, "https": proxy} if proxy else None
        r = requests.get(url, proxies=proxies, timeout=15)
        data = r.json()
        res = {"ok": data.get("countryCode") == expected,
               "country": data.get("countryCode"), "ip": data.get("query"),
               "egress": key, "isp": data.get("isp")}
    except Exception as exc:  # noqa: BLE001
        res["error"] = str(exc)
    _geo_cache[key] = {"ts": now, "res": res}
    if res["ok"]:
        C.log("[geo] egress proven %s (ip %s)" % (res.get("country"), res.get("ip")))
        return res
    msg = "[geo] egress is %r (expected %s) - ip=%s isp=%s" % (
        res.get("country"), expected, res.get("ip"), res.get("isp"))
    if mode == "strict":
        raise RuntimeError("US geo-lock active and unproven egress: " + msg)
    C.log("[geo] WARNING (mode=%s): %s" % (mode, msg))
    return res


def apply_upload_proxy(cfg):
    """Route ALL publishing traffic through the configured US proxy."""
    proxy = str(cfg["network"].get("upload_proxy") or "").strip()
    if not proxy:
        return None
    import os
    os.environ["HTTP_PROXY"] = proxy
    os.environ["HTTPS_PROXY"] = proxy
    os.environ["http_proxy"] = proxy
    os.environ["https_proxy"] = proxy
    if not proxy.lower().startswith(("http://", "https://")):
        os.environ["HTTP_PROXY"] = "http://" + proxy
        os.environ["HTTPS_PROXY"] = "http://" + proxy
    C.log("[proxy] publishing traffic routed through US egress")
    return proxy


def fix_proxy_env(cfg):
    """proxy_mode=fix: rewrite declared https:// local proxies to http://."""
    import os
    if str(cfg["network"].get("proxy_mode", "direct")) != "fix":
        return
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        v = os.environ.get(k)
        if v and v.startswith("https://"):
            os.environ[k] = v.replace("https://", "http://", 1)


# ------------------------------------------------------------------ service

def _missing_scopes(creds):
    have = set(creds.scopes or [])
    return sorted(set(SCOPES) - have)


def _build_service(creds, cfg):
    """AuthorizedHttp-based client (proven against YouTube resumable uploads)."""
    import httplib2
    from google_auth_httplib2 import AuthorizedHttp
    from googleapiclient.discovery import build

    upload_proxy = bool(str(cfg["network"].get("upload_proxy") or "").strip())
    if upload_proxy:
        proxy_info = httplib2.proxy_info_from_environment
    elif str(cfg["network"].get("proxy_mode", "direct")) == "direct":
        proxy_info = lambda *args, **kwargs: None  # noqa: E731
    else:
        proxy_info = httplib2.proxy_info_from_environment
    http = httplib2.Http(timeout=120, proxy_info=proxy_info)
    # 308 Resume Incomplete carries no Location header: never treat as redirect.
    http.redirect_codes = set(http.redirect_codes) - {308}
    return build("youtube", "v3", http=AuthorizedHttp(creds, http=http),
                 cache_discovery=False)


def get_service(cfg=None, root=None):
    """Build an authorized YouTube client from local OAuth files."""
    import vf_config
    cfg = cfg or vf_config.load_config()
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    fix_proxy_env(cfg)
    apply_upload_proxy(cfg)
    if _ACTIVE_PROJECT.get("token"):
        tk_p = Path(_ACTIVE_PROJECT["token"])
        cs_p = Path(_ACTIVE_PROJECT["client_secrets"])
    else:
        cs_p, tk_p = vf_config.resolve_credentials(cfg, root)
    if not tk_p or not Path(tk_p).exists():
        raise FileNotFoundError(
            "token.json introuvable (config publish.token_file ou "
            "AutoPipe install). Publication impossible sans OAuth.")
    creds = Credentials.from_authorized_user_file(str(tk_p), SCOPES)
    missing = _missing_scopes(creds) if creds else None
    if missing:
        C.log("[upload] WARNING: token without required scopes: %s" % ", ".join(missing))
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        try:
            Path(tk_p).write_text(creds.to_json(), encoding="utf-8")
        except OSError:
            pass
    return _build_service(creds, cfg)


# ------------------------------------------------------------ quota ledger

def _quota_ledger_path(cfg, root=None):
    import vf_config
    root = Path(root) if root else vf_config.ROOT
    rel = str((cfg.get("publish") or {}).get("quota_ledger_file")
              or "data/quota_state.json")
    return root / rel


def _quota_budget(cfg):
    try:
        return int((cfg.get("publish") or {}).get("quota_budget")
                   or DAILY_QUOTA_DEFAULT)
    except (TypeError, ValueError):
        return DAILY_QUOTA_DEFAULT


def quota_ledger(cfg=None, root=None):
    """Usage de quota PAR PROJET pour AUJOURD'HUI (UTC). Reset chaque jour."""
    import vf_config
    cfg = cfg or vf_config.load_config()
    p = _quota_ledger_path(cfg, root)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        data = {}
    today = _utcnow().date().isoformat()
    if not isinstance(data, dict) or data.get("day") != today:
        data = {"day": today, "projects": {}}
    data.setdefault("projects", {})
    return data


def _quota_save(cfg, root, data):
    p = _quota_ledger_path(cfg, root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                 encoding="utf-8")


def _project_used(ledger, label):
    pr = (ledger.get("projects") or {}).get(label) or {}
    try:
        return int(pr.get("used") or 0)
    except (TypeError, ValueError):
        return 0


def list_credential_sets(cfg=None, root=None):
    import vf_config
    cfg = cfg or vf_config.load_config()
    return vf_config.iter_credential_sets(cfg, root)


def select_project(cfg=None, root=None, need=None):
    """Choisit le projet (jeu de credentials) qui a du quota disponible.

    Politique fail-closed : prendre le projet le MOINS consomme dont le
    ledger laisse la place pour `need` unites (defaut : une publication +
    marge de scrape). Pose le projet actif process-wide : tous les
    get_service() suivants de CE job debiteront le MEME projet. Retourne le
    label du projet, ou None quand TOUS les projets configures sont
    epuises (l'appelant saute la fenetre gracieusement - exit 0, job vert).
    Leve FileNotFoundError quand AUCUN jeu de credentials n'existe.
    """
    import vf_config
    cfg = cfg or vf_config.load_config()
    root = Path(root) if root else vf_config.ROOT
    sets = list_credential_sets(cfg, root)
    if not sets:
        raise FileNotFoundError(
            "aucun credential OAuth configure (creds/N, publish.* ou AutoPipe)")
    need = int(need or (COST_PUBLISH + SCRAPE_MARGIN))
    ledger = quota_ledger(cfg, root)
    budget = _quota_budget(cfg)
    best = None
    for s in sets:
        used = _project_used(ledger, s["label"])
        if used + need <= budget and (best is None or used < _project_used(ledger, best["label"])):
            best = s
    if best is None:
        C.log("[quota] %d projet(s) epuise(s) pour le %s (budget %d, besoin %d)"
              % (len(sets), ledger.get("day"), budget, need))
        return None
    _ACTIVE_PROJECT.clear()
    _ACTIVE_PROJECT.update({
        "label": best["label"],
        "client_secrets": str(best["client_secrets"]),
        "token": str(best["token"]),
    })
    C.log("[quota] projet %s selectionne (%d/%d unites aujourd'hui, besoin %d)"
          % (best["label"], _project_used(ledger, best["label"]), budget, need))
    return best["label"]


def active_project():
    """Label du projet selectionne pour ce process (ou None)."""
    return _ACTIVE_PROJECT.get("label")


def record_units(cfg=None, root=None, label=None, units=0):
    """Debite `units` du projet `label` (ou du projet actif) dans le ledger."""
    import vf_config
    cfg = cfg or vf_config.load_config()
    label = label or _ACTIVE_PROJECT.get("label")
    if not label or units <= 0:
        return None
    ledger = quota_ledger(cfg, root)
    pr = ledger["projects"].setdefault(label, {"used": 0})
    pr["used"] = int(pr.get("used") or 0) + int(units)
    pr["updated_at"] = _utcnow().isoformat()
    _quota_save(cfg, root, ledger)
    C.log("[quota] projet %s +%d unites (total %d aujourd'hui)"
          % (label, units, pr["used"]))
    return pr["used"]


def record_publish(cfg=None, root=None):
    """Debite une publication complete du projet actif (apres upload OK)."""
    return record_units(cfg, root, units=COST_PUBLISH)


def daily_capacity(cfg=None, root=None):
    """Combien de publications TOUS les projets peuvent encore financer."""
    import vf_config
    cfg = cfg or vf_config.load_config()
    root = Path(root) if root else vf_config.ROOT
    need = COST_PUBLISH
    budget = _quota_budget(cfg)
    ledger = quota_ledger(cfg, root)
    cap = 0
    for s in list_credential_sets(cfg, root):
        used = _project_used(ledger, s["label"])
        if used + need <= budget:
            cap += (budget - used) // need
    return int(cap)


# ------------------------------------------------------------- channel info

def channel_identity(cfg=None, root=None):
    """snippet.title / customUrl / country of MY channel (the bot's own YouTube)."""
    yt = get_service(cfg, root=root)
    resp = yt.channels().list(part="snippet,brandingSettings", mine=True).execute()
    items = resp.get("items") or []
    if not items:
        raise RuntimeError("no channel for this OAuth token")
    sn = items[0].get("snippet", {})
    br = (items[0].get("brandingSettings") or {}).get("channel", {})
    return {"title": sn.get("title"), "handle": sn.get("customUrl") or "",
            "country": br.get("country") or "", "source": "youtube_api"}


def ensure_channel_country(cfg=None, country="US"):
    """Align brandingSettings.channel.country (US localization, idempotent)."""
    from googleapiclient.errors import HttpError
    cfg = cfg or None
    yt = get_service(cfg)
    resp = None
    for attempt in range(3):
        try:
            resp = yt.channels().list(part="brandingSettings", mine=True).execute()
            break
        except HttpError as exc:
            if (getattr(exc.resp, "status", 0) or 0) >= 500 and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            raise
    items = resp.get("items") or []
    if not items:
        return None
    channel = dict((items[0].get("brandingSettings") or {}).get("channel") or {})
    previous = channel.get("country")
    if previous == country:
        C.log("[upload] channel country already '%s'" % country)
        return {"country": country, "changed": False, "previous": previous}
    channel["country"] = country
    for attempt in range(3):
        try:
            yt.channels().update(part="brandingSettings",
                                 body={"brandingSettings": {"channel": channel}}).execute()
            break
        except HttpError as exc:
            if (getattr(exc.resp, "status", 0) or 0) >= 500 and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            raise
    C.log("[upload] channel country: %s -> '%s'" % (previous, country))
    return {"country": country, "changed": True, "previous": previous}


def todays_upload_count(cfg=None):
    """Count MY public+private uploads published today (UTC) - double-run guard."""
    try:
        yt = get_service(cfg)
        ch = yt.channels().list(part="contentDetails", mine=True).execute()
        items = ch.get("items") or []
        if not items:
            return 0
        uploads_pl = (items[0].get("contentDetails", {})
                      .get("relatedPlaylists", {}).get("uploads"))
        if not uploads_pl:
            return 0
        today = _utcnow().date().isoformat()
        n, page = 0, None
        while True:
            kw = {"part": "snippet", "playlistId": uploads_pl, "maxResults": 50}
            if page:
                kw["pageToken"] = page
            resp = yt.playlistItems().list(**kw).execute()
            for it in resp.get("items", []):
                sn = it.get("snippet", {})
                if str(sn.get("videoOwnerChannelTitle", "")).lower() in ("private video", "deleted video"):
                    continue
                desc = json.dumps(sn.get("description", ""))
                # publishedAt is in the item snippet of the video reference
                published = sn.get("publishedAt") or ""
                if published[:10] == today:
                    n += 1
            page = resp.get("nextPageToken")
            if not page or n > 50:
                break
        return n
    except Exception as exc:  # noqa: BLE001
        C.log("[upload] daily-count probe failed (%s) - continuing" % exc)
        return -1  # unknown: fail-open but logged


# ----------------------------------------------------------------- upload

def status_payload(cfg, privacy=None, publish_at=None):
    privacy = privacy or cfg["publish"].get("privacy", "public")
    if publish_at:
        # Scheduled publishing: YouTube flips it automatically at publish_at.
        privacy = "private"
    elif cfg["publish"].get("force_public", True) and privacy != "public":
        C.log("[upload] force_public: %r refused -> PUBLIC direct" % privacy)
        privacy = "public"
    payload = {
        "privacyStatus": privacy,
        "selfDeclaredMadeForKids": bool(cfg["publish"].get("made_for_kids", False)),
    }
    if publish_at:
        payload["publishAt"] = publish_at
    return payload


def upload_video(video_path, title, description, tags=None, cfg=None,
                 privacy=None, publish_at=None, pinned_comment=None,
                 caption_srt=None, root=None, thumbnail_path=None):
    """Resumable upload. Returns the YouTube video ID.

    publish_at: RFC3339 UTC instant -> video goes private and YouTube makes it
    public AT that exact instant (guaranteed hour, machine can be offline).
    """
    import vf_config
    cfg = cfg or vf_config.load_config()
    check_exit_country(cfg, root=root)
    # Rotation quota : si aucun projet n'est pose pour CE process (scheduler
    # direct, bot.publish_now), le choisir ICI - sinon get_service tombe sur
    # les creds racine, record_publish n'a aucun label a debiter et le ledger
    # n'est jamais mis a jour (rotation inerte, meme token a chaque heure).
    if not _ACTIVE_PROJECT.get("token"):
        if select_project(cfg, root) is None:
            raise RuntimeError(
                "quota API epuise sur tous les projets (ledger) - "
                "publication annulee pour eviter quotaExceeded")
    yt = get_service(cfg, root=root)
    tags = fit_tags(tags)
    lang = str(cfg["publish"].get("metadata_language") or "en-US")
    body = {
        "snippet": {
            "title": str(title)[:100],
            "description": _truncate_bytes(description),
            "tags": tags,
            "categoryId": str(cfg["publish"].get("category_id", "24")),
            "defaultLanguage": lang,
            "defaultAudioLanguage": lang,
        },
        "status": status_payload(cfg, privacy, publish_at),
    }
    from googleapiclient.http import MediaFileUpload
    media = MediaFileUpload(str(video_path), mimetype="video/mp4",
                            chunksize=1024 * 1024, resumable=True)
    request = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:
        status, response = request.next_chunk(num_retries=10)
        if status:
            C.log("[upload] %.0f%%" % (status.progress() * 100))
    video_id = response.get("id")
    C.log("[upload] uploaded: https://youtu.be/%s (privacy=%s%s)"
          % (video_id, response.get("status", {}).get("privacyStatus"),
             ", publishAt=%s" % publish_at if publish_at else ""))
    if cfg["publish"].get("enforce_channel_country", True):
        try:
            ensure_channel_country(cfg, str(cfg["network"].get("geo_expected_country", "US")))
        except Exception as exc:  # noqa: BLE001
            C.log("[upload] channel country not applied (%s)" % exc)
    if caption_srt and Path(caption_srt).exists():
        upload_captions(yt, video_id, caption_srt, cfg)
    if thumbnail_path and Path(thumbnail_path).exists():
        set_thumbnail(yt, video_id, thumbnail_path)
    playlist = str(cfg["publish"].get("playlist_title") or "").strip()
    if playlist:
        add_to_playlist(yt, video_id, playlist)
    if pinned_comment and cfg["publish"].get("auto_comment", True):
        post_pinned_comment(yt, video_id, pinned_comment)
    # comptabilite quota : debiter une publication du projet actif
    try:
        record_publish(cfg, root)
    except Exception as exc:  # noqa: BLE001
        C.log("[quota] mise a jour du ledger echouee (%s)" % exc)
    return video_id


def set_thumbnail(yt, video_id, thumb_path):
    """Custom thumbnail (thumbnails.set, ~50 quota units - inside COST_PUBLISH).

    Shorts feed/search use the chosen frame; a hook-headline frame beats the
    default mid-frame pick. Best-effort: never blocks the publication.
    """
    try:
        from googleapiclient.http import MediaFileUpload
        media = MediaFileUpload(str(thumb_path), mimetype="image/png")
        yt.thumbnails().set(videoId=video_id, media_body=media).execute()
        C.log("[upload] thumbnail set (%s)" % Path(thumb_path).name)
        return True
    except Exception as exc:  # noqa: BLE001
        C.log("[upload] thumbnail not set (%s)" % exc)
        return False


def upload_captions(yt, video_id, srt_path, cfg=None):
    try:
        from googleapiclient.http import MediaFileUpload
        lang = str((cfg or {}).get("publish", {}).get("metadata_language") or "en-US")
        media = MediaFileUpload(str(srt_path), mimetype="application/x-subrip")
        yt.captions().insert(
            part="snippet",
            body={"snippet": {"videoId": video_id, "language": lang.split("-")[0],
                              "name": lang.upper()}},
            media_body=media).execute()
        C.log("[upload] captions uploaded (%s)" % Path(srt_path).name)
        return True
    except Exception as exc:  # noqa: BLE001
        C.log("[upload] captions not uploaded (%s)" % exc)
        return False


def add_to_playlist(yt, video_id, playlist_title, cfg=None):
    try:
        resp = yt.playlists().list(part="snippet", mine=True, maxResults=50).execute()
        plid = None
        for item in resp.get("items") or []:
            if str(item.get("snippet", {}).get("title")) == playlist_title:
                plid = item.get("id")
                break
        if not plid:
            # v5.1-viralite : CREER la playlist automatiquement quand elle
            # manque (le temps de session / la lecture en chaine est un
            # signal algorithmique majeur ; une etape manuelle Studio n'a
            # jamais lieu dans la CI -> la playlist restait desactivee).
            created = yt.playlists().insert(
                part="snippet,status",
                body={"snippet": {"title": playlist_title,
                                  "description": "Every iconic movie "
                                                 "scene, in one place."},
                      "status": {"privacyStatus": "public"}}).execute()
            plid = created.get("id")
            C.log("[upload] playlist %r created (%s)" % (playlist_title, plid))
        yt.playlistItems().insert(
            part="snippet",
            body={"snippet": {"playlistId": plid,
                              "resourceId": {"kind": "youtube#video", "videoId": video_id}}}).execute()
        C.log("[upload] added to playlist '%s'" % playlist_title)
        return plid
    except Exception as exc:  # noqa: BLE001
        C.log("[upload] playlist add failed (%s)" % exc)
        return None


def post_pinned_comment(yt, video_id, text, cfg=None):
    try:
        body = {"snippet": {"videoId": video_id,
                            "topLevelComment": {"snippet": {
                                "videoId": video_id,
                                "textOriginal": str(text)[:9000]}}}}
        resp = yt.commentThreads().insert(part="snippet", body=body).execute()
        C.log("[upload] pinned comment posted: %s" % resp.get("id"))
        return resp.get("id")
    except Exception as exc:  # noqa: BLE001
        C.log("[upload] comment not posted (%s)" % exc)
        return None


def flip_public(video_id, cfg=None):
    """Make a private scheduled video PUBLIC right now (window exact time)."""
    from googleapiclient.errors import HttpError
    yt = get_service(cfg)
    for attempt in range(3):
        try:
            yt.videos().update(
                part="status",
                body={"id": video_id, "status": {"privacyStatus": "public",
                                                 "selfDeclaredMadeForKids": False}}).execute()
            C.log("[upload] FLIPPED PUBLIC: https://youtu.be/%s" % video_id)
            return True
        except HttpError as exc:
            if (getattr(exc.resp, "status", 0) or 0) >= 500 and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            raise
    return False


def verify_public(video_id, cfg=None, attempts=3, wait_s=20):
    """Confirm privacyStatus == public (retry: YouTube propagation lag)."""
    yt = get_service(cfg)
    for i in range(attempts):
        try:
            resp = yt.videos().list(part="status", id=video_id).execute()
            st = ((resp.get("items") or [{}])[0].get("status") or {})
            ps = st.get("privacyStatus")
            if ps == "public":
                C.log("[upload] verified PUBLIC: https://youtu.be/%s" % video_id)
                return True
            C.log("[upload] verify: privacyStatus=%r (attempt %d/%s)"
                  % (ps, i + 1, attempts))
        except Exception as exc:  # noqa: BLE001
            C.log("[upload] verify error (%s)" % exc)
        time.sleep(wait_s)
    return False


def default_comment_text(cfg, channel_name):
    tpl = str(cfg["publish"].get("comment_template") or "").strip()
    if tpl:
        try:
            return tpl.format(channel=channel_name)
        except Exception:  # noqa: BLE001
            return tpl
    return ("What fact surprised you the most? Drop it below \U0001F447 "
            "and follow %s to learn something new every day!"
            % (channel_name or "the channel"))
