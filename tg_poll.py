# -*- coding: utf-8 -*-
"""Commander Telegram de ViralForge : capte la commande /generate via
getUpdates (short-poll) et sort la decision au workflow GitHub Actions.

Fonctionnement :
  - lit l'offset persistant tg_state/tg_offset.json (commite a chaque run) ;
  - getUpdates ?offset=<offset>&timeout=0 : recupere les updates en attente ;
  - NE repond qu'au PROPRIETAIRE (VF_TG_CHAT) : les inconnus sont ignores ;
  - si une commande /generate est trouvee : accuse reception envoye a
    l'exploitant puis GITHUB_OUTPUT generate=yes -> le workflow lance le
    pipeline complet (scrape -> rendu -> package) et envoie la VIDEO par
    Telegram, SANS AUCUNE publication (pas d'upload YouTube, pas de quota
    API consomme, aucune fenetre servee) ;
  - avance l'offset sur TOUTES les updates recues (les doublons sont
    marques lus) et commit l'etat.

Ce script sort TOUJOURS 0 : un echec de polling ne doit jamais ternir le
run (le depot est public : les minutes sont gratuites).
"""
import json
import os
import sys
import urllib.request
from pathlib import Path

TG = "https://api.telegram.org/bot{t}/{m}"
STATE = Path("tg_state") / "tg_offset.json"
SUPPORTED = ("/generate",)


def api(method, payload):
    req = urllib.request.Request(
        TG.format(t=os.environ["VF_TG_TOKEN"], m=method),
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def out(key, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("%s=%s\n" % (key, value))
    print("%s=%s" % (key, value))


def load_offset():
    try:
        return int(json.loads(STATE.read_text(encoding="utf-8")).get("offset", 0))
    except Exception:
        return 0


def main():
    owner = os.environ.get("VF_TG_CHAT", "")
    offset = load_offset()
    try:
        res = api("getUpdates", {"offset": offset, "timeout": 0,
                                 "allowed_updates": ["message"]})
    except Exception as exc:
        print("getUpdates KO (non bloquant) :", repr(exc)[:200])
        out("generate", "no")
        return 0

    ups = res.get("result", [])
    if not ups:
        out("generate", "no")
        print("Aucune commande en attente (offset=%s)" % offset)
        return 0

    new_offset = ups[-1]["update_id"] + 1
    demand = None
    for upd in ups:
        msg = upd.get("message") or {}
        chat = str((msg.get("chat") or {}).get("id", ""))
        text = (msg.get("text") or "").strip().lower()
        if owner and chat != owner:
            print("update d'un chat non autorise -> ignore")
            continue
        if any(text.startswith(cmd) for cmd in SUPPORTED):
            demand = {"chat": chat,
                      "name": (msg.get("from") or {}).get("first_name", "")}

    if demand:
        try:
            api("sendMessage", {"chat_id": demand["chat"], "text":
                "🎬 Génération demandée — c'est parti !\n\n"
                "• AUCUNE publication sur la chaîne\n"
                "• La vidéo arrive ICI en direct (~15-25 min)\n"
                "• Le quota YouTube n'est PAS consommé\n\n"
                "Tu pourras la publier toi-même depuis YouTube Studio "
                "quand tu veux."})
        except Exception as exc:
            print("ack impossible (non bloquant) :", repr(exc)[:200])
        out("generate", "yes")
        out("chat_id", demand["chat"])
    else:
        out("generate", "no")

    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps({"offset": new_offset}), encoding="utf-8")
    print("offset -> %s (%d updates traites)" % (new_offset, len(ups)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
