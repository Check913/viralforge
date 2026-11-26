"""ViralForge v2 - the never-miss-an-hour publication scheduler.

One execution = ONE publication window, exactly like the proven AutoPipe
production pattern:
  1. reuse the pending contract (data/pending_publish.json) when it matches;
  2. otherwise PRE-GENERATE immediately (scrape -> pipeline -> brand -> package);
  3. wait without drift until target (direct) or target - publish_lead_s;
  4. prove the egress country (US localization, fail-closed);
  5. scheduling=direct (DEFAULT): upload DIRECTLY PUBLIC exactly at the
     target hour - no private phase, no flip, "directement a tout prix";
     scheduling=flip: upload PRIVATE at H-lead then FLIP PUBLIC at H:00;
     scheduling=publish_at: YouTube flips it itself (machine may go offline
     after the upload);
  6. verify public, mark the window served, commit state.

Guarantees:
- never publishes the same window twice (served_windows + daily cap);
- a stale contract with a private video is rescued (flipped public), never lost;
- windows missed by more than window_horizon_minutes are skipped (punctuality
  over volume) and the next window takes over - a slot is NEVER silently lost:
  the next pregen starts immediately after.
"""
import datetime as dt
import json
import time
import traceback
from pathlib import Path

import vf_common as C

STATE = "schedule_state.json"
PENDING = "pending_publish.json"
LAST = "last_publish.json"


def _utcnow():
    return dt.datetime.now(dt.timezone.utc)


def _load_json(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def _save_json(p, data):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _clear_pending(p):
    try:
        Path(p).unlink()
    except OSError:
        pass


def next_window(now, post_hours, served=None):
    """Next (date, hour) UTC window not yet served."""
    served = served or set()
    hours = sorted(set(int(h) % 24 for h in (post_hours or [])))
    if not hours:
        return None
    for add_days in (0, 1, 2):
        day = (now + dt.timedelta(days=add_days)).date()
        for h in hours:
            cand = dt.datetime(day.year, day.month, day.day, h, 0, 0,
                               tzinfo=dt.timezone.utc)
            if cand <= now:
                continue
            if cand.isoformat() in served:
                continue
            return cand
    return None


def run_window_once(cfg=None, at_hour=None, root=None, pregen_only=False,
                     force_now=False):
    """Execute one full window cycle. Returns a result dict."""
    import vf_config
    cfg = cfg or vf_config.load_config()
    root = Path(root) if root else vf_config.ROOT
    sch = cfg["schedule"]
    pub = cfg["publish"]
    state_file = root / sch["state_file"]
    pending_file = root / sch["pending_file"]
    last_file = root / sch["last_publish_file"]

    now = _utcnow()
    today = now.date().isoformat()
    state = _load_json(state_file, {}) or {}
    if state.get("day") != today:
        state = {"day": today, "uploads": 0, "served_windows": []}
    served = {str(w) for w in state.get("served_windows", [])
              if str(w).startswith(today)}
    daily_limit = int(pub.get("daily_limit", 6))

    # 1) target window: the ACTIVE window first (H:00..H:59), else the next
    #    future one. A missed main cron must still be servable at H+delta.
    if at_hour is None:
        hours = sorted(set(int(h) % 24 for h in (sch["post_hours_utc"] or [])))
        cur = now.replace(minute=0, second=0, microsecond=0)
        if cur.hour in hours and cur.isoformat() not in served:
            target = cur
        else:
            target = next_window(now, sch["post_hours_utc"], served)
        if target is None:
            return {"ok": False, "reason": "no_windows"}
    else:
        target = now.replace(hour=int(at_hour) % 24, minute=0, second=0, microsecond=0)
        if target <= now:
            target += dt.timedelta(days=1)

    # 2) pending contract
    pending = _load_json(pending_file)
    pending_at = None
    if isinstance(pending, dict):
        try:
            pending_at = dt.datetime.fromisoformat(str(pending["publish_at"]))
            if pending_at.tzinfo is None:
                pending_at = pending_at.replace(tzinfo=dt.timezone.utc)
        except (KeyError, TypeError, ValueError):
            C.log("[schedule] corrupted contract -> discarded")
            _clear_pending(pending_file)
            pending, pending_at = None, None
        if pending_at is not None:
            if pending_at <= now:
                if pending.get("youtube_id"):
                    C.log("[schedule] stale contract with private video %s -> rescue flip"
                          % pending["youtube_id"])
                    try:
                        import vf_upload
                        vf_upload.flip_public(pending["youtube_id"], cfg)
                        vf_upload.verify_public(pending["youtube_id"], cfg)
                    except Exception:
                        C.log("[schedule] rescue flip failed:\n" + traceback.format_exc())
                _clear_pending(pending_file)
                pending, pending_at = None, None
            elif pending_at != target:
                return {"ok": False, "reason": "pending_mismatch",
                        "target": target.isoformat(),
                        "pending_publish_at": pending_at.isoformat()}

    # 2b) a contract is only reusable if the video it points to actually
    #     exists on THIS machine (a CI job that died before its upload can
    #     leave a committed contract whose video file was never committed).
    #     Without a video AND without a youtube_id it is unusable -> discard,
    #     this run pre-generates a fresh one instead.
    if pending is not None and not pending.get("youtube_id"):
        vp = str(pending.get("video_path") or "")
        if not vp or not Path(vp).exists():
            C.log("[schedule] contract without usable video (%s) -> discarded"
                  % (vp or "no path"))
            _clear_pending(pending_file)
            pending = None

    if target.isoformat() in served:
        if pending is not None:
            _clear_pending(pending_file)
        return {"ok": True, "published": False, "reason": "already_served",
                "target": target.isoformat()}

    lateness = (now - target).total_seconds()
    horizon = int(sch.get("window_horizon_minutes", 75)) * 60
    if (horizon > 0 and abs(lateness) > horizon and at_hour is None
            and not force_now):
        C.log("[schedule] window %s out of horizon (%+.1f min) -> skipped"
              % (target.strftime("%H:%M"), lateness / 60.0))
        return {"ok": False, "reason": "outside_horizon", "target": target.isoformat()}

    def finish_published(video_id, title, video_path, late_s, mode):
        state["uploads"] = state.get("uploads", 0) + 1
        state.setdefault("served_windows", []).append(target.isoformat())
        _save_json(state_file, state)
        _save_json(last_file, {"window": target.isoformat(), "youtube_id": video_id,
                               "title": title, "video": str(video_path),
                               "published_at": _utcnow().isoformat(),
                               "late_s": late_s, "mode": mode})
        _clear_pending(pending_file)
        C.log("[schedule] window %s UTC SERVED (late %ss) -> https://youtu.be/%s"
              % (target.strftime("%H:%M"), late_s, video_id))
        return {"ok": True, "published": True, "target": target.isoformat(),
                "youtube_id": video_id, "late_s": late_s}

    import vf_upload
    vf_upload.fix_proxy_env(cfg)

    # 3) pre-generation (unless a valid contract already holds the content)
    if pending is None:
        if state.get("uploads", 0) >= daily_limit:
            C.log("[schedule] daily limit reached (%s) - window skipped" % daily_limit)
            return {"ok": False, "reason": "quota", "target": target.isoformat()}
        # Quota API multi-projets (ledger partage data/quota_state.json) :
        # sans capacite restante, la fenetre est sautee GRACIEUSEMENT (job
        # vert, quota_spread) - le rythme horaire reprend des que le compteur
        # journalier retombe (nouveau jour / projets additionnels).
        try:
            if not vf_upload.list_credential_sets(cfg, root):
                raise RuntimeError("aucun credential OAuth configure")
            cap = vf_upload.daily_capacity(cfg, root)
            if cap <= 0:
                C.log("[schedule] quota API epuise sur tous les projets "
                      "-> fenetre skippee gracieusement (quota_spread)")
                return {"ok": True, "published": False, "reason": "quota_spread",
                        "target": target.isoformat()}
        except (RuntimeError, FileNotFoundError):
            raise  # pas de credentials = vraie erreur -> job rouge
        except Exception:
            C.log("[schedule] quota check impossible (ledger?) - on continue:\n"
                  + traceback.format_exc())
        seconds_to_target = (target - now).total_seconds()
        if (seconds_to_target > int(sch["pregen_minutes"]) * 60
                and at_hour is None and not force_now):
            return {"ok": False, "reason": "too_early", "target": target.isoformat(),
                    "seconds_to_target": seconds_to_target}
        C.log("[schedule] PRE-GEN for window %s UTC..." % target.strftime("%H:%M"))
        try:
            produced = _pregenerate(cfg, root, target)
        except Exception:
            C.log("[schedule] pre-generation FAILED:\n" + traceback.format_exc())
            return {"ok": False, "reason": "pregen_failed", "target": target.isoformat()}
        pending = produced
        _save_json(pending_file, pending)

    # 4) wait without drift until target - lead
    lead = int(sch.get("publish_lead_s", 120))
    if pregen_only:
        return {"ok": True, "published": False, "reason": "pregenerated",
                "target": target.isoformat(), "video": pending.get("video_path")}

    # 5) upload: DIRECT PUBLIC at the exact hour (default), or private+flip,
    #    or publishAt. The scrape/generation already happened during
    #    pre-generation - waiting for the hour never delays the scrape.
    if not pending.get("youtube_id"):
        if state.get("uploads", 0) >= daily_limit:
            C.log("[schedule] daily limit reached before upload - window skipped")
            return {"ok": False, "reason": "quota", "target": target.isoformat()}
        mode = str(pub.get("scheduling", "flip"))
        if mode == "direct":
            # DIRECT PUBLIC: no private phase, no flip. Upload PUBLIC exactly
            # at the target hour ("directement a tout prix"). --now skips
            # even that wait: publish immediately, at all costs.
            wait = 0.0 if force_now else (target - _utcnow()).total_seconds()
            if wait > 0:
                C.log("[schedule] DIRECT mode: sleeping %.0fs until the exact hour (%s)"
                      % (wait, target.strftime("%H:%M")))
                time.sleep(wait)
        else:
            wait = (target - _utcnow()).total_seconds() - lead
            if wait > 0:
                C.log("[schedule] sleeping %.0fs until H-%ds (target %s)"
                      % (wait, lead, target.strftime("%H:%M")))
                time.sleep(wait)
        vf_upload.check_exit_country(cfg, root=root, force=True)
        publish_at = None
        if mode == "publish_at":
            publish_at = target.isoformat().replace("+00:00", "Z")
            C.log("[schedule] uploading with publishAt=%s (YouTube flips it itself)" % publish_at)
        elif mode == "direct":
            C.log("[schedule] uploading DIRECTLY PUBLIC (no private phase, no flip)")
        else:
            C.log("[schedule] uploading PRIVATE at H-%ds, flip at %s"
                  % (lead, target.strftime("%H:%M")))
        video_id = vf_upload.upload_video(
            pending["video_path"], pending["title"], pending["description"],
            pending["tags"], cfg=cfg,
            privacy="public" if mode == "direct" else "private",
            publish_at=publish_at,
            pinned_comment=pending.get("comment"), caption_srt=pending.get("caption_srt"),
            thumbnail_path=pending.get("thumbnail") or None,
            root=root)
        pending["youtube_id"] = video_id
        _save_json(pending_file, pending)

    # 6) exact-time flip (mode=flip) or verification (mode=publish_at)
    # re-check: a backstop run may have served the window while we waited
    state2 = _load_json(state_file, {}) or {}
    if target.isoformat() in {str(w) for w in state2.get("served_windows", [])}:
        return {"ok": True, "published": False, "reason": "already_served_by_other",
                "target": target.isoformat(), "youtube_id": pending.get("youtube_id")}
    if str(pub.get("scheduling", "flip")) == "flip":
        wait = (target - _utcnow()).total_seconds()
        if wait > 0:
            C.log("[schedule] holding private until the EXACT hour (%.0fs)" % wait)
            time.sleep(wait)
        try:
            vf_upload.flip_public(pending["youtube_id"], cfg)
        except Exception:
            C.log("[schedule] FLIP FAILED (will be rescued by the next run):\n"
                  + traceback.format_exc())
            return {"ok": False, "reason": "flip_failed",
                    "youtube_id": pending["youtube_id"]}
    late_s = max(0, int((_utcnow() - target).total_seconds()))
    ok = vf_upload.verify_public(pending["youtube_id"], cfg)
    if not ok:
        C.log("[schedule] WARNING: public status not confirmed yet - state saved anyway")
    return finish_published(pending["youtube_id"], pending["title"],
                            pending["video_path"], late_s, "window")


def rescue_once(cfg=None, root=None):
    """Watchdog role: ONLY rescue stale private contracts (flip a video whose
    window has already passed). Never touches state beyond that - no races
    with an in-flight window job."""
    import vf_config
    cfg = cfg or vf_config.load_config()
    root = Path(root) if root else vf_config.ROOT
    pending_file = root / cfg["schedule"]["pending_file"]
    pending = _load_json(pending_file)
    if not isinstance(pending, dict):
        return {"ok": True, "rescued": False, "reason": "no_contract"}
    try:
        pa = dt.datetime.fromisoformat(str(pending["publish_at"]))
        if pa.tzinfo is None:
            pa = pa.replace(tzinfo=dt.timezone.utc)
    except (KeyError, TypeError, ValueError):
        _clear_pending(pending_file)
        return {"ok": True, "rescued": False, "reason": "corrupted_contract"}
    if pa > _utcnow():
        return {"ok": True, "rescued": False, "reason": "contract_active",
                "publish_at": pa.isoformat()}
    if not pending.get("youtube_id"):
        _clear_pending(pending_file)
        return {"ok": True, "rescued": False, "reason": "stale_without_video"}
    import vf_upload
    C.log("[rescue] stale contract %s with private video %s -> flipping public"
          % (pa.isoformat(), pending["youtube_id"]))
    try:
        vf_upload.flip_public(pending["youtube_id"], cfg)
        ok = vf_upload.verify_public(pending["youtube_id"], cfg)
    except Exception:
        C.log("[rescue] flip failed:\n" + traceback.format_exc())
        return {"ok": False, "rescued": False, "reason": "rescue_failed"}
    _clear_pending(pending_file)
    return {"ok": True, "rescued": True, "youtube_id": pending["youtube_id"],
            "verified_public": ok}


def _pregenerate(cfg, root, target):
    """Full auto pipeline: scrape the niche -> render -> brand -> package."""
    import subprocess
    import sys
    out_root = root / cfg["paths"]["output_root"]
    cmd = [sys.executable, str(root / "bot.py"), "--auto",
           "--out", str(out_root), "--publish", "defer"]
    C.log("[schedule] running: %s" % " ".join(cmd))
    # Stream bot.py output LIVE (merged stdout+stderr) so CI logs show every
    # [scrape]/[api]/WINNER line as it happens; keep a tail for the error.
    # stdin=DEVNULL: detached consoles expose an invalid STD_INPUT_HANDLE
    # (WinError 6 on Windows) - same guard as C.must_run.
    proc = subprocess.Popen(cmd, cwd=str(root), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", bufsize=1,
                            stdin=subprocess.DEVNULL)
    tail = []
    for line in proc.stdout:
        line = line.rstrip("\n")
        print(line, flush=True)
        tail.append(line)
        if len(tail) > 60:
            tail.pop(0)
    code = proc.wait()
    if code != 0:
        raise RuntimeError("pregen pipeline failed (exit %s):\n%s"
                           % (code, "\n".join(tail)))
    # bot.py --auto writes the produced artifacts descriptor
    produced = _load_json(root / "data" / "last_production.json")
    if not produced or not produced.get("video_path"):
        raise RuntimeError("pregen produced no last_production.json")
    C.log("[schedule] pre-gen OK: %s" % produced.get("title"))
    return {
        "publish_at": target.isoformat(),
        "video_path": produced["video_path"],
        "title": produced["title"],
        "description": produced["description"],
        "tags": produced.get("tags", []),
        "comment": produced.get("comment", ""),
        "caption_srt": produced.get("caption_srt", ""),
        "thumbnail": produced.get("thumbnail", ""),
        "source_url": produced.get("source_url", ""),
        "youtube_id": produced.get("youtube_id"),
        "created_at": _utcnow().isoformat(),
    }


def run_loop(cfg=None, root=None, interval_s=30):
    """24/7 local daemon loop: never misses a window."""
    import vf_config
    cfg = cfg or vf_config.load_config()
    root = Path(root) if root else vf_config.ROOT
    C.log("[daemon] ViralForge 24/7 loop started (windows %s UTC)"
          % cfg["schedule"]["post_hours_utc"])
    while True:
        try:
            res = run_window_once(cfg, root=root)
            reason = res.get("reason")
            if res.get("published"):
                pass
            elif reason in ("too_early", "outside_horizon", "already_served",
                            "pending_mismatch", "no_windows", "quota",
                            "quota_spread"):
                time.sleep(interval_s)
            else:
                # failure modes: retry quickly (never lose the window)
                time.sleep(60)
        except KeyboardInterrupt:
            C.log("[daemon] interrupted by user")
            return 0
        except Exception:
            C.log("[daemon] loop error:\n" + traceback.format_exc())
            time.sleep(60)


if __name__ == "__main__":
    import argparse
    import sys
    ap = argparse.ArgumentParser(description="ViralForge publication scheduler")
    ap.add_argument("--loop", action="store_true", help="24/7 daemon mode")
    ap.add_argument("--window", action="store_true", help="run one window cycle")
    ap.add_argument("--at-hour", type=int, default=None, help="force window hour (UTC)")
    ap.add_argument("--pregen-only", action="store_true")
    ap.add_argument("--now", action="store_true",
                    help="manual run: bypass the timing gates and publish the "
                         "next window DIRECTLY PUBLIC immediately")
    ap.add_argument("--rescue", action="store_true",
                    help="watchdog: only rescue stale private contracts")
    args = ap.parse_args()
    if args.loop:
        sys.exit(run_loop())
    if args.rescue:
        res = rescue_once()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        sys.exit(0 if res.get("ok") else 1)
    res = run_window_once(at_hour=args.at_hour, pregen_only=args.pregen_only,
                          force_now=args.now)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    sys.exit(0 if res.get("ok", False) or res.get("reason") in
             ("too_early", "already_served", "pending_mismatch", "outside_horizon",
              "quota", "quota_spread") else 1)
