"""ViralForge v2 - end-to-end: scrape niche -> render -> brand -> package -> publish.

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
import vf_meta as M
import vf_music as MU
import vf_scrape as SC
import vf_transcribe as TR
import vf_tts as TTS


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

    commentary = M.commentary(moment, moment["dur"], api="auto")
    C.log("Commentary: %s" % commentary)
    # TTS.synth RETURNS word boundaries (a list) and writes the audio to
    # out_path: the renderer needs the PATH, never the list (the CI run
    # 44698492055 crashed on Path(list) -> TypeError). Captions are built
    # from the SOURCE transcript, so the boundary list is not used here.
    voice_path = outdir / "voice.mp3"
    vo_words = TTS.synth(commentary, voice=args.voice, rate=args.rate,
                         pitch=args.pitch, out_path=str(voice_path), retries=5)
    if not voice_path.exists() or voice_path.stat().st_size <= 500:
        raise RuntimeError("TTS produced no usable voice track: %s" % voice_path)
    C.log("Voice OK: %s (%d words aligned)"
          % (voice_path.name, len(vo_words or [])))

    # documentary music bed (built-in 'Deep Storyteller', royalty-free)
    if args.music == "built":
        music = str(outdir / "music.wav")
        MU.generate(moment["dur"] + 2.0, music)
    elif args.music and Path(args.music).exists():
        music = args.music
    else:
        music = None

    pack = M.packaging(moment, meta["title"], api="auto")
    title, desc = pack["title"], pack["description"]
    comment = pack["comment"]

    # niche tags merge (education & science SEO)
    tags = [t.strip() for t in (pack.get("tags") or "").split(",") if t.strip()]
    for t in cfg["niche"].get("extra_tags", []):
        if t.lower() not in [x.lower() for x in tags]:
            tags.append(t)
    tags = tags[:25]

    # branding BEFORE render (watermark composited over captions)
    identity = vf_brand.get_channel_identity(cfg, root=vf_config.ROOT)
    channel_name = identity["title"]
    C.log("Branding: %s (source=%s)" % (channel_name, identity.get("source")))
    brand_png = vf_brand.render_watermark(channel_name, outdir / "brand.png",
                                          cfg["brand"], fonts_dir)
    bx, by, bfade, bop = vf_brand.overlay_params(cfg["brand"])
    brand = (brand_png.name, bx, by, bfade, bop)

    cap_words = clip_local_words(transcript, moment, t0=args.t0)
    ass_path = outdir / "captions.ass"
    CAP.write_ass(cap_words, str(ass_path), fontsize=args.font_size, marginv=args.marginv,
                  highlight=args.highlight, pop=True)

    if cfg["publish"].get("credit_source", True):
        desc = desc + ("\n\nSource video: \"%s\" (%s) - watch the full video on YouTube."
                       % (meta["title"], meta["channel"]))
    desc = desc + "\n— %s" % channel_name

    final = ED.render_final(clip, music, voice_path, outdir / "final_short.mp4",
                            moment["dur"], layout=args.layout, fps=args.fps,
                            orig_vol=args.original_volume, mus_vol=args.music_volume,
                            vo_delay=args.t0, brand=brand)
    C.log("Render OK: %s" % final)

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
        "caption_srt": str(srt_path),
        "source_url": meta["webpage_url"], "source_title": meta["title"],
        "source_channel": meta["channel"],
        "channel": channel_name, "channel_handle": identity.get("handle", ""),
        "moment": {"start": moment["start"], "dur": moment["dur"]},
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (vf_config.ROOT / "data" / "last_production.json").write_text(
        json.dumps(production, ensure_ascii=False, indent=2), encoding="utf-8")
    return production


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
        caption_srt=production.get("caption_srt"))
    ok = vf_upload.verify_public(vid, cfg)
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
    p.add_argument("--t0", type=float, default=0.6)
    p.add_argument("--fps", type=int, default=30)
    p.add_argument("--music-volume", type=float, default=0.16)
    p.add_argument("--original-volume", type=float, default=0.0)
    args = p.parse_args()

    cfg = vf_config.load_config()
    pl = cfg["pipeline"]
    # config defaults win for --auto runs; explicit args win for manual runs
    if args.auto:
        args.voice = pl.get("voice", args.voice)
        args.rate = pl.get("rate", args.rate)
        args.pitch = pl.get("pitch", args.pitch)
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

    if args.auto:
        if not args.url:
            production = auto_mode(args, cfg)
        else:
            production = run_pipeline(args.url, args, cfg)
            if args.publish == "yes" and cfg["publish"].get("enabled", True):
                production.update(publish_now(production, cfg))
    else:
        if not args.url:
            p.error("provide a YouTube URL or use --auto")
        production = run_pipeline(args.url, args, cfg)
        if args.publish == "yes" and cfg["publish"].get("enabled", True):
            production.update(publish_now(production, cfg))
    C.log("DONE: %s" % json.dumps({k: production.get(k) for k in
                                   ("title", "youtube_id", "video_path")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
