"""ViralForge v3 - end-to-end: scrape niche -> render -> brand -> package -> publish.

v3 sync contract: captions are built from the REAL generated voice (edge-tts
WordBoundary timings, faster-whisper forced alignment as fallback) with the
measured head-silence trimmed from audio AND word times together, then
closed-loop QA re-detects speech onsets and fails the run if any caption is
more than the tolerance away from the actual sound. See vf_sync.py.

Modes
  python bot.py <youtube-url>              URL manuelle (mode historique)
  python bot.py --auto                     scrapes THE best English education &
                                           science video right now, then full pipeline
  python bot.py --auto --publish yes       ... and publishes to YouTube PUBLIC
  python bot.py --auto --publish defer     ... packages only (scheduler uploads)
  python vf_schedule.py --loop             24/7 daemon: never misses a window

The niche is FIXED: Education & Science,
English-only sources, US audience. See vf_scrape.py for the source filters
(VIDEO-popularity-first, every video strictly checked for burned overlays).
"""
import argparse
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

import vf_analyze as A
import vf_brand
import vf_captions as CAP
import vf_common as C
import vf_config
import vf_download as DL
import vf_edit as ED
import vf_learn as LE
import vf_meta as M
import vf_movies as MOV
import vf_music as MU
import vf_scrape as SC
import vf_scenes as SCN
import vf_style as ST
import vf_sync as S
import vf_thumbnail as TH
import vf_transcribe as TR
import vf_tts as TTS
import vf_us as US


def _srt_ts(t):
    t = max(0.0, float(t))
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return "%02d:%02d:%06.3f" % (h, m, s)


def pick_moment(transcript, vinfo, min_sec, max_sec):
    """Best moment (LLM when available, heuristic otherwise), clamped, in range."""
    res = A.analyze(transcript, vinfo["duration"], min_sec, max_sec, api="auto", top_n=5)
    ranked = res.get("ranked") or []
    if not ranked:
        raise RuntimeError("no usable moment found in transcript (%s)" % res.get("note", "empty"))
    m = dict(ranked[0])
    m["start"] = max(0.0, float(m["start"]))
    m["end"] = min(float(m["end"]), vinfo["duration"], m["start"] + max_sec)
    if m["end"] - m["start"] < min_sec:
        m["end"] = min(vinfo["duration"], m["start"] + min_sec)
    m["dur"] = m["end"] - m["start"]
    if m["dur"] < min_sec * 0.9:
        raise RuntimeError("best moment too short (%.1fs)" % m["dur"])
    return m


def clip_local_words(transcript, moment, t0=0.6):
    """Transcript words inside the moment, times mapped to CLIP-local seconds
    (shifted by t0 so the karaoke sync matches the delayed voice track)."""
    out = []
    for w in transcript.get("words", []):
        ws, we = float(w["start"]), float(w["end"])
        if we <= moment["start"] or ws >= moment["start"] + moment["dur"]:
            continue
        out.append({
            "display": str(w.get("word") or w.get("w") or "").strip(),
            "start": round(ws - moment["start"] + t0, 3),
            "end": round(we - moment["start"] + t0, 3),
        })
    return [w for w in out if w["display"]]


def montage_words(transcript, shots, boundaries=None):
    """PRO DIALOGUE SUBTITLES for the montage timeline.

    Maps transcript words onto the FINAL edit timeline (pro research 2026-12:
    top movie edits carry burned word-synced captions on the spoken extract):
    final_time = boundary(i) + lead_black + (word_t - src_start) / speed.
    Only FEATURE/HOOK/PEAK shots carry dialogue (the <1 s flash outro is
    too fast for captions and the black separators have no picture).
    Returns CAP-ready [{display, start, end}] words (UPPERCASE, styled by
    CAP.write_ass), clamped inside the montage total."""
    b = list(boundaries or [])
    if not b:
        b, acc = [0.0], 0.0
        for x in shots:
            acc += float(x.get("lead_black") or 0.0) + float(x["display"])
            b.append(round(acc, 3))
    total = float(b[-1]) if len(b) > len(shots) else (
        sum(float(x.get("lead_black") or 0.0) + float(x["display"])
            for x in shots))
    tw = (transcript or {}).get("words") or []
    # A word can overlap TWO shots when their source spans touch (hook ->
    # feature on a continuous extract): keep ONE caption per spoken word -
    # the instance with the longest on-screen time - never a duplicate.
    best = {}
    for i, x in enumerate(shots):
        if str(x.get("role") or "") not in _MONTAGE_SPEECH_ROLES:
            continue
        speed = float(x.get("speed") or 1.0)
        if speed < 0.05:
            continue
        base = float(b[i]) if i < len(b) else 0.0
        base += float(x.get("lead_black") or 0.0)
        s0, s1 = float(x["src_start"]), float(x["src_end"])
        for k, w in enumerate(tw):
            try:
                ws, we = float(w["start"]), float(w["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if we <= s0 or ws >= s1:
                continue
            disp = str(w.get("word") or w.get("w") or "").strip()
            if not disp:
                continue
            # boundary-safe clamp (grid snap may shrink a display)
            cap_end = base + float(x["display"])
            start = base + (ws - s0) / speed
            end = base + (we - s0) / speed
            start, end = max(start, base), min(end, cap_end)
            if end - start < 0.10:
                end = min(start + 0.10, cap_end)
            if end <= start + 0.02 or start >= total:
                continue
            cand = {"display": disp.upper(),
                    "start": round(start, 3), "end": round(end, 3)}
            prev = best.get(k)
            if prev is None or (cand["end"] - cand["start"]) \
                    > (prev["end"] - prev["start"]):
                best[k] = cand
    out = sorted(best.values(), key=lambda c: (c["start"], c["end"]))
    C.log("[captions] montage dialogue words: %d" % len(out))
    return out


# Roles that carry the film's OWN dialogue. clip_to_edit adds "scene": the
# continuous extract is spoken, so it must be transcribed and captioned
# exactly like the reference arc's hook/feature/peak. The drop is silent by
# construction (the audio cuts the film track there) and is never listed.
_MONTAGE_SPEECH_ROLES = ("hook", "feature", "peak", "scene")


def _montage_dialogue_words(src, shots, mmeta, transcript, args, max_spans=8):
    """ASR the dialogue-carrying shots, then map their words onto the edit.

    The whole-film transcript is PARTIAL (it only covers the scan spans), so
    the picked shots almost never overlap a transcribed zone - that is why
    every run shipped `srt_sent: false` and zero dialogue captions. Each
    speech-bearing shot span is transcribed on its own, merged into the
    transcript, and montage_words() places the words on the final timeline
    (final_time = boundary + lead_black + (word_t - src_start) / speed).

    Never raises: a caption failure must not kill a rendered Short.
    """
    covered = []
    for sp in (transcript or {}).get("spans") or []:
        try:
            covered.append((float(sp[0]), float(sp[1])))
        except (IndexError, TypeError, ValueError):
            continue
    n = 0
    for sh in shots or []:
        if n >= max_spans:
            break
        if str(sh.get("role") or "") not in _MONTAGE_SPEECH_ROLES:
            continue
        try:
            a = max(0.0, float(sh["src_start"]) - 0.10)
            b = float(sh["src_end"]) + 0.10
        except (KeyError, TypeError, ValueError):
            continue
        if b - a < 1.0:
            continue
        if any(a >= x0 - 0.6 and b <= x1 + 0.6 for x0, x1 in covered):
            continue                      # already covered by the scan ASR
        try:
            res = TR.transcribe_span(str(src), a, b,
                                     model_size=getattr(args, "model", "small"))
        except Exception as exc:  # noqa: BLE001
            C.log("[captions] ASR span %.1f-%.1f skipped (%s)"
                  % (a, b, str(exc)[:90]))
            continue
        n += 1
        new = _transcribe_spans_into(transcript, res)
        if new is not transcript:
            transcript = new
        covered.append((a, b))
    return montage_words(transcript, shots, (mmeta or {}).get("boundaries"))


def write_srt(words, path):
    """External English captions (.srt) for YouTube."""
    lines, i, group = [], 0, []
    for w in words:
        group.append(w)
        text = " ".join(x["display"] for x in group)
        if len(text) >= 42 or w is words[-1]:
            lines.append("%d\n%s --> %s\n%s\n" % (
                i + 1, _srt_ts(group[0]["start"]), _srt_ts(group[-1]["end"]), text))
            i += 1
            group = []
    Path(path).write_text("\n".join(lines), encoding="utf-8")
    return path


def _dialogue_gate(words, covered_s, min_wps=0.35, min_spans=2):
    """Verdict de DENSITE DE DIALOGUE sur l'ASR partiel d'un film complet.

    Un vrai film parle : ~1.5-3 mots/s de parole (Whisper en reconnait une
    large part). Un upload "Full Movie 4K" fabrique (boucle de musique, de
    gameplay ou de diapositives) n'a quasiment AUCUN mot. Mesure sur le run
    48444211568 : 175 mots sur 1950 s d'ASR = 0.09 mot/s, et l'ancrage des
    80 repliques Wikiquote ("I'm not in love with Peach!", "Nice to meet
    you, Yoshi.") a rendu 0 ancre -> montage muet.

    Retourne (ok, reason). `ok=True` si la mesure est inutilisable (trop peu
    de spans transcrits) : on ne rejette JAMAIS sur une panne ASR.
    """
    try:
        w, s = int(words or 0), float(covered_s or 0.0)
        min_wps = float(min_wps or 0.0)
    except (TypeError, ValueError):
        return True, "mesure impossible"
    if min_wps <= 0.0:
        return True, "gate desactive"
    if s < 120.0 or int(min_spans or 0) <= 0:
        return True, "echantillon ASR insuffisant (%.0fs)" % s
    wps = w / s
    if wps < min_wps:
        return False, ("audio sans dialogue: %.0f mot(s) / %.0fs = %.2f mot/s "
                       "(seuil %.2f) - upload fabrique/boucle" % (w, s, wps, min_wps))
    return True, "dialogue %.2f mot/s sur %.0fs" % (wps, s)


def _reject_source(src, why):
    """Delete the unusable source and REJECT the candidate.

    The "REJECTED" wording lets auto_mode move to the NEXT ranked candidate
    instead of burning a whole attempt on one bad file.
    """
    try:
        Path(src).unlink(missing_ok=True)
        C.log("deleted unusable source: %s" % src)
    except OSError as exc:
        C.log("could not delete unusable source %s (%s)" % (src, exc))
    raise RuntimeError("source REJECTED: %s" % why)


def _validate_source(src, vinfo):
    """Defensive gate right after download (CI run 44710560465).

    All 3 candidates produced an AUDIO-ONLY clip because no video frame
    decoded at the -ss position; cut_segment stayed silent and the final
    render died on "[0:v]scale=... matches no streams". Reject video-less
    or truncated sources here, with per-stream duration logging.
    """
    streams = C.ffprobe_streams(src)
    parts = []
    for s in streams:
        try:
            sd = float(s.get("duration") or 0.0)
        except (TypeError, ValueError):
            sd = -1.0
        parts.append("%s/%s=%.1fs" % (s.get("codec_type") or "?",
                                      s.get("codec_name") or "?", sd))
    fdur = float(vinfo.get("duration") or 0.0)
    C.log("Source validation: format=%.1fs | streams %s"
          % (fdur, ", ".join(parts) or "(none)"))
    if not vinfo.get("has_video"):
        _reject_source(src, "no video stream (streams: %s)"
                       % (", ".join(parts) or "none"))
    vdur, have_vdur = 0.0, False
    for s in streams:
        if s.get("codec_type") != "video":
            continue
        try:
            d = float(s.get("duration") or 0.0)
        except (TypeError, ValueError):
            continue
        if d > 0:
            vdur, have_vdur = max(vdur, d), True
    if have_vdur and fdur > 0 and vdur < fdur - 5.0:
        _reject_source(src, "video stream %.1fs < container %.1fs - truncated mux"
                       % (vdur, fdur))
    if not have_vdur and fdur > 10.0:
        # No per-stream duration to compare: prove the TAIL decodes instead
        # (ffmpeg must produce at least one frame near the container end).
        code, _ = C.run(["ffmpeg", "-v", "error",
                         "-ss", "%.1f" % max(0.0, fdur - 5.0),
                         "-i", str(src), "-frames:v", "1", "-f", "null", "-"],
                        capture=True, timeout=120)
        if code != 0:
            _reject_source(src, "no decodable video frame near the container end "
                           "(%.1fs) and no per-stream duration available" % (fdur - 5.0))


def _w_start(w):
    """Word/segment sort key robust to malformed transcript entries."""
    try:
        return float(w.get("start") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _transcribe_spans_into(transcript, res):
    """Merge transcribe_span() output into the whole-video transcript dict.

    Words already present (chunk retry overlap) are dropped by absolute
    start time; the covered window is tracked in `spans` so segments are
    never duplicated either. Marks the transcript partial=True so callers
    know ASR did not cover the whole film.
    """
    if not res or not res.get("words"):
        return transcript
    known = set()
    for w in (transcript.get("words") or []):
        try:
            known.add(round(float(w["start"]), 2))
        except (KeyError, TypeError, ValueError):
            pass
    nw = []
    for w in res["words"]:
        try:
            st = round(float(w["start"]), 2)
        except (KeyError, TypeError, ValueError):
            st = None
        if st is None or st not in known:
            nw.append(w)
    spans = [list(x) for x in (transcript.get("spans") or [])]
    new_span = list(res.get("span") or [])
    # dedupe segments against spans ALREADY merged (this span's own segments
    # must survive - it is being merged now, not re-merged)
    ns = [s for s in (res.get("segments") or [])
          if not any(float(s.get("start") or 0.0) >= a - 0.5
                     and float(s.get("end") or 0.0) <= b + 0.5
                     for a, b in spans)]
    if new_span:
        spans.append(new_span)
    out = dict(transcript or {})
    out["words"] = sorted((transcript.get("words") or []) + nw, key=_w_start)
    out["segments"] = sorted((transcript.get("segments") or []) + ns,
                             key=_w_start)
    out["spans"] = spans
    out["partial"] = True
    return out


def _replace_span_words(transcript, a, b, res):
    """Replace scan-ASR words inside [a, b) with a PRECISE re-ASR of it.

    The scan transcript comes from wide 45 s ASR chunks whose word
    timestamps drift up to ~0.5 s - exactly the "subtitles not on the
    voice" defect. Re-anchoring only the KEPT dialogue shots gives every
    burned caption a tight, full-precision timing while the rest of the
    film keeps its (good-enough) scan transcript.
    """
    out = dict(transcript or {})
    a, b = float(a), float(b)

    def _st(w):
        try:
            return float(w.get("start") if isinstance(w, dict) else w[0])
        except (KeyError, TypeError, ValueError, IndexError):
            return None

    kept = [w for w in (out.get("words") or [])
            if _st(w) is None or not (a - 0.05 <= _st(w) < b - 0.05)]
    new = [w for w in (res or {}).get("words") or []
           if _st(w) is not None and a - 0.05 <= _st(w) < b - 0.05]
    out["words"] = sorted(kept + new, key=_w_start)
    segs = []
    for s in (out.get("segments") or []):
        try:
            ss, se = float(s.get("start") or 0.0), float(s.get("end") or 0.0)
        except (TypeError, ValueError, AttributeError):
            segs.append(s)
            continue
        if ss >= a - 0.05 and se <= b + 0.05:
            continue
        segs.append(s)
    for s in (res or {}).get("segments") or []:
        try:
            ss, se = float(s.get("start") or 0.0), float(s.get("end") or 0.0)
        except (TypeError, ValueError, AttributeError):
            continue
        if ss >= a - 0.05 and se <= b + 0.05:
            segs.append(s)
    out["segments"] = sorted(segs, key=lambda s: float(s.get("start") or 0.0))
    return out


def _scan_spans(duration, mv):
    """Feature-zone scan spans [(a, b), ...] for the FULL-MOVIE source.

    v3.2 "READ THE WHOLE FILM": the picker must never pick blind. The scan
    ALWAYS anchors the FIRST ACT (setup, right after the studio logos) and
    the LAST ACT (climax/ending, just before the credits) - statistically
    where a film's most striking moments live - then fills the middle with
    evenly-spread spans. The old even-spread never sampled the ending act,
    so peak scenes near the end were invisible to the picker (user: "il
    prend jamais le bon moment... lire toute la video"). The TOTAL decode
    time stays within max_source_decode_s; vf_scenes._montage_candidates
    decodes ONLY these spans (offset decode), never the 2-hour file.
    """
    dur = max(0.0, float(duration or 0.0))
    head = min(180.0, dur * 0.05)
    tail = min(180.0, dur * 0.05)
    lo, hi = head, max(head + 60.0, dur - tail)
    if hi - lo < 300.0:
        return [(0.0, dur)]                     # short source: scan it all
    budget = float(mv.get("max_source_decode_s", 1500.0))
    n = max(3, int(mv.get("scan_span_count", 5)))
    span_len = min(420.0, max(240.0, budget / n))
    if span_len * n > budget:
        # 240 s per-span floor can exceed the budget: drop spans, never
        # decode more than max_source_decode_s of a 2-hour film.
        n = max(1, int(budget // span_len))
    usable = hi - lo
    if span_len * n > usable:
        n = max(1, int(usable // span_len))
        if n < 2:
            # whole usable zone fits the decode budget -> scan it ALL
            if usable <= max(span_len, budget):
                return [(lo, hi)]
            # budget too small for two spans: decode one budget-sized span
            return [(lo, min(hi, lo + span_len))]
    # anchored first act + last act, middle spans between them
    first = (lo, lo + span_len)
    last = (max(first[1] + 60.0, hi - span_len), hi)
    if last[0] <= first[1] + 30.0:
        return [(lo, hi)]                       # usable too short: one span
    mids = []
    nmid = max(0, n - 2)
    mid_lo, mid_hi = first[1] + 60.0, last[0] - 60.0
    if nmid > 0:
        # never overlap the middle spans (a short film fits fewer of them)
        nmid = min(nmid, int((mid_hi - mid_lo + 1.0) // span_len))
    if nmid > 0 and mid_hi - mid_lo >= span_len:
        if nmid == 1:
            mids.append((round(mid_lo, 1), round(mid_lo + span_len, 1)))
        else:
            step = (mid_hi - mid_lo - span_len) / float(nmid - 1)
            for i in range(nmid):
                a = mid_lo + step * i
                mids.append((round(a, 1),
                             round(min(a + span_len, mid_hi), 1)))
    return [first] + mids + [last]


def _audience_buzz(movie, mv, root=None):
    """v6+v7 : signal d'audience pour UN film (jamais bloquant).

    Etage 1 - v6 BUZZ : ce dont le public US PARLE et se DISPUTE (Reddit
    OAuth -> PullPush -> commentaires YouTube), cache disque. Le deep buzz
    fournit les repliques citees (ancrees dans le transcript) et la ZONE du
    film dont on parle (fin/ouverture/post-generique).

    Etage 2 - v7 OMNI : dossier public complet (Wikiquote = repliques
    canoniques, Wikipedia = Reception/Controversy, RT/MC = verdict presse,
    JustWatch = dispo legale US, archive.org = footage domaine public).
    Les repliques Wikiquote sont FUSIONNEES dans buzz["quotes"] : ce sont
    elles qui s'ancrent le plus precisement dans le transcript, donc la
    scene gardee tombe sur la replique dont on parle.

    Retourne None si tout echoue : le pipeline continue sur les signaux
    mesures (aucune exception ne remonte).
    """
    root = root or vf_config.ROOT
    # CLE DE RECHERCHE PROPRE : le titre d'un upload complet contient les
    # acteurs et "| Full Movie". Envoye tel quel, il fait repondre 404 a
    # wikidata/wikipedia/wikiquote/RT/MC/justwatch/archive (run 48439909946 :
    # dossier phrases=0 contra=0.00 footage=0 offers=0).
    title, year = movie.get("title") or "", movie.get("year")
    try:
        import vf_omni as _OMNI
        title, year = _OMNI.split_movie_title(title, year)
        if title != (movie.get("title") or ""):
            C.log("TITRE: recherche sur %r (%s) [brut %r]"
                  % (title, year or "?", movie.get("title")))
    except Exception:  # noqa: BLE001 - la normalisation ne bloque jamais
        pass
    buzz = None
    if bool(mv.get("reddit_buzz", True)):
        try:
            import vf_buzz
            buzz = vf_buzz.movie_deep_buzz(title, year, root=root)
            if not isinstance(buzz, dict):     # rien trouve -> pas de buzz
                buzz = None
            else:
                C.log("BUZZ: %d fil(s) | polemique=%.2f | repliques=%d | zones=%s"
                      % (int(buzz.get("matches") or 0),
                         float(buzz.get("controversy") or 0.0),
                         len(buzz.get("quotes") or []),
                         ",".join(sorted(buzz.get("moments") or {})) or "none"))
        except Exception as exc:  # noqa: BLE001
            C.log("[buzz] unavailable (%s) - continuing without it"
                  % str(exc)[:120])
    omni = None
    if bool(mv.get("omni_enrich", True)):
        try:
            import vf_omni
            omni = vf_omni.dossier(title, year, root=root)
        except Exception as exc:  # noqa: BLE001
            C.log("[omni] unavailable (%s) - continuing without it"
                  % str(exc)[:120])
    if omni:
        try:
            buzz = vf_omni.merge_buzz(buzz, omni)
            C.log("OMNI: repliques=%d | polemique=%.2f | zones=%s | offres=%s"
                  % (len(buzz["quotes"]), buzz["controversy"],
                     ",".join(sorted(buzz["moments"])) or "none",
                     ",".join(buzz["omni"]["offers"][:4]) or "none"))
        except Exception as exc:  # noqa: BLE001
            C.log("[omni] merge failed (%s) - buzz inchange" % str(exc)[:120])
    return buzz


def run_pipeline(url, args, cfg, fallback_meta=None):
    outroot = Path(args.out)
    outroot.mkdir(parents=True, exist_ok=True)
    # versioned Montserrat Bold lives in the repo - no per-run font download
    fonts_dir = vf_config.ROOT / cfg["paths"].get("fonts_dir", "fonts")

    try:
        meta = DL.probe(url)
    except Exception as exc:  # noqa: BLE001
        if not fallback_meta:
            raise
        # CI datacenter IPs get bot-checked by yt-dlp metadata probes; the
        # authorized YouTube Data API discovery already carries this meta.
        C.log("[download] probe failed (%s) -> API metadata fallback"
              % str(exc).strip()[:160])
        meta = {
            "id": fallback_meta.get("id") or "video",
            "title": fallback_meta.get("title") or "(untitled)",
            "channel": fallback_meta.get("channel") or fallback_meta.get("uploader") or "",
            "duration": float(fallback_meta.get("duration") or 0.0),
            "webpage_url": fallback_meta.get("webpage_url") or url,
            "upload_date": fallback_meta.get("upload_date") or "",
            # v5.1: discovery probes already carry the Most-Replayed heatmap
            # and probe height - keep them through the fallback path too.
            "heatmap": fallback_meta.get("heatmap") or [],
            "height": int(float(fallback_meta.get("height") or 0)),
        }
    C.log("Source: %s | %s | %.0fs | %s" % (meta["title"], meta["channel"],
                                            meta["duration"], meta["webpage_url"]))
    slug = meta["id"]
    outdir = outroot / slug
    outdir.mkdir(parents=True, exist_ok=True)

    src = outdir / "source.mp4"
    if not src.exists():
        C.log("Downloading (full, best <=1080p)...")
        src = DL.download(url, outdir)
    vinfo = C.ffprobe(src)
    if vinfo["duration"] < 60:
        raise RuntimeError("source too short (%.0fs)" % vinfo["duration"])
    _validate_source(src, vinfo)

    # OVERLAY GUARANTEE (EVERY video, no exception): burned logos / burned-in
    # subtitles are unusable - nothing may reveal the source channel.
    if cfg["scrape"].get("overlay_check", True):
        C.log("Overlay check (every video, strict): sampling frames...")
        bad, zones = SC.check_burned_overlay(src)
        if bad:
            SC.mark_bad(meta["id"], cfg, vf_config.ROOT,
                        note="overlay check: %s | %s" % (zones, meta.get("title", "")))
            raise RuntimeError("source REJECTED by overlay check: %s" % zones)

    tpath = outdir / "transcript.json"
    if tpath.exists():
        transcript = json.loads(tpath.read_text(encoding="utf-8"))
    else:
        transcript = TR.transcribe(str(src), model_size=args.model)
        TR.save(transcript, outdir)

    # Mode EDUCATION : aucun dossier film ici (pas de metadonnees TMDB), donc
    # pas de buzz Reddit/Wikiquote a ancrer -> buzz reste None et le pipeline
    # garde les signaux mesures. (v6 avait colle ici le bloc du mode FILM :
    # `movie`/`mv` n'existent pas dans cette fonction -> NameError.)
    buzz = None
    # Mode EDUCATION : pas de montage multi-scenes (reserve au mode FILM).
    # Ces deux noms etaient LUS plus bas sans jamais etre lies -> NameError
    # des que la production atteignait les captions. `mv` (reglages de la
    # section [movies]) est lu par le meme chemin de rendu.
    montage_shots, montage_cap_words = [], []
    mv = cfg.get("movies") or {}

    moment = pick_moment(transcript, vinfo, args.min_sec, args.max_sec)
    C.log("MOMENT [%.1fs -> %.1fs] (%.1fs): %s"
          % (moment["start"], moment["end"], moment["dur"], moment["text"][:110]))
    clip = ED.cut_segment(src, moment["start"], moment["dur"], outdir / "clip.mp4",
                          has_audio=vinfo["has_audio"])

    # ZERO-TOLERANCE RE-CHECK on the CUT clip: the published clip is what must
    # be clean, not only the full source (a burned watermark can exist only
    # inside the kept segment, or evade the sparser full-source sampling).
    # FAIL-CLOSED: any detection OR probe failure rejects the run and the
    # source is blacklisted - auto mode retries with another candidate.
    if cfg["scrape"].get("overlay_check", True):
        bad_clip, clip_zones = SC.check_burned_overlay_clip(clip)
        if bad_clip:
            SC.mark_bad(meta["id"], cfg, vf_config.ROOT,
                        note="clip overlay re-check: %s | %s"
                             % (clip_zones, meta.get("title", "")))
            raise RuntimeError("clip REJECTED by overlay re-check: %s" % clip_zones)

    # US-100: the narration script (and everything derived from it - TTS
    # voice text, karaoke captions, hook card) is normalized to American
    # spelling BEFORE synthesis, so no British word can ever reach the video.
    commentary = US.americanize(M.commentary(moment, moment["dur"], api="auto"))
    C.log("Commentary: %s" % commentary)
    # TTS.synth RETURNS word boundaries (a list) and writes the audio to
    # out_path: the renderer needs the PATH, never the list (the CI run
    # 44698492055 crashed on Path(list) -> TypeError).
    # v3 PERFECT SYNC: captions are built from the REAL generated voice, not
    # from the source transcript (the old desync root cause). The head silence
    # is measured and trimmed (audio and word times shift together), then the
    # closed-loop QA re-detects speech onsets on the final voice and FAILS the
    # run if captions would not land on the pronounced words (fallback:
    # faster-whisper forced alignment on the real audio).
    voice_raw = outdir / "voice_raw.mp3"
    vo_words = TTS.synth(commentary, voice=args.voice, rate=args.rate,
                         pitch=args.pitch, out_path=str(voice_raw), retries=5)
    if not voice_raw.exists() or voice_raw.stat().st_size <= 500:
        raise RuntimeError("TTS produced no usable voice track: %s" % voice_raw)
    C.log("Voice OK: %s (%d boundaries)"
          % (voice_raw.name, len(vo_words or [])))

    voice_path = outdir / "voice.wav"
    cap_words, sync_report = S.prepare_voice(
        vo_words, voice_raw, voice_path, t0=args.t0,
        keep=cfg["pipeline"].get("sync_lead_keep", 0.12),
        qa_tolerance=cfg["pipeline"].get("sync_tolerance", 0.35),
        model_size=args.model)
    qa = sync_report.get("qa") or {}
    C.log("SYNC OK (%s): %d words, coverage=%.0f%%, max_dev=%.3fs"
          % (sync_report["engine"], len(cap_words),
             100.0 * qa.get("coverage", 0.0), qa.get("max_start_dev", 0.0)))

    # RETENTION: cut the Short at the REAL voice length + a small breathing
    # pad (never before the voice ends - a dangling silent tail kills the
    # completion rate). Shorter Shorts (<35 s) measurably beat 55 s ones.
    voice_dur = C.ffprobe(voice_path)["duration"]
    end_pad = float(cfg["pipeline"].get("end_pad", 0.5))
    soft_min = max(15.0, args.min_sec * 0.8)
    final_dur = min(max(voice_dur + end_pad, soft_min), args.max_sec,
                    moment["dur"])
    if voice_dur + end_pad > moment["dur"]:
        # voice would be truncated by the -t duration: re-cut the clip longer
        # (the source always has more material than the capped moment).
        longer = min(moment["start"] + voice_dur + end_pad + 0.5,
                     vinfo["duration"])
        if longer > moment["start"] + moment["dur"] + 0.1:
            C.log("Voice %.1fs exceeds clip %.1fs -> re-cutting clip to %.1fs"
                  % (voice_dur, moment["dur"], longer - moment["start"]))
            ED.cut_segment(src, moment["start"], longer - moment["start"], clip,
                           has_audio=vinfo["has_audio"])
            moment["dur"] = longer - moment["start"]
        final_dur = moment["dur"]
    cap_words = S.words_to_clip_budget(cap_words, final_dur)

    # BACKGROUND SONG (directive: EVERY video gets a real, POPULAR track -
    # the kind actually used across YouTube - on top of the voice): source =
    # ncs.io ranked popularity (Spotify plays + NCS downloads), NCS channel
    # fallback, built-in synth last resort. The VOICE ALWAYS stays the
    # loudest element: the renderer side-chain ducks the song under the VO,
    # so the song only captivates and never competes.
    music = None
    music_start = 0.0
    music_meta = None
    mconf = cfg.get("music", {})
    if args.music == "trending":
        try:
            import vf_trending_music as TM
            picked = TM.get_music_for_run(cfg, vf_config.ROOT,
                                          need_seconds=moment["dur"] + 1.0)
            if picked:
                local = outdir / ("music_track" + Path(picked["path"]).suffix)
                shutil.copyfile(picked["path"], local)
                music = str(local)
                music_start = float(picked.get("start_offset") or 0.0)
                music_meta = picked["meta"]
                C.log("Trending music: %s (%s) | start@%.1fs"
                      % (music_meta.get("title"), music_meta.get("key"),
                         music_start))
        except Exception as exc:  # noqa: BLE001
            C.log("[music] trending KO (%s) -> built-in bed" % str(exc)[:160])
            music = None
    if music is None and (args.music == "trending" or args.music == "built"):
        # built-in royalty-free synth bed (last resort, never fails)
        music = str(outdir / "music.wav")
        MU.generate(moment["dur"] + 2.0, music)
    elif music is None and args.music and Path(args.music).exists():
        music = args.music

    pack = M.packaging(moment, meta["title"], api="auto")
    title = US.americanize(pack["title"])
    desc = US.americanize(pack["description"])
    comment = US.americanize(pack["comment"])
    # STRUCTURAL ANTI-DOUBLE (user-reported: same title on two videos 1h
    # apart): a used title can NEVER return - fresh packaging pass, then a
    # clean topical suffix, until unique; every winner is remembered forever
    # (data/used_titles.json, committed by the CI with the rest of data/).
    title = US.unique_title(
        title, vf_config.ROOT, remember=False,
        regenerate=lambda: M.packaging(moment, meta["title"],
                                       api="auto").get("title", ""))
    C.log("Packaging engine: %s" % pack.get("engine", "heuristic"))

    # niche tags merge (education & science SEO)
    tags = [t.strip() for t in (pack.get("tags") or "").split(",") if t.strip()]
    for t in cfg["niche"].get("extra_tags", []):
        if t.lower() not in [x.lower() for x in tags]:
            tags.append(t)
    tags = [US.americanize(t) for t in tags[:25]]

    # branding BEFORE render (watermark composited over captions)
    identity = vf_brand.get_channel_identity(cfg, root=vf_config.ROOT)
    channel_name = identity["title"]
    C.log("Branding: %s (source=%s)" % (channel_name, identity.get("source")))
    brand_png = vf_brand.render_watermark(channel_name, outdir / "brand.png",
                                          cfg["brand"], fonts_dir)
    bx, by, bfade, bop = vf_brand.overlay_params(cfg["brand"])
    brand = (brand_png.name, bx, by, bfade, bop)

    # HOOK CARD: on-screen text in the first ~2 s is the strongest Shorts
    # ranking signal (YouTube parses it as a topic signal) and the retention
    # curve demands an instant hook. The hook comes from the VO script itself.
    hook_text = ""
    if cfg["pipeline"].get("hook_enabled", True):
        hook_text = M.extract_hook(commentary,
                                   max_chars=int(cfg["pipeline"].get("hook_max_chars", 56)))
        C.log("Hook card: %r" % hook_text)

    ass_path = outdir / "captions.ass"
    if montage_shots and montage_cap_words:
        # PRO STYLE: the dialogue extract carries bold word-synced captions
        # (larger than the default - the reference style is a big bold
        # uppercase font); the hook card still rides on top.
        cap_words = montage_cap_words
    CAP.write_ass(cap_words, str(ass_path),
                  fontsize=int(mv.get("dialogue_fontsize", 74))
                  if (montage_shots and cap_words) else int(args.font_size),
                  marginv=args.marginv, highlight=args.highlight, pop=True,
                  hook=hook_text or None,
                  hook_until=float(cfg["pipeline"].get("hook_until", 2.2)),
                  hook_fontsize=int(cfg["pipeline"].get("hook_fontsize", 64)),
                  hook_marginv=int(cfg["pipeline"].get("hook_marginv", 880)))

    if cfg["publish"].get("credit_source", True):
        desc = desc + ("\n\nSource video: \"%s\" (%s) - watch the full video on YouTube."
                       % (meta["title"], meta["channel"]))
    desc = desc + "\n— %s" % channel_name

    # MUSIC CREDIT (attribution hygiene for the trending background song)
    if music_meta and cfg.get("music", {}).get("credit", True):
        credit = (music_meta.get("credit") or "").strip()
        if credit and credit not in desc:
            desc = desc + "\n\n" + credit

    # QUALITY GATE (v3.1): a package with a broken title, junk tags or a
    # truncated comment NEVER reaches YouTube - the run raises and auto_mode
    # tries the NEXT ranked source instead of publishing junk.
    gate_issues = M.validate_package(
        title, desc, tags, comment, hook_text,
        credit_in_desc=cfg["publish"].get("credit_source", True),
        dup_titles=set(US.load_titles(vf_config.ROOT)))
    if gate_issues:
        raise RuntimeError("package REJECTED by quality gate: %s" % "; ".join(gate_issues))
    C.log("Quality gate PASSED (%s packaging)" % pack.get("engine", "heuristic"))
    # the title is committed to the anti-double memory ONLY once the gate
    # accepted it (a remembered-then-rejected title would block itself)
    US.remember_title(title, vf_config.ROOT)

    # RETENTION EFFECTS (cfg [edit], defaults ON): punch-in zoom + color pop
    # + vignette - the 2026 Shorts-retention playbook applied to EVERY video.
    econf = cfg.get("edit", {}) or {}
    # visible CI proof of exactly which retention effects this render uses
    C.log("Effects: zoom=%s(zmax=%.2f) sat=%.2f con=%.2f vignette=%s"
          % (bool(econf.get("zoom", True)), float(econf.get("zoom_max", 1.08)),
             float(econf.get("saturation", 1.16)),
             float(econf.get("contrast", 1.05)),
             bool(econf.get("vignette", True))))
    # SMART CROP: 9:16 window onto the faces (vf_framing) for the education
    # path too - same anti-squash fix as the movie pipeline.
    crop_x = None
    if bool((cfg.get("movies") or {}).get("smart_crop", True)):
        try:
            import vf_framing as FR
            crop_x = FR.smart_x(str(clip), 0.0, float(final_dur), n=3)
            C.log("SMART CROP: %s"
                  % ("x=%.2f" % crop_x if crop_x is not None
                     else "center fallback"))
        except Exception as exc:  # noqa: BLE001
            C.log("[smart-crop] skipped (%s)" % str(exc)[:160])
    final = ED.render_final(clip, music, voice_path, outdir / "final_short.mp4",
                            final_dur, layout=args.layout, fps=args.fps,
                            orig_vol=args.original_volume, mus_vol=args.music_volume,
                            vo_delay=args.t0, brand=brand,
                            mus_start=music_start,
                            mus_fade_in=float(mconf.get("fade_in_s", 1.0)),
                            mus_fade_out=float(mconf.get("fade_out_s", 2.0)),
                            effects={
                                "zoom": bool(econf.get("zoom", True)),
                                "zoom_max": float(econf.get("zoom_max", 1.08)),
                                "saturation": float(econf.get("saturation", 1.16)),
                                "contrast": float(econf.get("contrast", 1.05)),
                                "vignette": bool(econf.get("vignette", True)),
                                "crop_x": crop_x,
                            })
    C.log("Render OK: %s (%.1fs, voice %.1fs + %.2fs pad)"
          % (final, final_dur, voice_dur, end_pad))

    # CUSTOM THUMBNAIL: best measured frame + hook headline (Shorts feed and
    # search surface it; thumbnails.set is already inside the quota budget).
    thumbnail_path = None
    if cfg.get("thumbnail", {}).get("enabled", True):
        try:
            thumb_src = clip
            if montage_shots:
                # thumbnail from the HOOK shot (what the viewer sees first)
                h0 = montage_shots[0]
                thumb_src = ED.cut_segment(src, h0["src_start"],
                                           min(4.0, float(h0["src_end"])
                                               - float(h0["src_start"])),
                                           outdir / "thumb_src.mp4",
                                           has_audio=vinfo["has_audio"])
            thumbnail_path = TH.render(thumb_src, hook_text or title,
                                       outdir / "thumb.png", brand_png=brand_png,
                                       fonts_dir=fonts_dir)
        except Exception as exc:  # noqa: BLE001
            C.log("[thumbnail] skipped (%s)" % exc)

    srt_path = write_srt(cap_words, outdir / "moment.srt")
    (outdir / "title.txt").write_text(title, encoding="utf-8")
    (outdir / "description.txt").write_text(desc, encoding="utf-8")
    (outdir / "tags.txt").write_text(",".join(tags), encoding="utf-8")
    (outdir / "comment.txt").write_text(comment, encoding="utf-8")

    # production descriptor for the scheduler / manual review
    vf_config.ROOT.joinpath("data").mkdir(exist_ok=True)
    production = {
        "video_path": str(Path(final).resolve()),
        "title": title, "description": desc,
        "tags": tags, "comment": comment,
        "packaging_engine": pack.get("engine", "heuristic"),
        "caption_srt": str(srt_path),
        "source_url": meta["webpage_url"], "source_title": meta["title"],
        "source_channel": meta["channel"],
        "channel": channel_name, "channel_handle": identity.get("handle", ""),
        "moment": {"start": moment["start"], "dur": moment["dur"]},
        "thumbnail": str(Path(thumbnail_path).resolve()) if thumbnail_path else "",
        "sync_report": sync_report,
        "music": (music_meta if music_meta
                  else {"source": "built-in synth", "title": "Deep Storyteller"}),
        "voice_duration": round(voice_dur, 3),
        "final_duration": round(final_dur, 3),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (outdir / "sync_report.json").write_text(
        json.dumps(sync_report, ensure_ascii=False, indent=2), encoding="utf-8")
    (vf_config.ROOT / "data" / "last_production.json").write_text(
        json.dumps(production, ensure_ascii=False, indent=2), encoding="utf-8")
    return production


def _is_full_movie_source(mv, kind):
    """Does THIS candidate have to satisfy the full-film contract?

    auto_mode_movies runs a source ladder: the full film first, then official
    clips. The contract must follow the tier that ranked the candidate - a
    clip can never reach full_min_duration, so judging it by that gate made
    the fallback tier unreachable (run 48588964637: 3 clips downloaded, all
    rejected as "not a FULL movie", zero renders).

    A missing kind (manual --movie run) keeps the historical full-film gate.
    """
    if not bool((mv or {}).get("full_movie_source", True)):
        return False
    return str(kind or "full").strip().lower() == "full"


def run_pipeline_movie(url, args, cfg, movie, fallback_meta=None):
    """MOVIE NICHE pipeline: striking scene of a trending movie -> Short.

    NO voice-over: the ORIGINAL movie audio is the star; a side-chain ducked
    trending music bed only lifts the mood (never competes with the scene).
    The scene is picked by vf_scenes (audio energy + cut density + dialogue
    + LLM arbiter, anti-reuse memory), re-checked for burned overlays on the
    cut clip, rendered with zoom-punch + cinematic grade (render_final_movie),
    and the source + the scene are marked used ONLY after a successful render
    (a failed attempt never burns a source or a scene).
    """
    outroot = Path(args.out)
    outroot.mkdir(parents=True, exist_ok=True)
    fonts_dir = vf_config.ROOT / cfg["paths"].get("fonts_dir", "fonts")
    mv = cfg.get("movies") or {}

    try:
        meta = DL.probe(url)
    except Exception as exc:  # noqa: BLE001
        if not fallback_meta:
            raise
        C.log("[download] probe failed (%s) -> metadata fallback"
              % str(exc).strip()[:160])
        meta = {
            "id": fallback_meta.get("id") or "video",
            "title": fallback_meta.get("title") or "(untitled)",
            "channel": fallback_meta.get("channel") or fallback_meta.get("uploader") or "",
            "duration": float(fallback_meta.get("duration") or 0.0),
            "webpage_url": fallback_meta.get("webpage_url") or url,
            "upload_date": fallback_meta.get("upload_date") or "",
        }
    C.log("Source: %s | %s | %.0fs | %s" % (meta["title"], meta["channel"],
                                            meta["duration"], meta["webpage_url"]))
    slug = meta["id"]
    outdir = outroot / slug
    outdir.mkdir(parents=True, exist_ok=True)

    src = outdir / "source.mp4"
    # v5.1 AUDIENCE TRUTH: yt-dlp exposes YouTube's Most-Replayed heatmap
    # (where viewers REWIND) - the measurable form of "the part people
    # loved". Empty when the probe backend lacks it (graceful degradation).
    src_heatmap = meta.get("heatmap") or []
    if src_heatmap:
        C.log("MOST REPLAYED heatmap: %d point(s)" % len(src_heatmap))
    # v5.1 IMAGE-QUALITY FLOOR: reject KNOWN too-low probe heights BEFORE
    # the download; unknown height (0) passes (post-download checks apply).
    src_h = int(float(meta.get("height") or 0))
    min_h = int(mv.get("min_source_height", 720) or 0)
    if min_h > 0 and src_h and src_h < min_h:
        SC.mark_bad(meta["id"], cfg, vf_config.ROOT,
                    note="probe height %dp < floor %dp | %s"
                         % (src_h, min_h, meta.get("title", "")))
        _reject_source(src, "image quality %dp < floor %dp (%s)"
                       % (src_h, min_h, (meta.get("title") or "")[:60]))
    # TIER TRUTH (v5.2): the source gate MUST match the tier that was
    # actually chosen. auto_mode_movies runs a ladder - full film first, then
    # official clips - but this gate was hard-wired to the full-film contract,
    # so every clip of the fallback tier was downloaded and then rejected as
    # "not a FULL movie" (410 s / 113 s / 147 s in run 48588964637), ending in
    # "all movie candidates exhausted" with zero renders. A clip candidate is
    # now judged by the clip contract it was ranked under; a missing kind
    # (manual --movie run) keeps the historical full-film behaviour.
    src_kind = str((movie or {}).get("kind")
                   or (fallback_meta or {}).get("kind") or "full").strip().lower()
    full_movie = _is_full_movie_source(mv, src_kind)
    if src_kind != "full":
        C.log("[movies] clip tier source (kind=%s): full-film gate OFF"
              % src_kind)
    if not src.exists():
        dl_height = int(mv.get("height", 720)) if full_movie else 1080
        C.log("Downloading (movie source, best <=%dp)..." % dl_height)
        src = DL.download(url, outdir, height=dl_height)
    vinfo = C.ffprobe(src)
    win_len = float(mv.get("window_len", 45.0))
    if vinfo["duration"] < win_len + 12.0:
        _reject_source(src, "too short (%.0fs) for a %.0fs scene window"
                       % (vinfo["duration"], win_len))
    if _is_full_movie_source(mv, src_kind) and \
            vinfo["duration"] < float(mv.get("full_min_duration", 2400.0)) * 0.9:
        # Discovery gates on the LISTED duration; this catches the "full
        # movie" upload whose real file is a 20-min re-upload (mislabeled
        # listings are common on full-movie searches).
        _reject_source(src, "not a FULL movie (%.0fs < full_min_duration)"
                       % vinfo["duration"])
    _validate_source(src, vinfo)

    # REAL-FOOTAGE VERDICT (v5 - fixes the "published shorts were still
    # images" defect): fake "full movie" uploads (AI-generated image
    # slideshows, e.g. the Resident Evil 2026 "Narrative Motion Studio"
    # source) must die HERE, before any ASR/scene compute is spent on them.
    # Fail-closed: any probe anomaly rejects the candidate and auto_mode
    # moves to the next ranked source ("REJECTED" wording contract).
    if bool(mv.get("footage_check", True)):
        import vf_footage as VF
        verdict = VF.verify_footage(str(src), cfg, long_form=full_movie)
        C.log("FOOTAGE VERDICT: %s | %s" % (
            "OK - real footage" if verdict["ok"] else "FAKE",
            json.dumps(verdict.get("metrics") or {})))
        if not verdict["ok"]:
            SC.mark_bad(meta["id"], cfg, vf_config.ROOT,
                        note="footage check: %s | %s"
                             % (verdict["reason"], meta.get("title", "")))
            _reject_source(src, "not real movie footage (%s)"
                           % verdict["reason"][:200])

    # FULL-MOVIE plan inputs (computed once; the ASR spans and the montage
    # scan spans are the SAME zones, so the partial transcript always
    # covers the feature shots the captions need).
    scan_spans, fan_intel = None, None
    if full_movie:
        scan_spans = _scan_spans(vinfo["duration"], mv)
        fan_intel = SCN.fan_scene_intel(movie.get("title") or "")

    # OVERLAY GUARANTEE (EVERY video, no exception)
    if cfg["scrape"].get("overlay_check", True):
        # A 2-hour file is sampled 18x instead of 10x: same strict
        # fail-closed scan, denser coverage because a burned watermark can
        # hide between probes on a 120x longer timeline.
        C.log("Overlay check (every video, strict): sampling frames...")
        bad, zones = SC.check_burned_overlay(
            src, sample_n=18 if full_movie else 10)
        if bad:
            SC.mark_bad(meta["id"], cfg, vf_config.ROOT,
                        note="overlay check: %s | %s" % (zones, meta.get("title", "")))
            raise RuntimeError("source REJECTED by overlay check: %s" % zones)

    tpath = outdir / "transcript.json"
    if tpath.exists():
        transcript = json.loads(tpath.read_text(encoding="utf-8"))
    elif full_movie:
        # FULL-MOVIE ASR BUDGET: never transcribe 2 hours. ASR covers ONLY
        # the montage scan spans (+ scene_transcribe_margin); every word
        # timestamp stays ABSOLUTE video time so the result merges into a
        # PARTIAL transcript that montage_words reads unchanged (it only
        # looks for words inside the picked shots).
        transcript = {"language": "unknown",
                      "duration": float(vinfo["duration"]),
                      "words": [], "segments": [], "partial": True}
        margin = float(mv.get("scene_transcribe_margin", 45.0))
        ok_spans, covered_s = 0, 0.0
        for a, b in scan_spans:
            try:
                res = TR.transcribe_span(str(src), max(0.0, a - margin),
                                         b + margin, model_size=args.model)
            except Exception as exc:  # noqa: BLE001
                C.log("[asr] span %.0f-%.0f failed (%s) - continuing"
                      % (a, b, str(exc)[:120]))
                continue
            transcript = _transcribe_spans_into(transcript, res)
            ok_spans += 1
            covered_s += max(0.0, min(float(vinfo["duration"]), float(b) + margin)
                             - max(0.0, float(a) - margin))
            C.log("[asr] span merged: %d words (partial total %d)"
                  % (len(res.get("words") or []), len(transcript["words"])))
        # DIALOGUE GATE (v8): a real film SPEAKS (~1.5-3 words/s of ASR). A
        # fake "Full Movie 4K" upload (music/gameplay loop) yields ~0.1 w/s,
        # so the canonical Wikiquote quotes can anchor on NOTHING: run
        # 48444211568 collected 80 real quotes ('I'm not in love with Peach!',
        # 'Nice to meet you, Yoshi.') and produced 0 anchor -> silent montage.
        # Reject at the "REJECTED" contract so auto_mode tries the next
        # ranked source, then the official-clips tier.
        gate_ok, gate_why = _dialogue_gate(
            len(transcript["words"]), covered_s,
            min_wps=float(mv.get("min_dialogue_wps", 0.35)),
            min_spans=ok_spans)
        C.log("[asr] dialogue: %s" % gate_why)
        if not gate_ok:
            SC.mark_bad(meta["id"], cfg, vf_config.ROOT,
                        note="dialogue gate: %s | %s"
                             % (gate_why, meta.get("title", "")))
            _reject_source(src, gate_why)
        TR.save(transcript, outdir)
    else:
        transcript = TR.transcribe(str(src), model_size=args.model)
        TR.save(transcript, outdir)

    # v6+v7 AUDIENCE : meme signal qu'en education (repliques canoniques
    # ancrees + zone dont le public parle). Il pilote le choix des shots du
    # montage - sans lui, le plan retombe sur les seuls pics mesures.
    # BUG CORRIGE (run tg 48432828739) : buzz n'etait calcule que dans
    # run_pipeline, d'ou NameError dans le montage full-movie.
    buzz = _audience_buzz(movie, mv)

    # ---- MONTAGE ENGINE (beat-locked multi-scene arc, v2) ----
    # The reference-edit analysis showed the viral format is NOT one long
    # window: it is a shot arc (hook x2 -> feature -> accelerating build ->
    # slow-mo peak -> black separators -> outro card) cut ON the music grid.
    # Plan it FIRST; the single-window path below stays as the fallback.
    card_sec = float(mv.get("card_seconds", 3.0))
    # REAL-FRAME OUTRO: stills grabbed from the KEPT scene cross-fade onto
    # the movie title card (outro_stills=0 disables the outro entirely).
    wants_outro = bool(int(mv.get("outro_stills", 3) or 0))
    montage_shots, mmeta = [], None
    if full_movie and bool(mv.get("montage", True)):
        montage_shots, mmeta = SCN.pick_montage_shots(
            src, vinfo, transcript, cfg, movie.get("title") or "",
            fan_intel=fan_intel, scan_spans=scan_spans,
            heatmap=src_heatmap, buzz=buzz)
        if not montage_shots:
            # NO single-window fallback for a full film: that path cuts one
            # 45 s clip out of a 2-hour file and silently loses the
            # whole-movie extract the user asked for. Fail closed instead.
            raise RuntimeError("source REJECTED: full-movie montage plan "
                               "failed (%s)" % (movie.get("title") or ""))
    elif bool(mv.get("montage", True)):
        montage_shots, mmeta = SCN.pick_montage_shots(src, vinfo, transcript,
                                                      cfg,
                                                      movie.get("title") or "",
                                                      heatmap=src_heatmap,
                                                      buzz=buzz)

    if montage_shots:
        montage_text = " ".join(x.get("text") or ""
                                for x in montage_shots)[:600]
        win = {"start": 0.0, "end": round(float(mmeta["total"]), 2),
               "dur": float(mmeta["total"]), "cuts": [], "score": 0.0,
               "text": montage_text}
        # DIALOGUE SUBTITLES (user directive 2026-12: "on n'entend pas la
        # voix des personnages" + "sous-titres synchronises"). The film is
        # measurable speech (ASR: 1.62 words/s over 1950 s) - the old
        # `cap_words = []` threw that dialogue away, so captions.ass was
        # empty, moment.srt was empty and Telegram reported srt_sent:false.
        montage_cap_words = []
        if bool(mv.get("dialogue_captions", True)):
            try:
                montage_cap_words = _montage_dialogue_words(
                    src, montage_shots, mmeta, transcript, args)
            except Exception as exc:  # noqa: BLE001
                C.log("[captions] dialogue captions skipped (%s)"
                      % str(exc)[:140])
        cap_words = montage_cap_words
        final_dur = float(mmeta["total"])
        clip = src              # montage cuts straight from the source
        C.log("MONTAGE PLAN ACCEPTED: %d shots, %.1fs montage + %.1fs card"
              % (len(montage_shots), final_dur, card_sec))
    if not montage_shots:
        # Non-full fallback (the full-movie branch above already raised if
        # montage planning failed): montage off or empty picks -> one scene.
        # Scan ONLY the pre-transcribed zones (scan_spans): a 2 h source
        # can NOT be frame-diffed end-to-end. spans=None falls back to the
        # full file; `if not wins:` below stays the fail-closed gate.
        wins = SCN.pick_striking_windows(src, vinfo, transcript, cfg,
                                         movie.get("title") or "",
                                         spans=scan_spans,
                                         heatmap=src_heatmap, buzz=buzz)
        if not wins:
            raise RuntimeError("source REJECTED: no striking scene found (%s)"
                               % (movie.get("title") or ""))
        win = wins[0]
        C.log("SCENE [%.1fs -> %.1fs] (%.1fs) score=%.1f cuts=%s: %s"
              % (win["start"], win["end"], win["dur"], win["score"],
                 win.get("cuts"), (win.get("text") or "")[:90]))

        clip = ED.cut_segment(src, win["start"], win["dur"], outdir / "clip.mp4",
                              has_audio=vinfo["has_audio"])
        # ZERO-TOLERANCE RE-CHECK on the CUT clip (fail-closed, same as education)
        if cfg["scrape"].get("overlay_check", True):
            bad_clip, clip_zones = SC.check_burned_overlay_clip(clip)
            if bad_clip:
                SC.mark_bad(meta["id"], cfg, vf_config.ROOT,
                            note="clip overlay re-check: %s | %s"
                                 % (clip_zones, meta.get("title", "")))
                raise RuntimeError("clip REJECTED by overlay re-check: %s"
                                   % clip_zones)

        # Captions come from the REAL movie dialogue inside the scene (identity
        # timeline: t0=0.0, the original audio is NOT delayed).
        cap_words = clip_local_words(transcript, {"start": win["start"],
                                                  "dur": win["dur"]}, t0=0.0)
        final_dur = min(max(win["dur"], 20.0), args.max_sec)

    # ---- SMART CROP (9:16 reframe onto FACES, not a blind center crop) ----
    # QA 2026-12-05: the blind center crop cut faces in half whenever the
    # subject stood off-center (the #1 "faces squeezed/cut" complaint).
    # vf_framing samples frames across each shot, runs OpenCV Haar face
    # detection (frontal + profile, saliency fallback), and stores the
    # normalized crop center x in crop_x; vf_edit crops the FULL-HEIGHT
    # 9:16 window there (faces always inside, nothing pinched).
    if bool(mv.get("smart_crop", True)):
        try:
            import vf_framing as FR
            probes = max(1, int(mv.get("smart_crop_probes", 2)))
            if montage_shots:
                n_ok = 0
                for _sh in montage_shots:
                    _x = FR.smart_x(str(src), float(_sh["src_start"]),
                                    float(_sh["src_end"]), n=probes)
                    if _x is not None:
                        _sh["crop_x"] = round(float(_x), 3)
                        n_ok += 1
                C.log("SMART CROP: %d/%d shots re-framed onto faces"
                      % (n_ok, len(montage_shots)))
            else:
                _x = FR.smart_x(str(src), float(win["start"]),
                                float(win["end"]), n=max(3, probes))
                if _x is not None:
                    win["crop_x"] = round(float(_x), 3)
                C.log("SMART CROP: window %s"
                      % ("x=%.2f" % win["crop_x"] if _x is not None
                         else "center fallback"))
        except Exception as exc:  # noqa: BLE001
            C.log("[smart-crop] skipped (%s)" % str(exc)[:160])

    # Music must ALSO cover the appended outro (stills x-fade + card):
    # underestimate the outro and the song dies before the card.
    outro_est = 0.0
    if wants_outro and not montage_shots:
        # REAL outro length (QA 2026-12-05, xfade chain): every still is
        # visible `still_s` (the xfade OVERLAPS, it does not add), then the
        # card lives `card_s` and the LAST xfade adds `xfade_s`:
        #   n*still_s + card_s + xfade_s   (not n*(still_s+xfade_s)+card_s)
        outro_est = (int(mv.get("outro_stills", 3) or 0)
                     * float(mv.get("outro_still_seconds", 1.2))
                     + float(mv.get("outro_xfade", 0.6))
                     + card_sec)

    # BACKGROUND SONG (same contract as education: trending -> built -> path).
    # In movie mode the bed is DUCKED under the original audio (mus_vol low).
    music = None
    music_start = 0.0
    music_meta = None
    mconf = cfg.get("music", {})
    if args.music == "trending":
        try:
            import vf_trending_music as TM
            picked = TM.get_music_for_run(cfg, vf_config.ROOT,
                                          need_seconds=((final_dur + card_sec + 1.0)
                                                        if montage_shots
                                                        else (final_dur
                                                              + outro_est + 1.0)))
            if picked:
                local = outdir / ("music_track" + Path(picked["path"]).suffix)
                shutil.copyfile(picked["path"], local)
                music = str(local)
                music_start = float(picked.get("start_offset") or 0.0)
                music_meta = picked["meta"]
                C.log("Trending music: %s (%s) | start@%.1fs"
                      % (music_meta.get("title"), music_meta.get("key"),
                         music_start))
        except Exception as exc:  # noqa: BLE001
            C.log("[music] trending KO (%s) -> built-in bed" % str(exc)[:160])
            music = None
    if music is None and (args.music == "trending" or args.music == "built"):
        music = str(outdir / "music.wav")
        bed_len = final_dur + 2.0
        if montage_shots:
            bed_len = final_dur + card_sec + 2.0
        elif wants_outro:
            # Cover the appended outro too (stills x-fade + title card):
            # the built bed must outlast the FULL outro or the song dies
            # before the card (the exact "dead ending" complaint).
            bed_len = final_dur + outro_est + 2.0
        MU.generate(bed_len, music)
    elif music is None and args.music and Path(args.music).exists():
        music = args.music

    if montage_shots and not music:
        raise RuntimeError("MONTAGE requires a music bed (trending/built "
                           "both unavailable)")

    # ---- BEAT-LOCK ALIGNMENT (montage): snap shot boundaries onto the music
    # grid, then choose the track offset so cuts LAND on beats. ----
    music_offset = 0.0
    sync_qa = {}
    if montage_shots and music:
        import vf_beats as BE
        binfo = BE.analyze_track(music, max_seconds=150)
        if binfo.get("lag"):
            new_total, snapped, moved = SCN.fit_shots_to_grid(montage_shots,
                                                              binfo["lag"])
            if snapped:
                final_dur = float(new_total)
                win["dur"] = final_dur
                win["end"] = round(final_dur, 2)
                # Keep the subtitle map on the POST-FIT timeline: fit_shots_
                # to_grid rewrote the shot displays in place, so mmeta's
                # boundaries/total are stale until refreshed here (the
                # dialogue captions must follow the beat-locked cuts).
                mmeta["boundaries"] = [round(float(t), 3) for t in snapped]
                mmeta["total"] = round(final_dur, 2)
                off, _off_err = BE.choose_offset(binfo["beats"], snapped)
                music_offset = float(off or 0.0)
                # CLIP-TO-EDIT: the DROP is where the track takes over, so
                # THAT boundary - not the average cut - must sit on a beat.
                # Nudge the whole grid by at most half a beat to lock it.
                if mmeta.get("format") == "clip_to_edit" \
                        and mmeta.get("drop_index") is not None:
                    import numpy as _np
                    _beats = _np.array(sorted(binfo["beats"]), dtype=float)
                    if _beats.size:
                        _dt = float(snapped[int(mmeta["drop_index"])])
                        _k = int(_np.argmin(_np.abs(
                            _beats - (_dt + music_offset))))
                        _shift = float(_beats[_k]) - (_dt + music_offset)
                        if abs(_shift) <= float(binfo["lag"]) / 2.0 + 0.02:
                            music_offset += _shift
                            C.log("[scenes] clip: drop @%.2fs locked on beat "
                                  "%+.3fs (offset %.3fs)"
                                  % (_dt, _beats[_k], music_offset))
                        else:
                            C.log("[scenes] clip: drop @%.2fs beat shift "
                                  "%.3fs refused" % (_dt, _shift))
                import numpy as np
                beats = np.array(sorted(binfo["beats"]))
                half = float(binfo["lag"]) / 2.0
                nodes = np.concatenate([beats, beats + half])
                d_half = [float(np.min(np.abs(nodes - (t + music_offset))))
                          for t in snapped]
                d_beat = [float(np.min(np.abs(beats - (t + music_offset))))
                          for t in snapped]
                sync_qa = {
                    "bpm": round(float(binfo["bpm"]), 1),
                    "lag_s": round(float(binfo["lag"]), 3),
                    "offset_s": round(music_offset, 3),
                    "boundaries_moved": int(moved),
                    "n_cuts": len(snapped) - 1,
                    "mean_err_halfbeat_ms": round(float(np.mean(d_half)) * 1000.0, 1),
                    "pct_cuts_le80ms_halfbeat": round(
                        float(np.mean([d <= 0.08 for d in d_half])) * 100.0, 1),
                    "pct_cuts_le80ms_beat": round(
                        float(np.mean([d <= 0.08 for d in d_beat])) * 100.0, 1),
                    "free_running": False,
                }
                C.log("BEAT LOCK: offset %.2fs | err(half-beat) %.0fms | "
                      "cuts<=80ms %.0f%% (full-beat %.0f%%)"
                      % (music_offset, sync_qa["mean_err_halfbeat_ms"],
                         sync_qa["pct_cuts_le80ms_halfbeat"],
                         sync_qa["pct_cuts_le80ms_beat"]))
            else:
                sync_qa = {"free_running": True, "reason": "grid fit failed"}
        else:
            sync_qa = {"free_running": True, "reason": "no stable tempo"}
    elif montage_shots:
        sync_qa = {"free_running": True, "reason": "no music"}
    elif music and win.get("cuts"):
        # SINGLE-WINDOW BEAT LOCK: the fallback scene keeps its internal
        # punch cuts, so snap THEM onto the music grid too. Same contract as
        # the montage path (vf_beats.choose_offset): timeline t plays track
        # t + offset, so mus_start=offset makes every cut land on a beat.
        import vf_beats as BE
        import numpy as np
        try:
            binfo = BE.analyze_track(music, max_seconds=150)
            if not binfo.get("lag"):
                sync_qa = {"free_running": True, "reason": "no stable tempo"}
            else:
                beats = np.array(sorted(binfo["beats"]))
                off, _err = BE.choose_offset(
                    beats, [float(c) for c in win["cuts"]])
                if not off:
                    sync_qa = {"free_running": True,
                               "reason": "no offset found"}
                else:
                    music_offset = float(off)
                    half = float(binfo["lag"]) / 2.0
                    nodes = np.concatenate([beats, beats + half])
                    q = []
                    for c in (win.get("cuts") or []):
                        qt = (float(nodes[int(np.argmin(
                            np.abs(nodes - (float(c) + music_offset))))])
                            - music_offset)
                        if 1.0 < qt < float(win["dur"]) - 1.0:
                            q.append(round(qt, 2))
                    if not q:
                        sync_qa = {"free_running": True,
                                   "reason": "quantize empty"}
                    else:
                        win["cuts"] = sorted(set(q))
                        d_half = [float(np.min(np.abs(
                            nodes - (float(c) + music_offset))))
                            for c in win["cuts"]]
                        sync_qa = {
                            "bpm": round(float(binfo["bpm"]), 1),
                            "offset_s": round(music_offset, 3),
                            "n_cuts": len(win["cuts"]),
                            "mean_err_halfbeat_ms": round(
                                float(np.mean(d_half)) * 1000.0, 1),
                            "free_running": False}
                        # render_final_movie reads mus_start=music_start:
                        # repoint it so the beat grid actually aligns.
                        music_start = music_offset
                        C.log("BEAT LOCK (single-window): offset %.2fs | "
                              "%d cuts on grid | err(half-beat) %.0fms"
                              % (music_offset, len(win["cuts"]),
                                 sync_qa["mean_err_halfbeat_ms"]))
        except Exception as exc:  # noqa: BLE001
            sync_qa = {"free_running": True,
                       "reason": "beat lock failed (%s)" % str(exc)[:80]}

    # MONTAGE DIALOGUE SUBTITLES (pro standard): word-timed captions on the
    # spoken extract, mapped onto the FINAL (beat-locked) timeline - built
    # AFTER the grid fit so every boundary change is reflected.
    montage_cap_words = []
    _subs_on = bool(mv.get("dialogue_subs", True))
    # v5.1 SUBTITLE SYNC: re-transcribe ONLY the kept dialogue shots at
    # full precision and REPLACE those words, so the burned captions land
    # ON the voice instead of ~0.5 s off (scan-chunk drift). Failure keeps
    # the scan transcript (graceful, never blocks the render).
    if montage_shots and _subs_on:
        _dlg = [x for x in montage_shots
                if str(x.get("role") or "") in ("feature", "hook", "peak")]
        if _dlg:
            _a = max(0.0, min(float(x["src_start"]) for x in _dlg) - 1.0)
            _b = min(float(vinfo["duration"]) - 0.2,
                     max(float(x["src_end"]) for x in _dlg) + 1.0)
            if _b - _a >= 1.0:
                try:
                    _res = TR.transcribe_span(str(src), _a, _b)
                    transcript = _replace_span_words(transcript, _a, _b, _res)
                    C.log("[captions] precise dialogue ASR %.1f-%.1fs: "
                          "%d word(s)" % (_a, _b, len(_res.get("words") or [])))
                except Exception as exc:  # noqa: BLE001
                    C.log("[captions] precise dialogue ASR failed (%s) - "
                          "scan transcript kept" % str(exc)[:120])
    if montage_shots and _subs_on:
        try:
            montage_cap_words = montage_words(transcript, montage_shots,
                                              mmeta.get("boundaries"))
        except Exception as exc:  # noqa: BLE001
            C.log("[captions] montage dialogue words failed (%s) - hook only"
                  % str(exc)[:120])
            montage_cap_words = []

    # MOVIE PACKAGING (+ structural anti-double title, quality gate)
    pack = M.movie_packaging(movie.get("title") or "", win.get("text") or "",
                             final_dur)
    title = US.americanize(pack["title"])
    desc = US.americanize(pack["description"])
    comment = US.americanize(pack["comment"])
    hook_text = US.americanize(pack.get("hook")
                               or M.extract_hook(title, 56))
    title = US.unique_title(
        title, vf_config.ROOT, remember=False,
        regenerate=lambda: M.movie_packaging(movie.get("title") or "",
                                             win.get("text") or "",
                                             final_dur).get("title", ""))
    C.log("Packaging engine: %s" % pack.get("engine", "heuristic"))
    tags = [t.strip() for t in (pack.get("tags") or "").split(",") if t.strip()]
    for t in (mv.get("extra_tags") or []):
        if t.lower() not in [x.lower() for x in tags]:
            tags.append(t)
    tags = [US.americanize(t) for t in tags[:25]]

    identity = vf_brand.get_channel_identity(cfg, root=vf_config.ROOT)
    channel_name = identity["title"]
    C.log("Branding: %s (source=%s)" % (channel_name, identity.get("source")))
    brand_png = vf_brand.render_watermark(channel_name, outdir / "brand.png",
                                          cfg["brand"], fonts_dir)
    bx, by, bfade, bop = vf_brand.overlay_params(cfg["brand"])
    brand = (brand_png.name, bx, by, bfade, bop)

    # ---- REAL-FRAME OUTRO (non-montage): N stills of THIS movie grabbed
    # from the KEPT scene cross-fade onto the title card, appended after
    # the clip. Any failure downgrades to the plain clip so the render
    # still goes out. ----
    outro_mp4 = None
    n_stills = int(mv.get("outro_stills", 3) or 0)
    if wants_outro and not montage_shots:
        try:
            out_times = SCN.pick_outro_still_times(win, n_stills)
            if out_times:
                C.log("OUTRO: %d real-frame stills -> x-fade -> title card"
                      % len(out_times))
                # SMART-CROP the stills onto the same subject the scene
                # framed (out_times are ABSOLUTE film times: -ss on src,
                # so smart_x runs on the source at each time).
                import vf_framing as FR
                cx_list = []
                for t in out_times:
                    try:
                        cx_list.append(FR.smart_x(str(src), float(t), n=1)
                                       or 0.5)
                    except Exception:  # noqa: BLE001
                        cx_list.append(0.5)
                stills = ED.extract_outro_stills(src, out_times,
                                                 outdir / "outro_stills",
                                                 cx_list=cx_list)
                card_name = re.sub(r"[^A-Za-z0-9 :'&-]", "",
                                   (movie.get("title") or "")).upper().strip()
                ED.render_outro_card(card_name[:22] or "THE EDIT",
                                     outdir / "card.png", fonts_dir)
                # SONG CONTINUATION: the outro muxes the bed resumed at
                # music_start + final_dur (exactly where the main section
                # left it), clamped so the track actually covers the outro -
                # never a dead ending again.
                mus_skip = max(0.0, float(music_start) + float(final_dur))
                # Same real-length formula as outro_est above:
                # n*still_s + card_s + xfade_s.
                out_est = (len(out_times)
                           * float(mv.get("outro_still_seconds", 1.2))
                           + float(mv.get("outro_xfade", 0.6))
                           + card_sec)
                if music:
                    try:
                        t_dur = float(C.ffprobe(music).get("duration") or 0.0)
                    except Exception:  # noqa: BLE001
                        t_dur = 0.0
                    if t_dur > 0.0 and mus_skip + out_est > t_dur:
                        mus_skip = max(0.0, t_dur - out_est - 0.5)
                ED.render_outro_stills(
                    stills, outdir / "card.png", outdir / "outro.mp4",
                    fps=args.fps,
                    still_seconds=float(mv.get("outro_still_seconds", 1.2)),
                    xfade=float(mv.get("outro_xfade", 0.6)),
                    card_seconds=card_sec,
                    music=music, music_skip=mus_skip)
                outro_mp4 = str(outdir / "outro.mp4")
        except Exception as exc:  # noqa: BLE001
            C.log("[outro] build failed (%s) -> plain clip" % str(exc)[:160])
            outro_mp4 = None

    if cfg["publish"].get("credit_source", True):
        desc = desc + ("\n\nSource video: \"%s\" (%s) - watch the full video on YouTube."
                       % (meta["title"], meta["channel"]))
    desc = desc + "\n— %s" % channel_name
    if music_meta and cfg.get("music", {}).get("credit", True):
        credit = (music_meta.get("credit") or "").strip()
        if credit and credit not in desc:
            desc = desc + "\n\n" + credit

    gate_issues = M.validate_package(
        title, desc, tags, comment, hook_text,
        credit_in_desc=cfg["publish"].get("credit_source", True),
        dup_titles=set(US.load_titles(vf_config.ROOT)))
    if gate_issues:
        raise RuntimeError("package REJECTED by quality gate: %s" % "; ".join(gate_issues))
    C.log("Quality gate PASSED (%s packaging)" % pack.get("engine", "heuristic"))
    US.remember_title(title, vf_config.ROOT)

    ass_path = outdir / "captions.ass"
    # Same rule as the short path: dialogue burned on a montage is set in the
    # reference's big bold dialogue size, never in the small B-roll size.
    CAP.write_ass(cap_words, str(ass_path),
                  fontsize=int(cfg["movies"].get("dialogue_fontsize", 74))
                  if (montage_shots and cap_words) else int(args.font_size),
                  marginv=args.marginv, highlight=args.highlight, pop=True,
                  hook=hook_text or None,
                  hook_until=float(cfg["movies"].get("hook_until", 2.2)),
                  hook_fontsize=int(cfg["pipeline"].get("hook_fontsize", 64)),
                  hook_marginv=int(cfg["pipeline"].get("hook_marginv", 880)))
    # libass resolves fontsdir=fonts relative to ffmpeg's CWD (outdir): ship
    # the repo fonts so Montserrat Bold is always the burned font.
    if (vf_config.ROOT / "fonts").exists():
        shutil.copytree(vf_config.ROOT / "fonts", outdir / "fonts",
                        dirs_exist_ok=True)

    total_dur = final_dur
    if montage_shots:
        card_png = ED.render_outro_card(mmeta["card_name"], outdir / "card.png",
                                        fonts_dir)
        grade = {"saturation": float(mv.get("grade_saturation", 1.15)),
                 "contrast": float(mv.get("grade_contrast", 1.06)),
                 "peak_saturation": float(mv.get("peak_saturation", 0.18)),
                 "slowmo_mode": str(mv.get("slowmo_mode", "off")),
                 "vignette": True}
        final = ED.render_final_edit(src, montage_shots, music, music_offset,
                                     outdir / "final_short.mp4", fps=args.fps,
                                     brand=brand, ass_path=ass_path,
                                     card_png=card_png, card_seconds=card_sec,
                                     grade=grade)
        total_dur = final_dur + card_sec
        C.log("Render OK (MONTAGE): %s (%.1fs = %.1fs shots + %.1fs card, "
              "beat offset %.2fs)"
              % (final, total_dur, final_dur, card_sec, music_offset))
    else:
        C.log("Movie effects: punches=%s sat/contrast per render_final_movie, "
              "layout=%s, music_vol=%.2f"
              % (win.get("cuts"), mv.get("layout", "crop"),
                 float(mv.get("music_volume", 0.11))))
        final = ED.render_final_movie(clip, music, outdir / "final_short.mp4",
                                      final_dur, fps=args.fps,
                                      cuts=win.get("cuts") or [],
                                      layout=str(mv.get("layout", "crop")),
                                      mus_vol=float(mv.get("music_volume",
                                                           args.music_volume)),
                                      mus_start=music_start,
                                      mus_fade_in=float(mconf.get("fade_in_s", 1.0)),
                                      mus_fade_out=float(mconf.get("fade_out_s", 2.0)),
                                      brand=brand,
                                      # grade + smart crop_x (vf_framing) for
                                      # the single-window path too: same look
                                      # and same face-framing as the montage.
                                      effects={
                                          "saturation": float(
                                              mv.get("grade_saturation", 1.15)),
                                          "contrast": float(
                                              mv.get("grade_contrast", 1.06)),
                                          "vignette": True,
                                          "crop_x": win.get("crop_x")})
        if outro_mp4:
            with_outro = outdir / "final_with_outro.mp4"
            # append_outro est auto-reparateur (inputs normalises) et ne peut
            # JAMAIS tuer le run : en cas d'echec il rend le main sans outro.
            final = ED.append_outro(final, outro_mp4, with_outro, fps=args.fps)
            total_dur = (float(C.ffprobe(final).get("duration") or 0.0)
                         or total_dur)
            C.log("Render OK: %s (%.1fs scene + real-frame outro x-fades to "
                  "title card, total %.1fs)" % (final, final_dur, total_dur))
        else:
            C.log("Render OK: %s (%.1fs, original movie audio + ducked music)"
                  % (final, final_dur))

    # REFERENCE STYLE PASS (vf_style): the measured look of the reference
    # Short - 1080x1080 1:1, 60 fps, -9.7 LUFS / +0.9 dBTP master. Fail-open:
    # a cosmetic re-encode can NEVER cost a finished Short.
    #
    # The pass can only change geometry + loudness. The other reference axes
    # (cut plan, opening hold, hook hold, watermark, beat fit) are DECIDED
    # upstream, so the renderer declares what it actually used instead of
    # printing n/a: the [style] table is the proof the Short is in format.
    _style_facts = {}
    try:
        if montage_shots:
            _durs = [float(s.get("display") or 0.0) for s in montage_shots]
            _bounds = (mmeta or {}).get("boundaries") or []
            _style_facts.update({
                "cuts_total": max(0, len(_bounds) - 1),
                "opening_hold_s": round(_durs[0], 2) if _durs else None,
                "tail_shot_s": round(_durs[-1], 2) if _durs else None,
            })
        else:
            _style_facts.update({
                "cuts_total": len(win.get("cuts") or []) + 1,
                "opening_hold_s": round(float(win.get("dur") or 0.0), 2),
                "tail_shot_s": None,
            })
        _style_facts["hook_until_s"] = (
            float(cfg["movies"].get("hook_until", 2.2)) if hook_text else None)
        if brand_png:
            # apply_profile() re-burns the brand on the square at the
            # reference's own placement (18 px, top-left).
            _style_facts["watermark_corner"] = "top-left"
            _style_facts["watermark_margin_y"] = 18
        if sync_qa and not sync_qa.get("free_running"):
            _pct = float(sync_qa.get("pct_cuts_le80ms_halfbeat") or 0.0)
            _style_facts["beat_sync"] = ("rigid" if _pct >= 80.0 else
                                         "section" if _pct >= 30.0 else "off")
            _style_facts["beat_err"] = round(
                float(sync_qa.get("mean_err_halfbeat_ms") or 0.0) / 1000.0, 3)
        else:
            _style_facts["beat_sync"] = "off"
        C.log("[style] facts: cuts=%s hold=%ss tail=%ss hook=%ss beat=%s"
              % (_style_facts.get("cuts_total"),
                 _style_facts.get("opening_hold_s"),
                 _style_facts.get("tail_shot_s"),
                 _style_facts.get("hook_until_s"),
                 _style_facts.get("beat_sync")))
    except Exception as exc:  # noqa: BLE001
        C.log("[style] facts indisponibles (non bloquant): %s" % str(exc)[:120])
    try:
        final, _style_rows = ST.style_for(final, cfg, args.style,
                                          facts=_style_facts,
                                          brand_png=brand_png)
    except Exception as exc:
        C.log("[style] WARN passe reference ignoree (%s)" % str(exc)[:160])

    # MEMORY: ONLY after a successful render.
    SC.mark_used(meta["id"], cfg, vf_config.ROOT, note=title,
                 channel=meta.get("channel", ""))
    if montage_shots:
        for x in montage_shots:
            SCN.mark_used(movie.get("title") or "", x["src_start"],
                          x["src_end"], video_id=meta["id"])
    else:
        SCN.mark_used(movie.get("title") or "", win["start"], win["end"],
                      video_id=meta["id"])
    # PER-MOVIE COOLDOWN bookkeeping (v5): only after a successful render,
    # so next_batch stops re-serving this film for the cooldown window
    # (production bug: 5 'Moonwalker' videos published within ~34 h).
    # Non-blocking: a bookkeeping failure can never undo a good render.
    try:
        runinfo = MOV.record_movie_run(movie.get("title") or "")
        # v5.1 CRITICAL: ALSO record the TRENDING movie title. next_batch
        # looks the cooldown up by the TRENDING title ('the holiday'), the
        # source title alone ('fake yourself a merry little christmas...')
        # can never match - the cooldown was silently void and the same film
        # re-batched back to back (Moonwalker x5, The Holiday 15:03 -> 16:35).
        _trend_title = (movie.get("movie") or "").strip()
        if _trend_title:
            MOV.record_movie_run(_trend_title)
        C.log("[movies] cooldown registered: '%s' + trend '%s' (run #%s)"
              % (movie.get("title"), _trend_title, runinfo.get("runs")))
    except Exception as exc:  # noqa: BLE001
        C.log("[movies] cooldown bookkeeping failed (non-blocking): %s"
              % str(exc)[:120])

    thumbnail_path = None
    if cfg.get("thumbnail", {}).get("enabled", True):
        try:
            # MONTAGE: thumbnail from the HOOK shot (what the viewer sees
            # first), never from the raw source head (studios logos/black).
            thumb_src = clip
            if montage_shots:
                h0 = montage_shots[0]
                thumb_src = ED.cut_segment(src, h0["src_start"],
                                           min(1.5, float(h0.get("display",
                                                                 1.0)) + 0.5),
                                           outdir / "thumb_src.mp4",
                                           has_audio=vinfo["has_audio"])
            thumbnail_path = TH.render(thumb_src, hook_text or title,
                                       outdir / "thumb.png", brand_png=brand_png,
                                       fonts_dir=fonts_dir)
        except Exception as exc:  # noqa: BLE001
            C.log("[thumbnail] skipped (%s)" % exc)

    srt_path = write_srt(cap_words, outdir / "moment.srt")
    (outdir / "title.txt").write_text(title, encoding="utf-8")
    (outdir / "description.txt").write_text(desc, encoding="utf-8")
    (outdir / "tags.txt").write_text(",".join(tags), encoding="utf-8")
    (outdir / "comment.txt").write_text(comment, encoding="utf-8")

    vf_config.ROOT.joinpath("data").mkdir(exist_ok=True)
    sync_report = ({"engine": "montage-beat-locked", "qa": sync_qa,
                    "words": 0}
                   if montage_shots else
                   {"engine": "movie-original-audio", "qa": sync_qa,
                    "words": len(cap_words)})
    production = {
        "video_path": str(Path(final).resolve()),
        "title": title, "description": desc,
        "tags": tags, "comment": comment,
        "packaging_engine": pack.get("engine", "heuristic"),
        "caption_srt": str(srt_path),
        "source_url": meta["webpage_url"], "source_title": meta["title"],
        "source_channel": meta["channel"],
        "channel": channel_name, "channel_handle": identity.get("handle", ""),
        "movie": movie.get("title") or "",
        "scene": ({"engine": "montage", "n_shots": len(montage_shots),
                   "roles": [x["role"] for x in montage_shots],
                   "montage_total": round(final_dur, 2),
                   "card": mmeta["card_name"], "card_seconds": card_sec}
                  if montage_shots else
                  {"start": win["start"], "end": win["end"],
                   "dur": win["dur"], "cuts": win.get("cuts") or [],
                   "score": win.get("score")}),
        "moment": ({"start": 0.0, "dur": round(total_dur, 2)}
                   if montage_shots else
                   {"start": win["start"], "dur": win["dur"]}),
        "thumbnail": str(Path(thumbnail_path).resolve()) if thumbnail_path else "",
        "sync_report": sync_report,
        "music": (music_meta if music_meta
                  else {"source": "built-in synth", "title": "Deep Storyteller"}),
        "voice_duration": 0.0,
        "final_duration": round(total_dur, 3),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (outdir / "sync_report.json").write_text(
        json.dumps(sync_report, ensure_ascii=False, indent=2), encoding="utf-8")
    (vf_config.ROOT / "data" / "last_production.json").write_text(
        json.dumps(production, ensure_ascii=False, indent=2), encoding="utf-8")
    return production


def auto_mode_movies(args, cfg):
    """Movie niche auto run: THE best trending movie -> THE best source ->
    THE most striking scene, with candidate retries (same guarantees as the
    education auto_mode).
    """
    attempts, last_err, failed_ids = 0, None, set()

    def _candidates(kinds):
        """One ranked candidate sweep for a source kind (full movie or clips)."""
        best, ranked = SC.pick_best_movie(
            cfg, vf_config.ROOT, skip_ids=failed_ids, kinds=kinds)
        urls = [best] + [r for r in ranked[1:] if r.get("url") or r.get("id")]
        # BUDGET PAR ETAGE: un candidat "full" coute le telechargement d'un
        # film entier + l'ASR des 5 spans (~15 min). Sans plafond, une serie
        # de rejets (dialogue gate sur des uploads fabriques) brulait les
        # 120 min du workflow AVANT l'etage clips officiels. 3 essais
        # suffisent a prouver que l'etage est pourri, puis la ladder descend.
        cap = max(1, int((cfg.get("movies") or {}).get(
            "max_source_candidates", 3)))
        return urls[:cap]

    # SOURCE LADDER (v5): the full-movie tier first (the pro edit pipeline
    # needs the actual film), then OFFICIAL CLIPS as the fallback tier.
    # Fixes the all-or-nothing failure mode: when every "full movie" upload
    # of a trending film is a fake slideshow (now caught by the footage
    # gate), the run previously died entirely; it now falls back to studio/
    # Movieclips-grade official clips instead of publishing nothing.
    full_first = bool((cfg.get("movies") or {}).get("full_movie_source", True))
    ladders = [["full"], None] if full_first else [None]
    while attempts < 3:
        attempts += 1
        try:
            ladder_err = None
            for kinds in ladders:
                try:
                    urls = _candidates(kinds)
                except RuntimeError as exc:
                    # scrape exhausted for THIS tier -> try the next tier
                    ladder_err = exc
                    C.log("movie tier exhausted (kinds=%s): %s"
                          % (kinds, str(exc)[:120]))
                    continue
                for cand in urls:
                    vid = cand.get("id")
                    if vid and vid in failed_ids:
                        continue
                    url = cand.get("url") or ("https://www.youtube.com/watch?v=" + vid)
                    try:
                        production = run_pipeline_movie(url, args, cfg, cand,
                                                        fallback_meta=cand)
                    except RuntimeError as exc:
                        msg = str(exc)
                        if "burned" in msg or "REJECTED" in msg:
                            if vid:
                                failed_ids.add(vid)
                            C.log("candidate rejected (%s) -> next candidate" % msg[:120])
                            continue
                        raise
                    if args.publish == "yes" and cfg["publish"].get("enabled", True):
                        production.update(publish_now(production, cfg))
                    elif args.publish == "defer":
                        production["note"] = "deferred - the scheduler publishes at the window"
                    C.log("MOVIE AUTO RUN OK (attempt %d/3): %s"
                          % (attempts, production["title"]))
                    return production
            if ladder_err is not None:
                raise ladder_err
            raise RuntimeError("all movie candidates exhausted")
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            C.log("MOVIE attempt %d/3 failed: %s" % (attempts, exc))
            time.sleep(5)
    raise last_err


def publish_now(production, cfg):
    import vf_upload
    vf_upload.fix_proxy_env(cfg)
    vf_upload.check_exit_country(cfg)
    comment = (production.get("comment")
               or vf_upload.default_comment_text(cfg, production.get("channel", "")))
    vid = vf_upload.upload_video(
        production["video_path"], production["title"], production["description"],
        production["tags"], cfg=cfg,
        privacy=cfg["publish"].get("privacy", "public"),
        pinned_comment=comment if cfg["publish"].get("auto_comment", True) else None,
        caption_srt=production.get("caption_srt"),
        thumbnail_path=production.get("thumbnail") or None)
    ok = vf_upload.verify_public(vid, cfg)
    # feed the brain: EVERY published video becomes a measurable experiment
    # (idempotent, non-blocking - a bookkeeping failure can never lose a video)
    if os.environ.get("VF_LEARN", "1") != "0":
        try:
            LE.record_upload(vid, production.get("title", ""),
                             engine=production.get("packaging_engine"),
                             duration=production.get("final_duration"))
        except Exception as exc:  # noqa: BLE001
            C.log("[learn] record_upload failed (non-blocking): %s" % str(exc)[:120])
    return {"youtube_id": vid, "verified_public": ok}


def auto_mode(args, cfg):
    """Scrape the niche RIGHT NOW and run the whole pipeline (with retries).

    A source rejected by the overlay check is blacklisted and the NEXT ranked
    candidate is tried - the bot never gives up.
    """
    attempts, last_err = 0, None
    while attempts < 3:
        attempts += 1
        try:
            best, ranked = SC.pick_best(cfg, vf_config.ROOT)
            # candidates to try in order (winner first, then the rest).
            # API metas carry webpage_url (not url) - keep ALL of them, the
            # per-candidate url construction below falls back to the id.
            urls = [best]
            urls += [r for r in ranked[1:]
                     if r.get("url") or r.get("webpage_url") or r.get("id")]
            for cand in urls:
                url = cand.get("url") or ("https://www.youtube.com/watch?v=" + cand["id"])
                try:
                    production = run_pipeline(url, args, cfg, fallback_meta=cand)
                except RuntimeError as exc:
                    msg = str(exc)
                    if "burned" in msg or "REJECTED" in msg:
                        C.log("candidate rejected (%s) -> next candidate" % msg[:120])
                        continue
                    raise
                if args.publish == "yes" and cfg["publish"].get("enabled", True):
                    production.update(publish_now(production, cfg))
                elif args.publish == "defer":
                    production["note"] = "deferred - the scheduler publishes at the window"
                C.log("AUTO RUN OK (attempt %d/3): %s" % (attempts, production["title"]))
                return production
            raise RuntimeError("all ranked candidates exhausted")
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            C.log("AUTO attempt %d/3 failed: %s" % (attempts, exc))
            time.sleep(5)
    raise last_err


def main():
    p = argparse.ArgumentParser(description="ViralForge - education & science Short factory")
    p.add_argument("url", nargs="?", help="YouTube URL (omit with --auto)")
    p.add_argument("--auto", action="store_true",
                   help="scrape THE best English education & science video and process it")
    p.add_argument("--out", default="output")
    p.add_argument("--publish", default="off", choices=["off", "yes", "defer"],
                   help="off = package only | yes = upload public NOW | defer = scheduler")
    p.add_argument("--voice", default="en-US-AndrewMultilingualNeural")
    p.add_argument("--rate", default="-4%")
    p.add_argument("--pitch", default="-3Hz")
    p.add_argument("--music", default="built")
    p.add_argument("--layout", default="blur")
    p.add_argument("--model", default="small")
    p.add_argument("--min-sec", type=float, default=30.0)
    p.add_argument("--max-sec", type=float, default=58.0)
    p.add_argument("--font-size", type=int, default=58)
    p.add_argument("--marginv", type=int, default=340)
    p.add_argument("--highlight", default="alternate", choices=["alternate", "none"])
    p.add_argument("--t0", type=float, default=0.25)
    p.add_argument("--fps", type=int, default=30)
    p.add_argument("--style", default=None, choices=list(ST.STYLE_MODES),
                   help="passe de style mesuree sur la reference (vf_style): "
                        "off | ref (variante a cote, upload inchange) | "
                        "ref-publish (la variante est uploadee)")
    p.add_argument("--music-volume", type=float, default=0.16)
    p.add_argument("--original-volume", type=float, default=0.0)
    p.add_argument("--movie", default="",
                   help="movie mode: edit the striking scene of this movie "
                        "(manual URL runs) or restrict --auto to this title")
    args = p.parse_args()

    cfg = vf_config.load_config()
    pl = cfg["pipeline"]
    # --style absent -> le toml decide ([ref_style] mode). Defaut : off, pour
    # qu'aucune modification de format ne parte en CI sans choix explicite.
    if args.style is None:
        args.style = str((cfg.get("ref_style") or {}).get("mode", "off") or "off")
    # config defaults win for --auto runs; explicit args win for manual runs
    if args.auto:
        args.voice = pl.get("voice", args.voice)
        args.rate = pl.get("rate", args.rate)
        args.pitch = pl.get("pitch", args.pitch)
        args.music = pl.get("music", args.music)
        args.layout = pl.get("layout", args.layout)
        args.model = pl.get("model", args.model)
        args.min_sec = float(pl.get("min_sec", args.min_sec))
        args.max_sec = float(pl.get("max_sec", args.max_sec))
        args.font_size = int(pl.get("font_size", args.font_size))
        args.marginv = int(pl.get("marginv", args.marginv))
        args.highlight = pl.get("highlight", args.highlight)
        args.t0 = float(pl.get("t0", args.t0))
        args.fps = int(pl.get("fps", args.fps))
        args.music_volume = float(pl.get("music_volume", args.music_volume))
        args.original_volume = float(pl.get("original_volume", args.original_volume))

    # THE BRAIN (vf_learn): before producing anything, harvest what the top
    # Shorts of the niche do RIGHT NOW, measure our own published videos,
    # derive evidence-based lessons, and inject them into EVERY LLM prompt.
    # VF_LEARN=0 disables. Never blocks the pipeline.
    if args.auto and os.environ.get("VF_LEARN", "1") != "0":
        try:
            LE.learn_cycle()
            guidance = LE.guidance_text()
            M.set_guidance(guidance)
            # visible CI proof that every prompt now carries the learned state
            C.log("[learn] guidance injected (%d chars)" % len(guidance))
        except Exception as exc:  # noqa: BLE001
            C.log("[learn] cycle skipped (non-blocking): %s" % str(exc)[:140])

    def _finish(production):
        if args.publish == "yes" and cfg["publish"].get("enabled", True):
            production.update(publish_now(production, cfg))
        elif args.publish == "defer":
            production["note"] = "deferred - the scheduler publishes at the window"
        return production

    movie_mode = bool(cfg["niche"].get("movie_mode")) or bool(args.movie)
    if args.auto:
        if not args.url:
            if movie_mode:
                production = auto_mode_movies(args, cfg)
            else:
                production = auto_mode(args, cfg)
        elif args.movie:
            production = _finish(run_pipeline_movie(args.url, args, cfg,
                                                    {"title": args.movie}))
        else:
            production = _finish(run_pipeline(args.url, args, cfg))
    else:
        if not args.url:
            p.error("provide a YouTube URL or use --auto")
        if args.movie:
            production = _finish(run_pipeline_movie(args.url, args, cfg,
                                                    {"title": args.movie}))
        else:
            production = _finish(run_pipeline(args.url, args, cfg))
    C.log("DONE: %s" % json.dumps({k: production.get(k) for k in
                                   ("title", "youtube_id", "video_path")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
