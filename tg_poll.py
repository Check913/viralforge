# -*- coding: utf-8 -*-
"""Commander Telegram de ViralForge : capte la commande /generate et declenche
le workflow tg-generate via `gh workflow run`.

DEUX MODES :
  python tg_poll.py            mode ONE-SHOT (secours cron) : un seul
                               getUpdates timeout=0 puis sort.
  python tg_poll.py --daemon   mode DAEMON (primaire) : long-poll en boucle
                               (getUpdates timeout=45) jusqu'a la limite de
                               duree -> le bouton /generate est capture en
                               quelques SECONDES, plus aucune dependance au
                               cron GitHub (etrangle a quelques runs/jour sur
                               les depots publics).

Robustesse (lecons des incidents de novembre) :
  - accepte le message texte /generate (avec ou sans suffixe @MonBot) ET les
    callback_query des boutons inline (data commence par "generate") ;
  - VF_TG_CHAT vide -> accepte tout chat prive et renvoie le chat_id dans
    l'acuse (l'exploitant peut ainsi fixer le secret) ;
  - un update du proprietaire NON reconnu est LOGGE en clair (type + texte)
    mais JAMAIS avale silencieusement : l'offset n'avance que apres traitement;
  - l'offset est commite dans tg_state/tg_offset.json IMMEDIATEMENT apres
    capture (avant le dispatch) -> un daemon tue ne peut pas re-generer 2x ;
  - erreur 409 (deux pollers simultanes pendant la releve) -> backoff et
    retry, jamais d'abandon ;
  - abort du daemon : `gh workflow run tg-poller.yml` relance le daemon SUIVANT
    AVANT de sortir (relai chaine) -> couverture continue 24/7 ;
  - diagnostic au demarrage : getMe, getMyCommands, getChatMenuButton (le type
    du bouton-menu est logge : un bouton web_app serait visible aussitot).

Ce script sort 0 en mode one-shot (un echec de polling ne doit jamais ternir
le run) ; en mode daemon il sort non-zero si le relai suivant n'a pas pu etre
lance (le cron de veille reprendra).
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

TG = "https://api.telegram.org/bot{t}/{m}"
STATE = Path("tg_state") / "tg_offset.json"
SUPPORTED = ("/generate",)
# le daemon s'arrete a cette echeance (le workflow tg-poller.yml accorde
# 330 min de timeout pour 270 min d'echeance -> marge de releve confortable)
DAEMON_DEADLINE_MIN = float(os.environ.get("VF_POLL_DEADLINE_MIN", "270"))
POLL_TIMEOUT_S = 45


def api(method, payload, timeout=60):
    req = urllib.request.Request(
        TG.format(t=os.environ["VF_TG_TOKEN"], m=method),
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return True, json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        try:
            return False, json.loads(exc.read().decode("utf-8", "replace"))
        except Exception:
            return False, {"description": "HTTP %s" % exc.code,
                           "error_code": exc.code}
    except Exception as exc:
        return False, {"description": repr(exc)[:300], "error_code": None}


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


def save_offset(new_offset):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps({"offset": new_offset}), encoding="utf-8")


def git_commit_state(label="tg offset"):
    """Commite tg_state/ immediatement (anti double-generation si le daemon
    est tue avant le flush final du job). Echoue doucement hors CI."""
    import subprocess
    if not os.environ.get("GITHUB_WORKSPACE"):
        return  # hors CI : le fichier local suffit
    try:
        subprocess.run(["git", "config", "user.name", "viralforge-bot"],
                       capture_output=True, timeout=30)
        subprocess.run(["git", "config", "user.email",
                        "41898282+github-actions[bot]@users.noreply.github.com"],
                       capture_output=True, timeout=30)
        subprocess.run(["git", "add", "-f", "tg_state"],
                       capture_output=True, timeout=30)
        diff = subprocess.run(["git", "diff", "--cached", "--quiet"],
                              capture_output=True, timeout=30)
        if diff.returncode == 0:
            return  # rien a commiter
        subprocess.run(["git", "commit", "-m", "%s (daemon)" % label],
                       capture_output=True, timeout=60)
        for attempt in (1, 2, 3):
            pull = subprocess.run(
                ["git", "pull", "--rebase", "--autostash",
                 "-X", "theirs", "origin", "main"],
                capture_output=True, timeout=120)
            push = subprocess.run(
                ["git", "push", "origin", "HEAD:main"],
                capture_output=True, timeout=120)
            if pull.returncode == 0 and push.returncode == 0:
                print("offset commite+push (daemon)")
                return
            print("push offset daemon KO essai %d/3" % attempt)
            time.sleep(attempt * 5)
    except Exception as exc:
        print("commit offset daemon ignore : %s" % repr(exc)[:120])


def owner_chat():
    """Chat autorise (secret VF_TG_CHAT, sans espaces). Vide = non configure."""
    return os.environ.get("VF_TG_CHAT", "").strip()


def chat_of(msg):
    return str((msg.get("chat") or {}).get("id", ""))


def is_owner(chat_id):
    """Le proprietaire est celui configure ; si le secret est vide, tout chat
    PRIVE est accepte (fallback : le bot token est secret, le canal aussi)."""
    owner = owner_chat()
    if owner:
        return chat_id == owner
    return True  # VF_TG_CHAT non configure -> accepte (chat_id sera logge/renvoye)


def normalize_text(text):
    """'  /Generate@MonBot bonjour' -> ('/generate', '@monbot...')."""
    t = (text or "").strip().lower()
    for cmd in SUPPORTED:
        if t == cmd or t.startswith(cmd + " ") or t.startswith(cmd + "@"):
            rest = t[len(cmd):].strip()
            return cmd, rest
    return None, t


def extract_generate(upd):
    """Retourne (chat_id, kind, detail) si l'update porte une commande
    /generate du proprietaire, sinon (None, kind, detail)."""
    if upd.get("message"):
        msg = upd["message"]
        chat = chat_of(msg)
        text = (msg.get("text") or "").strip()
        cmd, _rest = normalize_text(text)
        if cmd:
            return (chat if is_owner(chat) else None), "message", text[:80]
        return None, "message", text[:80]
    if upd.get("callback_query"):
        cq = upd["callback_query"]
        data = (cq.get("data") or "").strip().lower()
        msg = cq.get("message") or {}
        chat = chat_of(msg)
        if data.startswith("generate"):
            return (chat if is_owner(chat) else None), "callback", data[:80]
        return None, "callback", data[:80]
    return None, "other", json.dumps(upd, ensure_ascii=False)[:80]


def ack(chat_id, kind):
    """Accuse de reception + reponse au callback le cas echeant."""
    owner = owner_chat()
    extra = ""
    if not owner:
        extra = ("\n\nNOTE TECHNIQUE : le secret VF_TG_CHAT n'est pas configure."
                 "\nCe chat fonctionne mais PEPINNE-le : ajoute le secret "
                 "VF_TG_CHAT=%s sur le depot." % chat_id)
    ok, resp = api("sendMessage", {"chat_id": chat_id, "text":
        "🎬 Génération demandée — c'est parti !\n\n"
        "• AUCUNE publication sur la chaîne\n"
        "• La vidéo arrive ICI en direct (~25-55 min)\n"
        "• Le quota YouTube n'est PAS consommé\n\n"
        "Si la génération échoue, tu recevras une alerte explicite ici." + extra})
    if not ok:
        print("ack impossible (non bloquant) :", str(resp)[:200])
    if kind == "callback":
        api("answerCallbackQuery", {"callback_query_id":
            _last_callback_id.get("id", "")})


_last_callback_id = {}


def dispatch_generate(chat_id):
    """Declenche tg-generate avec le chat demandeur. Retourne (ok, detail)."""
    import subprocess
    cmd = ["gh", "workflow", "run", "tg-generate.yml", "--ref", "main",
           "-f", "chat_id=%s" % chat_id]
    env = dict(os.environ)
    env.setdefault("GH_TOKEN", env.get("GITHUB_TOKEN", ""))
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                              env=env)
        if proc.returncode == 0:
            return True, "dispatch ok"
        return False, ("dispatch KO rc=%s %s %s"
                       % (proc.returncode, proc.stderr[-200:], proc.stdout[-200:]))
    except Exception as exc:
        return False, repr(exc)[:250]


def diagnostics():
    """Logge identite du bot + type du bouton-menu + commandes (sans secret)."""
    for name, payload in (("getMe", {}),
                          ("getMyCommands", {}),
                          ("getChatMenuButton", {})):
        ok, resp = api(name, payload)
        if ok:
            print("[diag] %s -> %s" % (name, json.dumps(resp.get("result", {}),
                                                        ensure_ascii=False)[:300]))
        else:
            print("[diag] %s KO : %s" % (name, str(resp)[:150]))


def process(updates, offset):
    """Traite un lot d'updates. Retourne le nouvel offset (persiste ici)."""
    new_offset = updates[-1]["update_id"] + 1 if updates else offset
    demand = None
    for upd in updates:
        chat, kind, detail = extract_generate(upd)
        uid = upd.get("update_id")
        if chat and kind in ("message", "callback"):
            print("COMMANDE CAPTEE (update %s, %s) chat=%s : %s"
                  % (uid, kind, chat, detail))
            demand = {"chat": chat, "kind": kind, "uid": uid}
            _last_callback_id["id"] = (upd.get("callback_query") or {}).get("id", "")
        elif chat is None and kind in ("message", "callback") and detail:
            msg_chat = chat_of(upd.get("message") or
                               (upd.get("callback_query") or {}).get("message") or {})
            print("update ignore (update %s, %s, chat=%s) : %s"
                  % (uid, kind, msg_chat or "?", detail))
        # autres types (my_chat_member...) : marques lus sans bruit

    if demand:
        ack(demand["chat"], demand["kind"])
        # OFFSET D'ABORD : si le daemon meurt pendant le dispatch, la commande
        # est deja marquee lue -> pas de generation en double.
        save_offset(new_offset)
        git_commit_state()  # AVANT le dispatch : jamais de generation en double
        print("offset -> %s (commite avant dispatch)" % new_offset)
        ok, detail = dispatch_generate(demand["chat"])
        print("dispatch tg-generate : %s" % detail)
        if not ok:
            # lancement impossible -> alerte explicite (le pipeline ne partira
            # PAS : l'exploitant doit le savoir tout de suite)
            api("sendMessage", {"chat_id": demand["chat"], "text":
                "⚠️ Commande /generate captée mais le lancement du workflow a "
                "ÉCHOUÉ :\n" + detail + "\n\nRelance le bouton dans quelques "
                "minutes (le relai repartira seul) ou lance tg-generate à la "
                "main depuis l'onglet Actions."})
        out("generate", "yes")
        out("chat_id", demand["chat"])
        out("dispatched", "yes" if ok else "no")
    else:
        if updates:
            save_offset(new_offset)
            print("offset -> %s (%d updates traites, aucune commande)"
                  % (new_offset, len(updates)))
        out("generate", "no")
    return new_offset


def poll_once(offset):
    """Un getUpdates. Gere 409 (releve de pollers) -> (offset, updates, busy)."""
    ok, res = api("getUpdates", {"offset": offset, "timeout": 0})
    if not ok:
        code = res.get("error_code")
        print("getUpdates KO (%s) : %s" % (code, str(res.get("description", ""))[:150]))
        return offset, [], code == 409
    return offset, res.get("result", []), False


def one_shot():
    owner = owner_chat()
    offset = load_offset()
    print("mode ONE-SHOT (owner=%s, offset=%s)" % (owner or "(non configure)",
                                                   offset))
    new_offset, ups, busy = poll_once(offset)
    if busy:
        print("409 : un daemon est deja en ecoute -> one-shot neutre, sort 0")
        out("generate", "no")
        return 0
    process(ups, new_offset)
    return 0


def daemon():
    deadline = time.time() + DAEMON_DEADLINE_MIN * 60.0
    print("mode DAEMON : long-poll %ss en boucle, echeance dans %.0f min"
          % (POLL_TIMEOUT_S, DAEMON_DEADLINE_MIN))
    diagnostics()
    offset = load_offset()
    print("offset de depart : %s (owner=%s)"
          % (offset, owner_chat() or "(non configure)"))
    busy_since = None
    while time.time() < deadline:
        ok, res = api("getUpdates", {"offset": offset, "timeout": POLL_TIMEOUT_S})
        if not ok:
            code = res.get("error_code")
            if code == 409:
                # releve : un autre poller tient la connexion -> attendre
                if busy_since is None:
                    busy_since = time.time()
                if time.time() - busy_since > 600:
                    print("409 depuis >10 min : j'abandonne la releve (le "
                          "cron de veille reprendra)")
                    return 1
                time.sleep(10)
                continue
            busy_since = None
            print("getUpdates KO (%s) : %s -> retry 15s"
                  % (code, str(res.get("description", ""))[:150]))
            time.sleep(15)
            continue
        busy_since = None
        ups = res.get("result", [])
        offset = process(ups, offset)
    print("echeance daemon atteinte")
    return 0


def chain_next_poller():
    """Lance le daemon SUIVANT avant de sortir (couverture continue)."""
    import subprocess
    env = dict(os.environ)
    env.setdefault("GH_TOKEN", env.get("GITHUB_TOKEN", ""))
    for attempt in (1, 2, 3):
        try:
            proc = subprocess.run(
                ["gh", "workflow", "run", "tg-poller.yml", "--ref", "main"],
                capture_output=True, text=True, timeout=120, env=env)
            if proc.returncode == 0:
                print("relai chaine : tg-poller relance (daemon suivant actif)")
                return True
            print("relai KO essai %d/3 : %s %s"
                  % (attempt, proc.stderr[-150:], proc.stdout[-150:]))
        except Exception as exc:
            print("relai KO essai %d/3 : %s" % (attempt, repr(exc)[:150]))
        time.sleep(10)
    print("ERREUR : relai impossible -> le cron de veille tg-poller reprendra "
          "(delai jusqu'a ~3 h).")
    return False


def main():
    daemon_mode = "--daemon" in sys.argv[1:]
    try:
        if daemon_mode:
            rc = daemon()
            # releve SANS ETAT (offset persiste dans le depot) : toujours
            # relancer le daemon suivant, meme apres une exception.
            chain_next_poller()
            return rc
        return one_shot()
    except Exception:
        import traceback
        traceback.print_exc()
        if daemon_mode:
            chain_next_poller()
        return 0 if not daemon_mode else 1


if __name__ == "__main__":
    sys.exit(main())
