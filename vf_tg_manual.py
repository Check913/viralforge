# -*- coding: utf-8 -*-
"""ViralForge - filet de secours : publication MANUELLE assistee via Telegram.

Quand le pipeline produit une video mais que l'upload YouTube echoue
(quota API, erreur d'API, reseau, bascule ratee...), ce module envoie a
l'exploitant, via le bot Telegram de secours (@Youtube555000_bot) :
  1. la VIDEO elle-meme (sendVideo, limite API Bot = 50 Mo) ;
  2. la MINIATURE (sendPhoto) si disponible ;
  3. un message metadata COMPLET pour publier a la main dans
     YouTube Studio : titre, description integrale, tags, categorie
     (27 = Education), made_for_kids = NON, source (credit obligatoire),
     heure de publication prevue, et l'ID YouTube si la video est deja
     sur la chaine en prive (dans ce cas : simple bascule en public).
Cas d'usage CLI (dans CI ou en local) :
    python vf_tg_manual.py            # paquet de la derniere video produite
    python vf_tg_manual.py --alert    # simple alerte texte d'echec
Secrets/env attendus : VF_TG_TOKEN (token du bot), VF_TG_CHAT (chat_id).
Ce module n'ecrit JAMAIS les secrets dans les logs et echoue doucement
(exit 0) pour ne jamais empirer un job deja rouge.
"""
import io
import json
import os
import sys
import traceback
import urllib.error
import urllib.request
import uuid
from pathlib import Path

TG_API = "https://api.telegram.org/bot{token}/{method}"
MAX_UPLOAD_BYTES = 49 * 1024 * 1024   # marge sous la limite 50 Mo de l'API Bot
MSG_LIMIT = 3900                      # marge sous la limite 4096 de Telegram
CATEGORY_EDUCATION = "27"


def _call(token, method, fields=None, file_field=None, file_path=None,
          timeout=300):
    """POST multipart a l'API Bot Telegram. Retourne (ok: bool, reponse: dict)."""
    url = TG_API.format(token=token, method=method)
    boundary = uuid.uuid4().hex
    body = io.BytesIO()

    def part(name, value):
        body.write(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n"
                    % (boundary, name)).encode("utf-8"))
        body.write(str(value).encode("utf-8"))
        body.write(b"\r\n")

    for k, v in (fields or {}).items():
        if v is not None:
            part(k, v)
    if file_field and file_path:
        body.write(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; "
                    "filename=\"%s\"\r\nContent-Type: application/octet-stream"
                    "\r\n\r\n" % (boundary, file_field, Path(file_path).name)
                    ).encode("utf-8"))
        with open(file_path, "rb") as fh:
            body.write(fh.read())
        body.write(b"\r\n")
    body.write(("--%s--\r\n" % boundary).encode("utf-8"))

    req = urllib.request.Request(
        url, data=body.getvalue(),
        headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return True, json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        try:
            return False, json.loads(exc.read().decode("utf-8", "replace"))
        except Exception:
            return False, {"description": "HTTP %s" % exc.code}
    except Exception as exc:
        return False, {"description": repr(exc)[:300]}


def _send_text(token, chat, text):
    """Envoie un texte (split > limite). Retourne le nombre de messages envoyes."""
    sent = 0
    chunks = [text[i:i + MSG_LIMIT] for i in range(0, len(text), MSG_LIMIT)] \
        if text else []
    for chunk in chunks:
        ok, _ = _call(token, "sendMessage",
                      fields={"chat_id": chat, "text": chunk,
                              "disable_web_page_preview": "false"})
        if ok:
            sent += 1
    return sent


def _fmt_metadata(meta, note):
    """Construit le message metadata complet pour publication manuelle."""
    title = (meta.get("title") or "(sans titre)").strip()
    desc = (meta.get("description") or "").strip()
    tags = [str(t).strip() for t in (meta.get("tags") or []) if str(t).strip()]
    source = (meta.get("source_url") or "").strip()
    pub_at = (meta.get("publish_at") or "").strip()
    yid = (meta.get("youtube_id") or "").strip()
    comment = (meta.get("comment") or "").strip()

    lines = ["== PUBLICATION MANUELLE =="]
    if note:
        lines.append(note)
    if yid:
        lines.append("Video DEJA sur la chaine en PRIVE (id %s) : ouvre "
                     "YouTube Studio -> Content -> cette video -> Visibilite "
                     "-> PUBLIC. Pas besoin de re-uploader." % yid)
    else:
        lines.append("La video est en piece jointe ci-dessus : upload-la "
                     "dans YouTube Studio (Create -> Upload shorts).")
    lines += ["", "TITRE :", title]
    if pub_at:
        lines += ["", "PUBLICATION SOUHAITEE : %s (ou des que possible)" % pub_at]
    lines += ["", "DESCRIPTION :", desc or "(vide)"]
    if tags:
        lines += ["", "TAGS (%d) :" % len(tags), ", ".join(tags)]
    lines += ["", "CATEGORIE : %s (Education)" % CATEGORY_EDUCATION,
              "MADE FOR KIDS : NON", "VISIBILITE : PUBLIC"]
    if source:
        lines += ["", "CREDIT SOURCE (obligatoire) : %s" % source]
    if comment:
        lines += ["", "COMMENTAIRE EPAULE A POSTER :", comment]
    return "\n".join(lines)


def target_chat():
    """Chat destinataire : override explicite (input chat_id du poller)
    sinon secret VF_TG_CHAT."""
    return (os.environ.get("TG_CHAT_OVERRIDE", "").strip()
            or os.environ.get("VF_TG_CHAT", "").strip())


def send_manual_package(video_path, meta, token=None, chat=None):
    """Envoie video + miniature + metadata. Retourne un dict de rapport."""
    token = token or os.environ.get("VF_TG_TOKEN", "")
    chat = chat or target_chat()
    if not token or not chat:
        return {"ok": False, "reason": "VF_TG_TOKEN/VF_TG_CHAT absents"}

    report = {"video_sent": False, "thumbnail_sent": False, "metadata_sent": 0}
    video = Path(video_path) if video_path else None
    if video and video.exists() and video.stat().st_size > 0:
        if video.stat().st_size <= MAX_UPLOAD_BYTES:
            fields = {"chat_id": chat, "supports_streaming": "true",
                      "caption": (meta.get("title") or "")[:900]}
            ok, resp = _call(token, "sendVideo", fields=fields,
                             file_field="video", file_path=str(video))
            report["video_sent"] = ok
            if not ok:
                report["video_error"] = str(resp.get("description", ""))[:200]
        else:
            report["video_error"] = ("fichier %.1f Mo > limite 50 Mo de "
                                     "l'API Bot (non envoye)"
                                     % (video.stat().st_size / 1e6))
    elif video:
        report["video_error"] = "fichier introuvable : %s" % video

    thumb = (meta.get("thumbnail") or "").strip()
    if thumb and Path(thumb).exists():
        ok, _ = _call(token, "sendPhoto",
                      fields={"chat_id": chat, "caption": "Miniature"},
                      file_field="photo", file_path=thumb)
        report["thumbnail_sent"] = ok

    srt = (meta.get("caption_srt") or "").strip()
    if srt:
        sp = Path(srt)
        if sp.exists() and sp.stat().st_size < 4_000_000:
            ok, _ = _call(token, "sendDocument",
                          fields={"chat_id": chat, "caption": "Sous-titres SRT"},
                          file_field="document", file_path=str(sp))
            report["srt_sent"] = ok

    note = report.get("video_error") or ""
    report["metadata_sent"] = _send_text(
        token, chat, _fmt_metadata(meta, note))
    report["ok"] = report["metadata_sent"] > 0
    return report


def send_failure_alert(subject, detail, token=None, chat=None):
    """Alerte texte simple (sans video)."""
    token = token or os.environ.get("VF_TG_TOKEN", "")
    chat = chat or target_chat()
    if not token or not chat:
        return {"ok": False, "reason": "VF_TG_TOKEN/VF_TG_CHAT absents"}
    n = _send_text(token, chat, "ALERTE ViralForge : %s\n\n%s" % (subject,
                                                                  detail))
    return {"ok": n > 0, "messages": n}


def fallback_from_state(root=None, ignore_pending=False, note=""):
    """Paquet de publication manuelle de la DERNIERE video produite.
    Sources : data/pending_publish.json (contrat, prioritaire) sinon
    data/last_production.json (dernier produit). Video retrouvee via le
    chemin du contrat, sinon la plus recente de output/**/final_short.mp4.
    ignore_pending=True : utilise UNIQUEMENT la derniere production
    (mode /generate : un contrat de publication en cours ne doit PAS
    polluer les metadata de la video generee sur demande)."""
    root = Path(root) if root else Path(__file__).resolve().parent
    data_dir = root / "data"
    pending = {}
    produced = {}
    for name, store in (("pending_publish.json", pending),
                        ("last_production.json", produced)):
        if ignore_pending and name != "last_production.json":
            continue
        try:
            store.update(json.loads(
                (data_dir / name).read_text(encoding="utf-8")))
        except Exception:
            pass

    meta = dict(produced)
    meta.update({k: v for k, v in pending.items() if v})
    if not meta.get("title") and not meta.get("video_path"):
        return {"ok": False, "reason": "aucune video produite dans l'etat"}

    video = meta.get("video_path") or ""
    if not video or not Path(video).exists():
        cands = sorted((root / "output").glob("**/final*.mp4"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        video = str(cands[0]) if cands else ""
    if not video or not Path(video).exists():
        # Video absente du runner : on envoie quand meme les metadata pour
        # que l'exploitant sache ce qui devait etre publie et quand.
        n = _send_text(os.environ.get("VF_TG_TOKEN", ""),
                       target_chat(),
                       _fmt_metadata(meta, note or ("NOTE : fichier video "
                                          "introuvable sur ce runner (job "
                                          "mort avant production).")))
        return {"ok": n > 0, "video_sent": False,
                "reason": "video introuvable, metadata seule envoyee"}

    rep = send_manual_package(video, meta)
    rep["video_path"] = video
    return rep


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    if "--notify" in argv:  # message d'information simple (non bloquant)
        i = argv.index("--notify")
        txt = argv[i + 1] if i + 1 < len(argv) else "notification"
        n = _send_text(os.environ.get("VF_TG_TOKEN", ""), target_chat(), txt)
        print(json.dumps({"ok": n > 0, "messages": n}))
        sys.exit(0)
    alert = "--alert" in argv
    subject = "cycle echoue"
    if alert and len(argv) > 1:
        subject = argv[argv.index("--alert") + 1]
    note = ""
    if "--note" in argv:
        i = argv.index("--note")
        if i + 1 < len(argv):
            note = argv[i + 1]
    strict = "--produced-only" in argv  # mode /generate : echec = run ROUGE
    try:
        if alert:
            rep = send_failure_alert(subject, "Voir les logs GitHub Actions "
                                              "du depot viralforge.")
        elif strict:
            # Mode /generate : uniquement la DERNIERE production, sans le
            # contrat de publication en cours (aucun melange de metadata).
            rep = fallback_from_state(ignore_pending=True, note=note)
        else:
            rep = fallback_from_state(note=note)
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    except Exception:
        print("fallback Telegram en echec (non bloquant):\n"
              + traceback.format_exc())
        rep = {"ok": False}
    if strict and not rep.get("video_sent"):
        # INCIDENT novembre : sortie toujours 0 = run vert sans video.
        # Desormais : video non envoyee -> exit 1 -> l'etape Alerte previent
        # l'exploitant sur Telegram. Le run doit reflechir la realite.
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
