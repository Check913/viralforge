#!/usr/bin/env python3
"""One-shot channel branding setup for ViralForge (designed to run in CI).

Applies the new brand directly to the YouTube channel the bot publishes to:

  1. Resolves the bot's OAuth credentials (same resolution as vf_upload).
  2. Identifies the channel (channels.list mine=True).
  3. Checks handle availability (channels.list forHandle) when --handle given.
  4. Uploads --banner via channelBanners.insert -> bannerExternalUrl.
  5. channels.update(part=brandingSettings): new title, description,
     keywords, country=US and banner, MERGED with the existing
     brandingSettings (unsubscribedTrailer etc. are preserved).
  6. Re-reads the channel to VERIFY exactly what YouTube stored.
  7. Rewrites data/channel_identity.json so the watermark uses the new name.

Required scopes: youtube.force-ssl (channels.update) and
youtube.upload / youtube.force-ssl (channelBanners.insert) - these are
already the bot's SCOPES in vf_upload.py, so no re-auth is needed.
"""

import argparse
import json
import sys
import time
from pathlib import Path

import vf_config
import vf_upload

ROOT = Path(vf_config.ROOT)
IDENTITY_FILE = ROOT / "data" / "channel_identity.json"

DESC_MAX = 1000          # YouTube channel description hard limit
KEYWORDS_MAX = 500       # brandingSettings.channel.keywords hard limit


def log(msg):
    print("[setup] %s" % msg, flush=True)


def read_text(path, label, max_len):
    text = Path(path).read_text(encoding="utf-8").strip()
    if len(text) > max_len:
        log("WARNING: %s trop long (%d > %d chars), tronque" % (label, len(text), max_len))
        text = text[: max_len - 1].rstrip() + "."
    log("%s: %d chars" % (label, len(text)))
    return text


def _norm_keywords(s):
    """Normalized set-compare: YouTube stocks les keywords SANS virgules
    (tout separe par des espaces) et sans guillemets -> on compare des
    ensembles de tokens (virgules ET espaces comme separateurs)."""
    import re
    tokens = re.split(r"[,\s]+", (s or "").lower())
    return {t.strip('"') for t in tokens if t.strip('"')}


def quote_keywords(raw):
    """keywords is a comma-separated string; multi-word keywords need quotes."""
    parts = [k.strip() for k in raw.replace('"', "").split(",") if k.strip()]
    out = []
    for k in parts:
        out.append('"%s"' % k if " " in k else k)
    return ",".join(out)


def check_handle(yt, handle):
    """Return (free: True/False/None, existing_title). None = check failed."""
    h = handle.lstrip("@")
    try:
        resp = yt.channels().list(part="id,snippet", forHandle=h).execute()
        items = resp.get("items") or []
        if items:
            return False, items[0].get("snippet", {}).get("title", "")
        return True, ""
    except Exception as exc:  # noqa: BLE001
        log("handle check impossible (%r) -> statut inconnu" % exc)
        return None, ""


def probe_handles(yt, handles_raw):
    """Probe one or more comma-separated handles; log availability of each."""
    for h in [x.strip() for x in (handles_raw or "").split(",") if x.strip()]:
        free, owner = check_handle(yt, h)
        if free is True:
            log("handle @%s : LIBRE" % h.lstrip("@"))
        elif free is False:
            log("handle @%s : DEJA PRIS (%s)" % (h.lstrip("@"), owner))
        else:
            log("handle @%s : statut inconnu" % h.lstrip("@"))


def upload_banner(yt, banner_path):
    from googleapiclient.http import MediaFileUpload

    log("upload banniere %s (%d octets)..." % (banner_path, Path(banner_path).stat().st_size))
    media = MediaFileUpload(str(banner_path), mimetype="image/png", resumable=True)
    req = yt.channelBanners().insert(body={}, media_body=media)
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status:
            log("  upload %d%%" % int(status.progress() * 100))
    url = resp.get("url")
    if not url:
        raise RuntimeError("channelBanners.insert sans url: %r" % resp)
    log("banniere uploadee: %s" % url)
    return url


def main():
    ap = argparse.ArgumentParser(description="Applique le brand WONDARIUM a la chaine YouTube du bot.")
    ap.add_argument("--banner", default="assets/wondarium_banner_2560x1440.png")
    ap.add_argument("--name", default="WONDARIUM")
    ap.add_argument("--description-file", default="assets/channel_description.txt")
    ap.add_argument("--keywords-file", default="assets/channel_keywords.txt")
    ap.add_argument("--country", default="US")
    ap.add_argument("--handle", default="", help="handle a tester (ex: wondarium); vide = pas de check")
    ap.add_argument("--skip-banner", action="store_true", help="ne pas uploader la banniere")
    ap.add_argument("--handle-check-only", action="store_true")
    ap.add_argument("--check-only", action="store_true",
                    help="lire et afficher l'etat actuel, ne rien modifier")
    args = ap.parse_args()

    cfg = vf_config.load_config()
    yt = vf_upload.get_service(cfg, root=ROOT)

    me = yt.channels().list(part="id,snippet,brandingSettings", mine=True).execute()
    items = me.get("items") or []
    if not items:
        raise RuntimeError("channels.list(mine=True) vide: token sans channel rattache ?")
    ch = items[0]
    cid = ch["id"]
    sn = ch.get("snippet", {})
    log("chaine: id=%s title=%r handle=%r country=%r"
        % (cid, sn.get("title"), sn.get("customUrl"), (ch.get("brandingSettings", {}).get("channel", {}) or {}).get("country")))

    if args.check_only:
        vbr0 = (ch.get("brandingSettings") or {}).get("channel", {})
        vimg0 = (ch.get("brandingSettings") or {}).get("image", {})
        log("CHECK-ONLY snippet.title=%r" % sn.get("title"))
        log("CHECK-ONLY branding.channel.title=%r" % vbr0.get("title"))
        log("CHECK-ONLY handle=%r country=%r" % (sn.get("customUrl"), vbr0.get("country")))
        log("CHECK-ONLY desc[%d chars]=%r..." % (len(vbr0.get("description") or ""), (vbr0.get("description") or "")[:60]))
        log("CHECK-ONLY keywords=%r" % (vbr0.get("keywords") or ""))
        log("CHECK-ONLY bannerExternalUrl=%r" % vimg0.get("bannerExternalUrl"))
        if args.handle:
            probe_handles(yt, args.handle)
        return

    if args.handle:
        probe_handles(yt, args.handle)
        if args.handle_check_only:
            return

    name = args.name.strip()
    desc = read_text(args.description_file, "description", DESC_MAX)
    kw_raw = read_text(args.keywords_file, "keywords", KEYWORDS_MAX)
    kw_str = quote_keywords(kw_raw)
    log("keywords cites: %d chars" % len(kw_str))

    banner_url = None
    if not args.skip_banner and args.banner:
        if not Path(args.banner).exists():
            raise FileNotFoundError("banniere introuvable: %s" % args.banner)
        banner_url = upload_banner(yt, args.banner)

    # --- merge into existing brandingSettings -------------------------------
    br = dict(ch.get("brandingSettings") or {})
    chan = dict(br.get("channel") or {})
    old = {k: chan.get(k) for k in ("title", "description", "keywords", "country")}
    chan["title"] = name
    chan["description"] = desc
    chan["keywords"] = kw_str
    chan["country"] = args.country
    br["channel"] = chan
    if banner_url:
        br["image"] = dict(br.get("image") or {})
        br["image"]["bannerExternalUrl"] = banner_url
    body = {"id": cid, "brandingSettings": br}

    log("application: title=%r country=%s desc=%d chars keywords=%d chars banner=%s"
        % (name, args.country, len(desc), len(kw_str), bool(banner_url)))
    yt.channels().update(part="brandingSettings", body=body).execute()
    log("channels.update OK")

    # --- verify (with retries: snippet.title propagation can lag minutes) ---
    deadline = time.time() + 300
    attempt = 0
    while True:
        attempt += 1
        time.sleep(3 if attempt == 1 else 20)
        ver = yt.channels().list(part="snippet,brandingSettings", mine=True).execute()
        v = (ver.get("items") or [{}])[0]
        vsn = v.get("snippet", {})
        vbr = (v.get("brandingSettings") or {}).get("channel", {})
        vimg = (v.get("brandingSettings") or {}).get("image", {})
        ok_title = vsn.get("title") == name
        ok_desc = (vbr.get("description") or "").strip() == desc
        ok_kw = _norm_keywords(vbr.get("keywords")) == _norm_keywords(kw_str)
        ok_country = vbr.get("country") == args.country
        ok_banner = (not banner_url) or (vimg.get("bannerExternalUrl") == banner_url)
        log("VERIF t+%ds: title=%s (%r) desc=%s keywords=%s country=%s (%s) banner=%s"
            % (int(time.time() - deadline + 300), ok_title, vsn.get("title"), ok_desc,
               ok_kw, ok_country, vbr.get("country"), ok_banner))
        log("VERIF br.title=%r br.keywords=%r" % (vbr.get("title"), (vbr.get("keywords") or "")[:250]))
        log("VERIF handle live: %r" % vsn.get("customUrl"))
        if not ok_title:
            log("NOTE: le titre de chaine ne peut PAS etre modifie par l'API "
                "(API=%r) -> a changer dans YouTube Studio; la propagation "
                "vers l'API prend plusieurs semaines" % (vsn.get("title"),))
        if ok_desc and ok_kw and ok_country and ok_banner:
            break
        if time.time() > deadline:
            log("WARNING: propagation incomplete apres retries")
            break
        log("  -> nouvelle tentative de lecture (%d)..." % attempt)

    identity = {
        "title": name,
        "api_title": vsn.get("title") or sn.get("title") or "",
        "handle": vsn.get("customUrl") or sn.get("customUrl") or "",
        "country": args.country,
        "source": "channel_setup",
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "banner_url": banner_url or "",
    }
    IDENTITY_FILE.parent.mkdir(parents=True, exist_ok=True)
    IDENTITY_FILE.write_text(json.dumps(identity, ensure_ascii=False, indent=2), encoding="utf-8")
    log("cache identite reecrit: %s" % IDENTITY_FILE)

    blocking = [lbl for lbl, ok in (("description", ok_desc), ("keywords", ok_kw),
                                    ("country", ok_country), ("banner", ok_banner)) if not ok]
    if blocking:
        raise SystemExit("ECHEC VERIFICATION: champs non appliques: %s (voir VERIF ci-dessus)"
                         % ", ".join(blocking))
    if not ok_title:
        log("SUCCES PARTIEL: branding applique; TITRE a changer dans YouTube Studio "
            "(l'API ne peut pas modifier le nom de chaine)")
    log("SUCCES: chaine rebrandee %s" % name)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        log("ERREUR: %r" % exc)
        import traceback
        traceback.print_exc()
        sys.exit(1)
