"""Cut the chosen moment and render the final 9:16 short.

Pass 1: frame-accurate cut of the source (re-encode, not keyframe-copy).
Pass 2: vertical 1080x1920 render - blurred or cropped layout, burned karaoke
captions (fontsdir=fonts), audio mix: TTS voice + ducked music bed; the
source narration is suppressed by default (orig_vol=0) or, when kept,
side-chain ducked under the voice.
"""
import shutil
from pathlib import Path

import vf_common as C


def cut_segment(src, start, dur, out_clip, has_audio=True):
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-ss", "%.3f" % start, "-i", str(src), "-t", "%.3f" % dur,
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"]
    if has_audio:
        cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    else:
        cmd += ["-an"]
    cmd += ["-avoid_negative_ts", "make_zero", str(out_clip)]
    C.must_run(cmd, capture=True, timeout=1800)
    # FAIL-CLOSED guard (CI run 44710560465): when no video frame decodes at
    # the -ss position, ffmpeg used to emit an AUDIO-ONLY clip and the final
    # render died 3x with "[0:v] ... matches no streams" (exit 234).
    info = C.ffprobe(out_clip)
    if not info.get("has_video"):
        try:
            Path(out_clip).unlink(missing_ok=True)
        except OSError:
            pass
        raise RuntimeError(
            "clip REJECTED: cut_segment(%s, %.1fs+%.1fs) produced NO video stream"
            % (Path(src).name, start, dur))
    return out_clip


# RETENTION EFFECTS (2026 Shorts research, distilled from top-performing
# vertical videos): a slow punch-in zoom keeps a visual change on screen at
# every frame, a saturation/contrast "color pop" makes the frame read in the
# feed, and a soft vignette pulls the eye to the center. All applied BEFORE
# the captions so text stays perfectly crisp. Defaults ON for EVERY video
# (config [edit] can tune/disable - never regress silently).
_DEFAULT_EFFECTS = {
    "zoom": True,
    "zoom_max": 1.08,        # max punch-in factor reached at the last frame
    "saturation": 1.16,
    "contrast": 1.05,
    "vignette": True,
}


def _effects_chain(effects, fps, dur):
    """Bounded ffmpeg filters for the retention effects ('' = no-op)."""
    if not effects:
        return ""
    parts = []
    if effects.get("zoom"):
        zmax = min(max(float(effects.get("zoom_max", 1.08)), 1.0), 1.5)
        frames = max(1, int(fps * float(dur)))
        inc = (zmax - 1.0) / frames
        # canonical video slow-zoom (d=1: one output frame per input frame,
        # the zoom variable accumulates across frames); centered pivot
        parts.append(
            "zoompan=z='min(zoom+%.6f,%.4f)':x='iw/2-(iw/zoom/2)':"
            "y='ih/2-(ih/zoom/2)':d=1:s=1080x1920:fps=%d"
            % (inc, zmax, fps))
    sat = float(effects.get("saturation", 0) or 0)
    con = float(effects.get("contrast", 0) or 0)
    if sat != 1.0 or con != 1.0:
        parts.append("eq=saturation=%.3f:contrast=%.3f" % (sat, con))
    if effects.get("vignette"):
        parts.append("vignette=angle=PI/5")
    if not parts:
        return ""
    return ",".join(parts) + ","


def _video_chain(layout, fps, brand=None, effects=None, dur=0.0):
    """brand=None | (input_idx, x_expr, y_expr, fade_in_s, opacity).

    QA 2026-12-05 (same root causes as _shot_part): SAR normalize first
    (anamorphic masters squashed faces), smart 9:16 crop onto the faces
    (effects['crop_x'], vf_framing), fps BEFORE the retention zoompan (a
    24/25 fps source fed to zoompan re-timed to 30 fps desynced the audio
    and froze the tail), cas for the sharpness lost to scaling.
    """
    cx = min(max(float((effects or {}).get("crop_x") or 0.5), 0.10), 0.90)
    W9 = "trunc(ih*9/16/2)*2"
    if layout == "crop":
        head = ("[0:v]scale='trunc(iw*sar/2)*2':'ih',setsar=1,"
                "crop=w='%s':h='ih':x='trunc((iw-%s)*%.4f/2)*2',"
                "scale=1080:1920:flags=lanczos,cas=0.4,fps=%d"
                % (W9, W9, cx, fps))
    else:  # blur - nothing is cut off, full frame stays visible
        # PERF (runs 44710560465/44722179405 era): blurring at 1080x1920 with
        # luma_radius=40:luma_power=2 runs at ~1 fps (CI runner: no GPU,
        # 2 cores) -> 50 s clip = 50+ min per render x 3 attempts = run
        # timeout. Blur the DOWN-SCALED copy (108x192) then upscale: the
        # upscale itself adds softness, visually identical backdrop, ~100x
        # cheaper CPU.
        head = ("[0:v]scale='trunc(iw*sar/2)*2':'ih',setsar=1[nsq];[nsq]"
                "split=2[bs][fs];"
                "[bs]scale=108:192:force_original_aspect_ratio=increase,crop=108:192,"
                "boxblur=8:1,eq=brightness=-0.05,scale=1080:1920[bg];"
                "[fs]scale=1080:-2,fps=%d[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[v1];[v1]"
                % fps)
    tail = _effects_chain(effects, fps, dur) + \
        "ass=captions.ass:fontsdir=fonts,fps=%d,setsar=1,format=yuv420p[vout]" % fps
    if brand:
        idx, x, y, fade, opacity = brand
        tail = (_effects_chain(effects, fps, dur) +
                "ass=captions.ass:fontsdir=fonts,fps=%d,setsar=1[vcap];"
                "[%d:v]format=rgba,fade=t=in:st=0.15:d=%.2f:alpha=1,"
                "colorchannelmixer=aa=%.2f[brandwm];"
                "[vcap][brandwm]overlay=x='%s':y=%s:format=auto,setsar=1,"
                "format=yuv420p[vout]"
                % (fps, idx, fade, opacity, x, y))
    return head + tail


def _audio_chain(audio_src, music_idx, voice_idx, dur, orig_vol, mus_vol,
                 vo_delay=0.0, duck_original=True, mus_start=0.0,
                 mus_fade_in=0.0, mus_fade_out=0.0):
    """Professional recap mix: the TTS narration is the ONLY voice.

    - Music bed is side-chain ducked under the VO (pre-existing behaviour).
    - The source audio (original narrator) is either REMOVED entirely
      (orig_vol <= 0 - the professional default for full re-narration: two
      competing voices are unintelligible) or, when kept, side-chain ducked
      under the VO so it only surfaces in VO pauses at its configured volume.
    - The final bus is loudness-normalized to the web/YouTube target:
      loudnorm I=-16 LUFS, TP=-1.5 dBTP, LRA=11.
    """
    lines = []
    # MUSIC BED: an optional start offset lets a real trending song begin at
    # its measured music onset (no wasted silent intro) - the voice stays the
    # loudest element via the sidechain duck below, the song only captivates.
    mus_start = max(0.0, float(mus_start))
    mus_end = mus_start + float(dur)
    mus_parts = ["atrim=%.3f:%.3f" % (mus_start, mus_end),
                 "asetpts=PTS-STARTPTS",
                 "volume=%.3f" % mus_vol]
    if mus_fade_in and mus_fade_in > 0:
        mus_parts.append("afade=t=in:st=0:d=%.2f" % min(mus_fade_in, dur))
    if mus_fade_out and mus_fade_out > 0:
        mus_parts.append("afade=t=out:st=%.3f:d=%.2f"
                         % (max(0.0, dur - mus_fade_out), min(mus_fade_out, dur)))
    mus_parts.append("apad=whole_dur=%.3f[mus]" % dur)
    # the input label is concatenated DIRECTLY to the first filter (a comma
    # between them would be an empty filter name -> "No such filter: ''")
    lines.append("[%d:a]" % music_idx + ",".join(mus_parts) + ";")
    vo_ms = max(0, int(round(vo_delay * 1000)))
    delay_part = "adelay=%d|%d," % (vo_ms, vo_ms) if vo_ms > 0 else ""
    keep_original = orig_vol > 0.0
    # Each asplit output is consumed exactly once: vc1 keys the music duck,
    # vc2 keys the source-audio duck (or is the VO itself), vc3 is the VO.
    n_split = 3 if (keep_original and duck_original) else 2
    labels = "".join("[vc%d]" % (i + 1) for i in range(n_split))
    lines.append("[%d:a]%satrim=0:%.3f,apad=whole_dur=%.3f,asplit=%d%s;"
                 % (voice_idx, delay_part, dur, dur, n_split, labels))
    lines.append("[mus][vc1]sidechaincompress=threshold=0.02:ratio=12:attack=10:release=400:makeup=1[mduck];")
    if keep_original and duck_original:
        # Source narrator ducked under the VO (gentler profile than music:
        # threshold 0.03 / ratio 6 / attack 40 ms / release 600 ms) so it can
        # never compete with the TTS voice - it only breathes in VO pauses.
        lines.append("[%s]volume=%.3f,atrim=0:%.3f,apad=whole_dur=%.3f[oan];"
                     % (audio_src, orig_vol, dur, dur))
        lines.append("[oan][vc2]sidechaincompress=threshold=0.03:ratio=6:attack=40:release=600:makeup=1[oand];")
        lines.append("[vc3][mduck][oand]amix=inputs=3:duration=longest:normalize=0,")
        lines.append("loudnorm=I=-16:TP=-1.5:LRA=11[aout]")
    elif keep_original:
        lines.append("[%s]volume=%.3f,atrim=0:%.3f,apad=whole_dur=%.3f[oan];"
                     % (audio_src, orig_vol, dur, dur))
        lines.append("[vc2][mduck][oan]amix=inputs=3:duration=longest:normalize=0,")
        lines.append("loudnorm=I=-16:TP=-1.5:LRA=11[aout]")
    else:
        # SUPPRESSED (professional default): the TTS re-narrates the whole
        # story, so the source narration is dropped - only the VO and the
        # ducked music bed remain.
        lines.append("[vc2][mduck]amix=inputs=2:duration=longest:normalize=0,")
        lines.append("loudnorm=I=-16:TP=-1.5:LRA=11[aout]")
    return "\n".join(lines)


def _movie_audio_chain(orig_idx, music_idx, dur, mus_vol,
                       mus_start=0.0, mus_fade_in=0.0, mus_fade_out=0.0):
    """Movie mix: the ORIGINAL movie audio IS the star (no TTS voice).

    The music bed is side-chain ducked under the movie audio (it only fills
    pauses and lifts the mood, it must never compete with the scene), then the
    bus is loudness-normalized for Shorts (I=-14 LUFS, TP=-1.5 dBTP).
    """
    mus_start = max(0.0, float(mus_start))
    mus_end = mus_start + float(dur)
    mus_parts = ["atrim=%.3f:%.3f" % (mus_start, mus_end),
                 "asetpts=PTS-STARTPTS",
                 "volume=%.3f" % mus_vol]
    if mus_fade_in and mus_fade_in > 0:
        mus_parts.append("afade=t=in:st=0:d=%.2f" % min(mus_fade_in, dur))
    if mus_fade_out and mus_fade_out > 0:
        mus_parts.append("afade=t=out:st=%.3f:d=%.2f"
                         % (max(0.0, dur - mus_fade_out), min(mus_fade_out, dur)))
    mus_parts.append("apad=whole_dur=%.3f[mus]" % dur)
    lines = ["[%d:a]" % music_idx + ",".join(mus_parts) + ";",
             "[%d:a]asplit=2[o1][o2];" % orig_idx,
             "[mus][o1]sidechaincompress=threshold=0.03:ratio=6:attack=20:"
             "release=350:makeup=1[mduck];",
             "[o2][mduck]amix=inputs=2:duration=longest:normalize=0,"
             "loudnorm=I=-14:TP=-1.5:LRA=11[aout]"]
    return "\n".join(lines)


def render_final_movie(seg, music, out_mp4, dur, fps=30, cuts=None,
                       layout="crop", mus_vol=0.11, mus_start=0.0,
                       mus_fade_in=1.0, mus_fade_out=2.0, brand=None,
                       effects=None):
    """CINEMATIC MOVIE EDIT render (vf_scenes window -> Short).

    One single ffmpeg pass, identity timeline preserved end-to-end:
      1. the window is split at the measured cut points (trim = frame exact,
         setpts restarts each segment so its zoompan `time` starts at 0);
      2. every segment gets a ZOOM-PUNCH (impact pop that decays in DECAY s -
         the velocity-edit feel) instead of one slow linear zoom;
      3. concat = the timeline is EXACTLY the sum of the segment durations,
         so captions burned afterwards (absolute times) can never drift;
      4. cinematic grade (color pop + vignette) on the concatenated stream;
      5. layout: 'crop' = full-bleed 9:16 center-crop (the movie-edit
         aesthetic) or 'blur' = blurred-bars composite;
      6. burned karaoke captions (captions.ass + fonts, same cwd contract as
         render_final);
      7. audio: original movie audio MAIN + ducked trending music bed.

    cuts: relative punch times (seconds) INSIDE the window, from
    vf_scenes.pick_cut_points. Points within 1.5 s of a neighbour are ignored.
    """
    seg = Path(seg)
    info = C.ffprobe(seg)
    if not info.get("has_video"):
        raise RuntimeError(
            "render REJECTED: %s has NO video stream" % seg)
    cuts = sorted(float(t) for t in (cuts or [])
                  if 1.0 < float(t) < dur - 1.0)
    spaced = []
    for t in cuts:
        if not spaced or t - spaced[-1] >= 1.5:
            spaced.append(t)
    cuts = spaced
    if effects is None:
        effects = {"saturation": 1.14, "contrast": 1.06, "vignette": True}
    sat = float(effects.get("saturation", 1.0) or 1.0)
    con = float(effects.get("contrast", 1.0) or 1.0)

    boundaries = [0.0] + cuts + [float(dur)]
    inputs = ["-i", seg.name]
    idx = 1
    if music:
        inputs += ["-i", Path(music).name]
        music_idx = idx
        idx += 1
    else:
        inputs += ["-f", "lavfi", "-t", "%.3f" % dur,
                   "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        music_idx = idx
        idx += 1
    brand_spec = None
    if brand:
        png_path, bx, by, bfade, bop = brand
        # same time-bound trick as render_final: an unbounded -loop 1 PNG
        # input makes the graph never EOF (encode runs forever).
        inputs += ["-loop", "1", "-t", "%.3f" % dur, "-i", Path(png_path).name]
        brand_spec = (idx, bx, by, bfade, bop)
        idx += 1

    # --- video: split -> punch -> concat -> grade -> layout -> captions ---
    # QA 2026-12-05 (same root causes as _shot_part):
    #  1. SAR normalize + 9:16 crop BEFORE the punch zoompan: zoompan scales
    #     its zoom window to the s= canvas aspect, so a 16:9 input became a
    #     HORIZONTALLY SQUASHED 9:16 frame ("faces squeezed together").
    #  2. fps BEFORE zoompan: zoompan re-stamps d=1 output at its fps option,
    #     so a 24/25 fps segment re-timed to 30 fps desynced the audio and
    #     froze the tail (measured freeze_start 7.97 s on a 10 s probe).
    #  3. effects['crop_x'] (vf_framing): smart 9:16 window onto the faces.
    cx = min(max(float((effects or {}).get("crop_x") or 0.5), 0.10), 0.90)
    W9 = "trunc(ih*9/16/2)*2"
    DECAY = 0.45            # punch decay seconds
    PUNCH = 0.16            # zoom pop amplitude at each cut point
    zexpr = ("zoompan=z='min(max(1.0+%.3f*(1-time/%.2f),1.0),1.5)':"
             "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
             "d=1:s=1080x1920:fps=%d" % (PUNCH, DECAY, fps))
    nseg = len(boundaries) - 1
    graph_parts = []
    graph_parts.append("".join(
        "[0:v]trim=start=%.3f:end=%.3f,setpts=PTS-STARTPTS,"
        "scale='trunc(iw*sar/2)*2':'ih',setsar=1,"
        "crop=w='%s':h='ih':x='trunc((iw-%s)*%.4f/2)*2',"
        "scale=1080:1920:flags=lanczos,cas=0.4,fps=%d[f%d];"
        "[f%d]%s[p%d];"
        % (boundaries[i], boundaries[i + 1], W9, W9, cx, fps, i, i, zexpr, i)
        for i in range(nseg)))
    graph_parts.append("".join("[p%d]" % i for i in range(nseg)) +
                       "concat=n=%d:v=1:a=0[zed];" % nseg)
    grade = "eq=saturation=%.3f:contrast=%.3f" % (sat, con)
    if effects.get("vignette"):
        grade += ",vignette=angle=PI/5"
    # NOTE: comp CONTINUES the [zg] chain (no leading label - a leading
    # '[zed]' would give the crop/split filter a SECOND input label and fail
    # with 'More input link labels specified for filter crop than it has
    # inputs: 2 > 1').
    if layout == "blur":
        comp = ("split=2[zb][zf];"
                "[zb]scale=108:192:force_original_aspect_ratio=increase,crop=108:192,"
                "boxblur=8:1,eq=brightness=-0.05,scale=1080:1920[bg];"
                "[zf]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,"
                "setsar=1[zcmp];")
    else:  # crop - full-bleed 9:16 (segments are already square-pixel 9:16,
           # the crop no-ops and cas restores the sharpness lost to scaling)
        comp = ("crop='min(iw,ih*9/16)':'min(ih,iw*16/9)',"
                "scale=1080:1920,cas=0.4,setsar=1[zcmp];")
    graph_parts.append("[zed]%s[zg];" % grade)
    graph_parts.append("[zg]" + comp)
    tail = "[zcmp]ass=captions.ass:fontsdir=fonts,fps=%d,setsar=1,format=yuv420p" % fps
    if brand_spec:
        bidx, bx, by, bfade, bop = brand_spec
        tail = ("[zcmp]ass=captions.ass:fontsdir=fonts,fps=%d,setsar=1[zcap];"
                "[%d:v]format=rgba,fade=t=in:st=0.15:d=%.2f:alpha=1,"
                "colorchannelmixer=aa=%.2f[brandwm];"
                "[zcap][brandwm]overlay=x='%s':y=%s:format=auto,"
                "format=yuv420p" % (fps, bidx, bfade, bop, bx, by))
    graph_parts.append(tail + "[vout];")
    graph = "\n".join(graph_parts) + "\n" + _movie_audio_chain(
        0, music_idx, dur, mus_vol, mus_start=mus_start,
        mus_fade_in=mus_fade_in, mus_fade_out=mus_fade_out)
    fc = Path(seg.parent) / "fc_movie.txt"
    fc.write_text(graph, encoding="utf-8")
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"] + inputs + [
        "-filter_complex_script", fc.name,
        "-map", "[vout]", "-map", "[aout]",
        # FINAL DELIVERY PASS: preset medium + CRF 19 (YouTube re-encodes
        # every upload - 2026 research: feed it 10+ Mbps 1080p to keep the
        # detail; veryfast at CRF 20 shipped visibly soft frames).
        "-c:v", "libx264", "-preset", "medium", "-crf", "19",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart", "-r", str(fps), "-t", "%.3f" % dur,
        Path(out_mp4).name,
    ]
    C.must_run(cmd, cwd=str(seg.parent), capture=True, timeout=3600)
    # ffmpeg ran with cwd=seg.parent and the OUTPUT BASENAME, so the real
    # file lives in seg.parent regardless of how out_mp4 was spelled
    # (a relative probe from the caller's cwd reported no-video and false-
    # rejected a SUCCESSFUL render - local smoke test 2026-12-02).
    out_real = Path(seg.parent) / Path(out_mp4).name
    info = C.ffprobe(out_real)
    if not info.get("has_video"):
        raise RuntimeError("render_final_movie produced NO video stream")
    return out_mp4


# ------------------------------------------------------------- montage mode --
# MONTAGE RENDERER (quality overhaul): beat-locked multi-shot edit modeled on
# measured MONTAGEM-style reference shorts (output/ref_analysis.json): 20+
# different film moments, accelerating arc, slow-motion peaks, BLACK section
# separators (the reference uses cut-to-black, never white flashes), impact
# shake, color grade, a zooming end card, and music as the CARRIER (sidechain
# ducked under the original movie audio, loudness-normalized to -14 LUFS).

V_W, V_H = 1080, 1920

# DIALOGUE-FIRST MONTAGE MIX (user directive 2026-12: "le song ferme la voix
# des personnages"): the movie's own dialogue is the programme, the trending
# song is a BED. Measured broadcast practice puts music 10-15 dB under
# dialogue; the old chain ran the bed at 0.85 against movie audio at 0.95 and
# let sidechaincompress ride on top, so the song masked every line.
MONTAGE_MUSIC_BED = 0.30      # -10.5 dB: audible bed, never the lead
MONTAGE_COMP_THR = -24.0      # dB: upward compression threshold on dialogue
MONTAGE_COMP_RATIO = 2.2
MONTAGE_COMP_MAKEUP = 1.5     # +3.5 dB lift for quiet film dialogue
MONTAGE_DUCK_THR = 0.02       # -34 dBFS sidechain key threshold
MONTAGE_DUCK_RATIO = 8.0
MONTAGE_TARGET_LUFS = -14.0   # delivery level; the STYLE pass owns -9.7
# CLIP-TO-EDIT drop: the film's voices stop on the drop boundary and the
# track jumps from the bed (MONTAGE_MUSIC_BED) to the LEAD. The target is an
# ABSOLUTE gain so the step stays identical if the bed level is retuned:
# 0.85 = -1.4 dBFS, ~+19 dB over a -10.5 dB bed.
MONTAGE_DROP_LEVEL = 0.85


def _montage_drop_gain(mus_vol=MONTAGE_MUSIC_BED):
    """Multiplier lifting the bed to MONTAGE_DROP_LEVEL at the drop."""
    return MONTAGE_DROP_LEVEL / max(0.01, float(mus_vol))


def _measure_mix_i(inputs, audio_lines, timeout=900):
    """Integrated loudness of the REAL montage mix, decoded only.

    The same audio filter lines that will feed the encode are run to the null
    muxer with ebur128 appended: no video decode, no encode, ~1 s for a 50 s
    Short. The old chain handed the job to loudnorm blind, and its dynamic
    mode is what flattened LRA 12.1 -> 2.6 on the delivered file: it had to
    make up +12 dB under a 0 dBTP ceiling and squashed the quiet half of the
    edit into the loud one. A measured constant gain cannot do that.

    Returns the integrated loudness (LUFS) or None when unmeasurable.
    """
    graph = ";".join(audio_lines) + ";[mix]ebur128=peak=true[am]"
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-nostdin"] \
        + list(inputs) + ["-filter_complex", graph, "-map", "[am]",
                          "-f", "null", "-"]
    code, out = C.run(cmd, capture=True, timeout=timeout)
    if code != 0:
        C.log("[montage] mix loudness probe failed (exit %s)" % code)
        return None
    import vf_style as ST
    i, _tp, _lra = ST.parse_ebur128(out or "")
    return i


def _montage_audio_filters(mus_vol=MONTAGE_MUSIC_BED, norm=True, gain_db=None,
                           drop_t=None):
    """Dialogue-first filter lines for the montage final pass.

    Bus layout (stable labels - the mix is verified by rendering each bus):
      [0:a] dialogue -> [dlg]  (upward compression lifts quiet film speech)
      [1:a] music    -> [mm]   (bed level, MONTAGE_MUSIC_BED)
      [duck]         = music bed after sidechaincompress keyed on dialogue
      [aout]         = dialogue + ducked bed, limiter, loudness target

    `drop_t` (clip_to_edit) cuts the film track to SILENCE at that output
    second and steps the music from the bed to MONTAGE_DROP_GAIN: the drop
    is the music taking over, so the voices must not ride through it. The
    sidechain key goes silent with them, so the bed is unducked from there.

    `norm=False` keeps the raw sum (no loudnorm) so a test can render each
    contribution separately and measure the real voice/music offset.
    """
    d = None if drop_t is None else max(0.0, float(drop_t))
    drop_gain = _montage_drop_gain(mus_vol)
    if d is None:
        music_lines = [
            "[1:a]aresample=48000,aformat=channel_layouts=stereo,"
            "volume=%.3f[mm]" % float(mus_vol)]
    else:
        # two gated stages: BED before the drop, DROP_GAIN after it
        music_lines = [
            "[1:a]aresample=48000,aformat=channel_layouts=stereo[mus0]",
            "[mus0]volume=volume=%.3f:enable='lt(t,%.3f)'[mb]"
            % (float(mus_vol), d),
            "[mb]volume=volume=%.3f:enable='gte(t,%.3f)'[mm]"
            % (drop_gain, d)]
    lines = music_lines + [
        "[0:a]aresample=48000,aformat=channel_layouts=stereo,"
        "asplit=2[ma][msc]",
        "[ma]acompressor=threshold=%.1fdB:ratio=%.2f:attack=8:release=180:"
        "makeup=%.2f[dlg0]" % (MONTAGE_COMP_THR, MONTAGE_COMP_RATIO,
                               MONTAGE_COMP_MAKEUP),
        "[dlg0]volume=volume=0:enable='gte(t,%.3f)'[dlg]" % d
        if d is not None else "[dlg0]anull[dlg]",
        "[msc]volume=1.0[dkey]",
        "[mm][dkey]sidechaincompress=threshold=%.3f:ratio=%.1f:attack=8:"
        "release=320:makeup=1[duck]" % (MONTAGE_DUCK_THR,
                                        MONTAGE_DUCK_RATIO),
        "[dlg][duck]amix=inputs=2:duration=first:normalize=0[mix]",
    ]
    if norm:
        if gain_db is None:
            # legacy fallback: only when the mix could not be measured
            lines.append("[mix]alimiter=limit=0.95,loudnorm=I=-14:TP=-1.3:LRA=9,"
                         "aresample=48000[aout]")
        else:
            lines.append("[mix]volume=%.2fdB,alimiter=limit=0.95,"
                         "aresample=48000[aout]" % float(gain_db))
    return lines


def _bold_font(fonts_dir):
    """Best bold font file in fonts_dir (Montserrat Bold preferred)."""
    import glob
    d = str(fonts_dir)
    cands = sorted(glob.glob(d + "/*.ttf") + glob.glob(d + "/*.otf"))
    if not cands:
        return None
    for c in cands:
        if "bold" in c.lower() or "black" in c.lower():
            return c
    return cands[0]


def render_outro_card(text, out_png, fonts_dir, accent="#E8B23A", cta=None):
    """End card 1080x1920 NATIF, layout professionnel (standards end-card
    2026: hierarchie eyebrow -> titre -> accent -> marque -> 1 seul CTA ;
    le CTA par defaut est l'ABONNEMENT (objectif chaine : "pousse les gens
    a s'abonner") - recherche 2026 : un seul CTA precis dans les 3 dernieres
    secondes, jamais au debut ;
    tout le contenu dans la safe-zone Shorts, centre-haut y~450-1250, rien
    sous y=1490 (bas 430 px = handle/titre/description UI) ; rendu SANS
    upscale ni recadrage (l'ancien chemin 1350x2400 + zoompan floutait et
    rognait la carte). Animation = fade-in seulement (l'echelle/zoom est
    faite dans _card_part)."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    SS = 2  # supersample x2 for crisp type
    W, H = V_W * SS, V_H * SS
    # fond cinema : degrade vertical tres sombre + halo radial discret
    img = Image.new("RGB", (W, H), (7, 7, 9))
    d0 = ImageDraw.Draw(img)
    for yy in range(H):
        k = yy / max(1, H - 1)
        d0.line([(0, yy), (W, yy)],
                fill=(int(12 - 6 * k), int(12 - 6 * k), int(16 - 7 * k)))
    halo = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    hd = ImageDraw.Draw(halo)
    hd.ellipse([W // 2 - int(W * 0.52), int(H * 0.30),
                W // 2 + int(W * 0.52), int(H * 0.78)],
               fill=_hex_rgba_tuple(accent, 26))
    halo = halo.filter(ImageFilter.GaussianBlur(160))
    img = Image.alpha_composite(img.convert("RGBA"), halo)

    ttf = _bold_font(fonts_dir)
    text = (text or "THE EDIT").upper().strip()
    max_w = int(W * 0.84)
    fsize = 170 * SS
    if ttf:
        while fsize >= 92 * SS:
            font = ImageFont.truetype(ttf, fsize)
            lines = _wrap_upper(ImageDraw.Draw(img), text, font, max_w)
            if len(lines) <= 3:
                break
            fsize -= 12 * SS
        font = ImageFont.truetype(ttf, fsize)
    else:
        font = ImageFont.load_default()
        lines = _wrap_upper(ImageDraw.Draw(img), text, font, max_w)
    dummy = ImageDraw.Draw(img)
    heights = []
    for ln in lines:
        b = dummy.textbbox((0, 0), ln, font=font)
        heights.append(b[3] - b[1])
    line_h = max(heights) if heights else fsize
    gap = int(fsize * 0.16)
    block_h = len(lines) * line_h + (len(lines) - 1) * gap

    # ---- layout (coordonnees SS, y cible dans la zone optimale 400-1100) ----
    eyebrow = "FROM THE MOVIE"
    ey_size = 38 * SS
    ey_font = (ImageFont.truetype(ttf, ey_size) if ttf
               else ImageFont.load_default())
    ey_track = int(6 * SS)
    bar_w, bar_h = 260 * SS, 6 * SS
    brand_size = 46 * SS
    brand_font = (ImageFont.truetype(ttf, brand_size) if ttf
                  else ImageFont.load_default())
    brand_track = int(4 * SS)
    cta_size = 32 * SS
    cta_font = (ImageFont.truetype(ttf, cta_size) if ttf
                else ImageFont.load_default())
    # v5.1-viralite : le seul CTA de la carte pousse l'ABONNEMENT (la
    # recherche 2026 montre qu'un CTA unique et precis surprime les listes ;
    # l'ancien 'Watch the full movie - link in description' envoyait hors
    # de la chaine au moment le plus engage de la video).
    cta_txt = (cta or "Subscribe - the next scene is even crazier")

    stack = (ey_size + 56 * SS + block_h + 52 * SS + bar_h
             + 74 * SS + brand_size + 46 * SS + cta_size)
    y = int(H * 0.34) - stack // 2          # centre du bloc ~ y=653 (zone 400-1100)
    y = max(int(H * 0.135), y)              # jamais au-dessus de la safe-zone
    def _center_text(dd, yy, txt, fnt, fill, track=0, glow_layer=None):
        widths = [dd.textlength(ch, font=fnt) for ch in txt]
        total = sum(widths) + track * max(0, len(txt) - 1)
        x = (W - total) // 2
        if glow_layer is not None:
            gd2 = ImageDraw.Draw(glow_layer)
            xx = x
            for ch, wch in zip(txt, widths):
                gd2.text((xx, yy), ch, font=fnt, fill=fill)
                xx += wch + track
            return
        for ch, wch in zip(txt, widths):
            dd.text((x, yy), ch, font=fnt, fill=fill)
            x += wch + track
        return total

    # eyebrow (accent, letter-spaced)
    _center_text(dummy, y, eyebrow, ey_font,
                 _hex_rgba_tuple(accent, 235), ey_track)
    y += ey_size + 56 * SS
    # glow doux du titre (derriere le texte blanc, discret)
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    for i, ln in enumerate(lines):
        b = dummy.textbbox((0, 0), ln, font=font)
        gx = (W - (b[2] - b[0])) // 2 - b[0]
        gy = y + i * (line_h + gap) - b[1]
        gd = ImageDraw.Draw(glow)
        gd.text((gx, gy), ln, font=font, fill=_hex_rgba_tuple(accent, 60))
    glow = glow.filter(ImageFilter.GaussianBlur(14 * SS))
    img = Image.alpha_composite(img, glow)
    dummy = ImageDraw.Draw(img)
    # titre blanc, contour fin anti-halo
    for i, ln in enumerate(lines):
        b = dummy.textbbox((0, 0), ln, font=font)
        x = (W - (b[2] - b[0])) // 2 - b[0]
        yy = y + i * (line_h + gap) - b[1]
        dummy.text((x, yy), ln, font=font, fill=(245, 245, 248, 255),
                   stroke_width=max(1, SS), stroke_fill=(8, 8, 10, 200))
    y += block_h + 52 * SS
    # barre accent
    dummy.rounded_rectangle([(W - bar_w) // 2, y, (W + bar_w) // 2, y + bar_h],
                            radius=bar_h // 2, fill=_hex_rgba_tuple(accent, 255))
    y += bar_h + 74 * SS
    # marque : QUICKCUT blanc + CINEMA accent (lockup identique au watermark)
    words = _brand_split()
    bx_total = 0
    for seg, col in words:
        widths = [dummy.textlength(ch, font=brand_font) for ch in seg]
        bx_total += sum(widths) + brand_track * max(0, len(seg) - 1)
    bx = (W - bx_total) // 2
    for seg, col in words:
        for ch in seg:
            dummy.text((bx, y), ch, font=brand_font, fill=col)
            bx += dummy.textlength(ch, font=brand_font) + brand_track
    y += brand_size + 46 * SS
    # UN seul CTA, gris neutre, discret
    _center_text(dummy, y, cta_txt, cta_font, (168, 168, 178, 235))

    img = img.convert("RGB").resize((V_W, V_H), Image.LANCZOS)
    out_png = Path(out_png)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(out_png))
    return out_png


def _hex_rgba_tuple(hexcolor, alpha):
    h = (hexcolor or "").strip().lstrip("#")
    if len(h) != 6:
        h = "E8B23A"
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)) + (alpha,)


def _brand_split():
    """Lockup marque 2 tons : dernier mot en accent or, le reste en blanc."""
    try:
        import vf_config
        name = (vf_config.load_config()["brand"].get("channel_name")
                or "QuickCut Cinema")
    except Exception:  # noqa: BLE001
        name = "QuickCut Cinema"
    name = " ".join(name.split())
    words = name.split(" ")
    if len(words) < 2:
        return [(name.upper(), (245, 245, 248, 255))]
    white = " ".join(words[:-1]).upper()
    gold = words[-1].upper()
    return [(white, (245, 245, 248, 255)),
            ("  " + gold, (232, 178, 58, 255))]


def _wrap_upper(draw, text, font, max_w):
    words = text.split()
    lines, cur = [], ""
    for w in words:
        cand = (cur + " " + w).strip()
        b = draw.textbbox((0, 0), cand, font=font)
        if b[2] - b[0] > max_w and cur:
            lines.append(cur)
            cur = w
        else:
            cur = cand
    if cur:
        lines.append(cur)
    return lines or [text]


def _shot_part(src, sh, idx, parts_dir, fps, grade):
    """One montage shot -> uniform part (1080x1920/30fps h264+aac).
    Speed ramp (slowmo_mode: off=dup/drop | blend | mci), zoompan zoom
    in/out, decaying impact shake, color grade, exact display duration."""
    speed = float(sh.get("speed") or 1.0)
    disp = float(sh["display"])
    span = float(sh["src_end"]) - float(sh["src_start"])
    frames = max(2, int(disp * fps))
    zdir = sh.get("zoom_dir") or "in"
    if zdir == "in":
        zexpr = "min(1.0+%.7f*on,1.12)" % (0.12 / frames)
    else:
        zexpr = "max(1.12-%.7f*on,1.0)" % (0.12 / frames)
    # GEOMETRY FIRST: crop+scale the raw decode to the output canvas BEFORE
    # any retiming filter. minterpolate is single-threaded and notoriously
    # slow (web research 2026-12: "1 frame per second" reports, 4K takes
    # hours; it killed CI runs 46914580688 + 46946309626 on 4K trailers).
    # Retiming on the 1350x2400 canvas keeps the tiny CI runner inside the
    # per-part budget.
    #
    # SAR NORMALIZE (QA 2026-12-05): anamorphic masters (SAR!=1, commit
    # f4907db proved they occur) were cropped by STORED width -> faces
    # squeezed. Square-pixel rescale first, THEN the 9:16 crop.
    # SMART CROP (vf_framing): the crop window is moved horizontally onto
    # the faces (pro 16:9->9:16 reframe standard); a blind center crop cut
    # off-center faces at the frame edge. sh['crop_x'] is normalized 0..1.
    #
    # fps=%d BEFORE setpts/zoompan (THE A/V-sync fix, web-documented):
    # zoompan re-stamps every input frame at its fps option. A 24/25 fps
    # source fed straight into zoompan(fps=30) produced 30/24 = 1.25x
    # video speed while audio stayed 1.0x -> progressive desync (the
    # "song sounds detached from the picture" complaint) AND a shorter
    # video stream than its audio -> the concat demuxer froze the last
    # frames (measured freeze_start 7.97 s on a 10 s probe). Normalizing
    # the frame rate FIRST makes output duration = frames/30 exactly.
    cx = min(max(float(sh.get("crop_x") or 0.5), 0.10), 0.90)
    W9 = "trunc(ih*9/16/2)*2"
    vf = ["scale='trunc(iw*sar/2)*2':'ih',setsar=1",
          "crop=w='%s':h='ih':x='trunc((iw-%s)*%.4f/2)*2'" % (W9, W9, cx),
          "scale=1350:2400:flags=lanczos",
          "cas=0.4",
          "fps=%d" % fps]
    if abs(speed - 1.0) > 0.01:
        vf.append("setpts=PTS/%.4f" % speed)
        mode = str((grade or {}).get("slowmo_mode") or "off").strip().lower()
        if speed < 0.95 and mode == "blend":
            vf.append("minterpolate=fps=%d:mi_mode=blend" % fps)
        elif speed < 0.95 and mode == "mci":
            vf.append("minterpolate=fps=%d:mi_mode=mci:mc_mode=aobmc:"
                      "vsbmc=1:me=epzs" % fps)
        else:
            # DEFAULT (CI-proven, ffmpeg wiki standard): setpts + fps
            # duplicate/drop - now in BOTH directions (dup for slow-mo,
            # drop for the 1.35x build) so the zoompan input frame count
            # always equals display*fps and no clone tail is needed.
            # Mild judder at 0.65x, ZERO timeout risk.
            vf.append("fps=%d" % fps)
    vf.append("zoompan=z='%s':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s=%dx%d:fps=%d"
              % (zexpr, V_W, V_H, fps))
    if sh.get("shake"):
        vf.append("crop=%d:%d:x='8+8*sin(2*PI*9*t)*exp(-5*t)':y='6+6*sin(2*PI*13*t+1.3)*exp(-5*t)'"
                  % (V_W - 16, V_H - 16))
        vf.append("scale=%d:%d" % (V_W, V_H))
    sat = float(grade.get("saturation", 1.15)) if grade else 1.15
    con = float(grade.get("contrast", 1.06)) if grade else 1.06
    # REFERENCE SIGNATURE (measured on h1k5iG9UIHc): the climax/outro sections
    # collapse to near-B&W (mean saturation 0.133 -> 0.017) while the intro
    # stays colorful. The PEAK shots therefore get a desaturated "monument"
    # grade; every other role keeps the cinematic grade.
    if str(sh.get("role") or "") == "peak":
        sat = float(grade.get("peak_saturation", 0.18)) if grade else 0.18
        con = min(1.10, con + 0.04)      # crush the contrast a touch harder
    vf.append("eq=saturation=%.2f:contrast=%.2f" % (sat, con))
    if grade and grade.get("vignette", True):
        vf.append("vignette=PI/7")
    if sh.get("flash"):
        # RAPID-FIRE OUTRO signature (pro research <1 s cuts): a 0.10 s white
        # flash-in lands AFTER the grade and BEFORE tpad - a white cloned
        # tail would bloom across the cut into the next shot.
        vf.append("fade=t=in:st=0:d=0.10:color=white")
    if idx == 0:
        vf.append("fade=t=in:st=0:d=0.20")
    # grid-fit can grow a shot's display by up to the snap tolerance; clone
    # the last frame so the video stream always covers the audio duration
    # (the concat demuxer misaligns parts with mismatched A/V lengths).
    vf.append("tpad=stop_mode=clone:stop_duration=1.5")
    # LAST filter before encode: upstream crop re-writes SAR to preserve DAR
    # on anamorphic masters -> part ships 404:405 pixels, faces pinched at
    # concat. Force square pixels as the terminal operation.
    vf.append("setsar=1")
    af = []
    _retime = abs(speed - 1.0) > 0.01
    if _retime:
        af.append("atempo=%.4f" % speed)
    af += ["aresample=48000", "atrim=0:%.3f" % disp]
    if not _retime:
        # ROOT CAUSE of CI timeouts (bisect on ffmpeg 8.0.1, 2026-12-02):
        # apad AFTER atempo is pathologically slow - 90 s to pad 2.2 s of
        # audio (any tempo rate); without atempo apad is 2 s, without apad
        # the atempo chain is 2 s. Fixed in 8.1, runner still ships 8.0.1.
        # The retimed chain already lands on span/speed = display, so skip
        # the pad there; a few ms of tail silence at worst.
        af.append("apad=whole_dur=%.3f" % disp)
    af.append("volume=0.92")
    out = parts_dir / ("shot_%02d.mp4" % idx)
    # -t BEFORE -i bounds the INPUT decode. With setpts+minterpolate the
    # filter delays output emission, so an output-side -t never fires and
    # the decoder runs to EOF (CI run 46914580688 attempt 1: 900 s timeout
    # on ONE 2.2 s slow-mo part of a 4K trailer).
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-ss", "%.3f" % sh["src_start"], "-t", "%.3f" % span,
           "-i", str(src),
           "-vf", ",".join(vf),
           "-af", ",".join(af),
           "-r", str(fps), "-c:v", "libx264", "-preset", "veryfast",
           "-crf", "17", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
           "-t", "%.3f" % disp, str(out)]
    # 240 s per part (was 900): parts are seconds of work; anything longer
    # means the optional interpolation filter wedged -> the caller falls
    # back to the dup/drop chain instead of killing the whole run.
    C.must_run(cmd, capture=True, timeout=240)
    return out


def _black_part(seconds, idx, parts_dir, fps):
    out = parts_dir / ("black_%02d.mp4" % idx)
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-f", "lavfi", "-i", "color=c=black:s=%dx%d:r=%d"
           % (V_W, V_H, fps),
           "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
           "-t", "%.3f" % seconds,
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "17",
           "-pix_fmt", "yuv420p", "-r", str(fps),
           "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
           "-shortest", str(out)]
    C.must_run(cmd, capture=True, timeout=600)
    return out


def _card_part(card_png, seconds, idx, parts_dir, fps):
    # La carte est generee NATIVEMENT en 1080x1920 : AUCUN upscale (1350x2400
    # floutait le texte) ni zoompan (rognait les bords -> "image pas propre").
    # Animation pro : fade-in 0.5 s (~15 frames), tenue stable, fade-out court.
    out = parts_dir / ("card_%02d.mp4" % idx)
    vf = ("fade=t=in:st=0:d=0.50,"
          "fade=t=out:st=%.2f:d=0.45" % max(0.6, seconds - 0.5))
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-loop", "1", "-i", str(card_png),
           "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
           "-vf", vf, "-t", "%.3f" % seconds,
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "17",
           "-pix_fmt", "yuv420p", "-r", str(fps),
           "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
           "-shortest", str(out)]
    C.must_run(cmd, capture=True, timeout=900)
    return out


def extract_outro_stills(src, times, out_dir, cx_list=None):
    """Grab single 9:16 cover-cropped frames of THIS movie at the times.

    The outro transitions must show real images of the film the Short just
    played (user spec), never stock cards. Cover-fit = scale to cover
    V_W x V_H then smart-crop: no distortion, full frame.
    cx_list: optional per-still normalized x-centers (vf_framing.smart_x) so
    the outro frames frame the SAME subject the scene framed, not a blind
    center crop.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    files = []
    for i, t in enumerate(times or []):
        p = out_dir / ("outro_still_%02d.png" % i)
        _cl = list(cx_list or [])
        cx = min(max(float(_cl[i]) if i < len(_cl) else 0.5, 0.10), 0.90)
        # SAR normalize (anamorphic masters squashed faces) + smart x-crop
        vf = ("scale='trunc(iw*sar/2)*2':'ih',setsar=1,"
              "scale=%d:%d:force_original_aspect_ratio=increase:flags=lanczos,"
              "crop=%d:%d:x='trunc((iw-%d)*%.4f/2)*2'"
              % (V_W, V_H, V_W, V_H, V_W, cx))
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
               "-ss", "%.3f" % float(t), "-i", str(src),
               "-frames:v", "1", "-vf", vf, str(p)]
        C.must_run(cmd, capture=True, timeout=300)
        files.append(p)
    return files


def render_outro_stills(stills, card_png, out_mp4, fps=30,
                        still_seconds=1.2, xfade=0.6, card_seconds=3.0,
                        music=None, music_skip=0.0):
    """Vertical outro: still -> still -> ... -> title card, cross-faded.

    Segments carry NO audio; when `music` is given the SONG CONTINUES over
    the outro (resumed at track position music_skip, i.e. exactly where the
    main section left it) with a 1.2 s fade-out - the professional ending.
    QA 2026-12-05: the old silent pad (append_outro apad) made every outro
    sound like the video died before the song.
    """
    stills = [Path(s) for s in (stills or []) if Path(s).exists()]
    card_png = Path(card_png)
    if not card_png.exists():
        raise RuntimeError("outro render REJECTED: title card missing")
    if not stills:
        raise RuntimeError("outro render REJECTED: no still frames")
    each = max(0.6, float(still_seconds))
    xf = max(0.2, min(float(xfade), each * 0.8))
    parts_dir = Path(out_mp4).parent / "outro_parts"
    parts_dir.mkdir(parents=True, exist_ok=True)
    parts = []
    for i, s in enumerate(stills):
        p = parts_dir / ("st_%02d.mp4" % i)
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
               "-loop", "1", "-i", str(s),
               "-vf", "scale=%d:%d,format=yuv420p,fps=%d" % (V_W, V_H, fps),
               "-t", "%.3f" % (each + xf),
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "17",
               "-r", str(fps), str(p)]
        C.must_run(cmd, capture=True, timeout=600)
        parts.append(p)
    card_part = _card_part(card_png, card_seconds + xf, len(parts),
                           parts_dir, fps)
    parts.append(card_part)
    # xfade chain: offset_k = k * each (each visible still lives `each` s,
    # consecutive parts overlap by `xf`; the card part was rendered
    # card_seconds + xf long so it survives its own overlap).
    fc = []
    for k in range(1, len(parts)):
        prev_in = "0:v" if k == 1 else "x%d" % (k - 1)
        fc.append("[%s][%d:v]xfade=transition=fade:duration=%.2f:offset=%.2f[x%d]"
                  % (prev_in, k, xf, k * each, k))
    cmd = (["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
           + sum([["-i", str(p)] for p in parts], [])
           + ["-filter_complex", ";".join(fc),
              "-map", "[x%d]" % (len(parts) - 1),
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "17",
              "-pix_fmt", "yuv420p", "-r", str(fps), str(out_mp4)])
    C.must_run(cmd, capture=True, timeout=900)
    # SONG CONTINUATION over the outro (never a dead ending): resume the
    # track at music_skip (= music_start + main duration), fade out 1.2 s.
    # Cosmetic step - on failure the (silent) outro still ships.
    if music and Path(music).exists():
        try:
            dur = float(C.ffprobe(out_mp4).get("duration") or 0.0)
            if dur > 0.5:
                muxed = Path(out_mp4).with_name("outro_mus.mp4")
                mcmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-i", str(out_mp4),
                        "-ss", "%.3f" % max(0.0, float(music_skip)),
                        "-i", str(music),
                        "-map", "0:v", "-map", "1:a",
                        "-af", "aresample=48000,atrim=0:%.3f,"
                               "afade=t=out:st=%.3f:d=1.2"
                               % (dur, max(0.0, dur - 1.2)),
                        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                        "-ar", "48000", "-ac", "2", "-t", "%.3f" % dur,
                        str(muxed)]
                C.must_run(mcmd, capture=True, timeout=600)
                info = C.ffprobe(muxed)
                if info.get("has_audio"):
                    Path(out_mp4).unlink(missing_ok=True)
                    muxed.rename(out_mp4)
                    C.log("[outro] music bed resumed @%.1fs over %.1fs outro"
                          % (float(music_skip), dur))
        except Exception as exc:  # noqa: BLE001
            C.log("[outro] music mux failed (%s) -> silent outro"
                  % str(exc)[:140])
    return Path(out_mp4)


def append_outro(main_mp4, outro_mp4, out_mp4, fps=30):
    """Concat main Short + outro, padding the main audio to cover it.

    Robuste contre les incompatibilites de proprietes (CI run 47490854457 :
    source anamorphique -> SAR/resolution incompatibles entre main et outro
    -> ffmpeg 'Error reinitializing filters!' exit 234 sur 3 tentatives).
    Les DEUX chaines video sont normalisees aux dimensions/fps exacts du
    main (SAR force a 1), l'audio est garanti (anullsrc si le main n'en a
    pas). Si le concat echoue encore, la video principale est rendue
    TELLE QUELLE (un outro est cosmétique : jamais une Short rendu perdu
    pour lui).
    """
    main_mp4 = Path(main_mp4)
    main_info = C.ffprobe(main_mp4)
    out_info = C.ffprobe(outro_mp4)
    total = (float(main_info.get("duration") or 0.0)
             + float(out_info.get("duration") or 0.0))
    if total <= 0.0:
        raise RuntimeError("outro append REJECTED: zero-length input")
    w = int(main_info.get("width") or 1080)
    h = int(main_info.get("height") or 1920)
    if w % 2:
        w += 1
    if h % 2:
        h += 1
    vchain = (["[0:v]setsar=1[n0];",
               "[1:v]scale=%d:%d:force_original_aspect_ratio=increase:flags=lanczos,"
               "crop=%d:%d,setsar=1,fps=%s,format=yuv420p[n1];"
               "[n0][n1]concat=n=2:v=1:a=0[vout];" % (w, h, w, h, fps)])
    main_dur = float(main_info.get("duration") or 0.0)
    if out_info.get("has_audio"):
        # OUTRO WITH ITS OWN MUSIC BED (QA 2026-12-05): apad used to fill the
        # outro with SILENCE - a dead ending. Concat the real audio instead:
        # main audio (trimmed to main video length) + outro bed, then pad.
        achain = ("[0:a]aresample=48000,aformat=channel_layouts=stereo,"
                  "atrim=0:%.3f,asetpts=PTS-STARTPTS[am0];"
                  "[1:a]aresample=48000,aformat=channel_layouts=stereo,"
                  "atrim=0:%.3f,asetpts=PTS-STARTPTS[am1];"
                  "[am0][am1]concat=n=2:v=0:a=1,apad=whole_dur=%.3f[aout]"
                  % (max(0.2, main_dur), max(0.2, total - main_dur), total))
    elif main_info.get("has_audio"):
        achain = "[0:a]aresample=48000,apad=whole_dur=%.3f[aout]" % total
    else:
        achain = "anullsrc=r=48000:cl=stereo,atrim=0:duration=%.3f[aout]" % total
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-i", str(main_mp4), "-i", str(outro_mp4),
           "-filter_complex", "".join(vchain) + achain,
           "-map", "[vout]", "-map", "[aout]",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "17",
           "-pix_fmt", "yuv420p", "-r", str(fps),
           "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
           "-t", "%.3f" % total, str(out_mp4)]
    try:
        C.must_run(cmd, capture=True, timeout=900)
        return Path(out_mp4)
    except Exception as exc:
        C.log("[outro] concat KO (%s) -> livraison SANS outro : %s"
              % (str(exc)[:200], main_mp4))
        return main_mp4


def render_final_edit(src, shots, music, music_offset, out_mp4, fps=30,
                      brand=None, ass_path=None, card_png=None,
                      card_seconds=3.0, grade=None):
    """Assemble the montage: per-shot parts -> concat copy -> final pass with
    ducked music, brand watermark, hook captions and the end card.
    Returns out_mp4. Raises on any part failure (fail-closed, like the rest
    of the pipeline)."""
    # CI run 46914580688 (attempts 2+3): the final pass runs with cwd=out
    # dir, so repo-relative inputs resolved to out/<id>/output/<id>/... and
    # died with 'No such file or directory'. Resolve EVERY final-pass path
    # to ABSOLUTE before building the command.
    out_mp4 = Path(out_mp4).resolve()
    music = Path(music).resolve() if music else None
    parts_dir = out_mp4.parent / "parts"
    parts_dir.mkdir(exist_ok=True)
    part_files = []
    for i, sh in enumerate(shots):
        if float(sh.get("lead_black") or 0.0) > 0.01:
            part_files.append(_black_part(float(sh["lead_black"]), i,
                                          parts_dir, fps))
        _mode = str((grade or {}).get("slowmo_mode") or "off").strip().lower()
        try:
            part_files.append(_shot_part(src, sh, i, parts_dir, fps, grade))
        except RuntimeError as exc:
            if "command failed (exit" not in str(exc):
                raise
            # Interpolation is an OPT-IN nicety, never a run-killer: re-render
            # this one part without it and keep the pipeline alive.
            if _mode not in ("", "off"):
                C.log("[montage] part %d slowmo '%s' failed (%s) -> fallback dup/drop"
                      % (i, _mode, str(exc)[:90]))
                g2 = dict(grade or {})
                g2["slowmo_mode"] = "off"
                try:
                    part_files.append(_shot_part(src, sh, i, parts_dir, fps, g2))
                    continue
                except RuntimeError as exc2:
                    exc = exc2
            # Last resort: plain speed-1.0 cut of the display duration
            # (no setpts, no atempo - the CI-proven fast path). A part can
            # never kill the whole run.
            C.log("[montage] part %d failed (%s) -> fallback speed=1.0"
                  % (i, str(exc)[:90]))
            g3 = dict(sh)
            g3["speed"] = 1.0
            g3["src_end"] = float(sh["src_start"]) + float(sh["display"])
            part_files.append(_shot_part(src, g3, i, parts_dir, fps,
                                         dict(grade or {}, slowmo_mode="off")))
    if card_png and Path(card_png).exists():
        part_files.append(_card_part(card_png, card_seconds,
                                     len(shots), parts_dir, fps))
    if not part_files:
        raise RuntimeError("montage: no parts rendered")

    # the concat demuxer resolves relative entries against the LIST file's
    # own directory - keep the list INSIDE parts_dir (a parent-dir list once
    # pointed at non-existent bare names).
    lst = parts_dir / "list.txt"
    lst.write_text("".join("file '%s'\n" % p.name for p in part_files),
                   encoding="utf-8")
    montage = out_mp4.parent / "montage_raw.mp4"
    C.must_run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(lst),
                "-c", "copy", str(montage)], capture=True, timeout=600)

    total = sum(float(s.get("lead_black") or 0.0) + float(s["display"])
                for s in shots) + (card_seconds if card_png else 0.0)
    # CLIP-TO-EDIT: the film's voices stop on the FIRST drop cut and the beat
    # takes over. The boundary is read from the REAL displays (the beat-snap
    # rewrote them), so the audio cut can never drift from the picture cut.
    drop_t = None
    if any(str(s.get("role")) == "drop" for s in shots):
        acc = 0.0
        for s in shots:
            if str(s.get("role")) == "drop":
                drop_t = round(acc, 3)
                break
            acc += float(s.get("lead_black") or 0.0) + float(s["display"])
        C.log("[montage] clip drop at %.2fs: film audio cut, music at "
              "%.2fx (%.2f absolute) from there"
              % (float(drop_t or 0.0), _montage_drop_gain(), MONTAGE_DROP_LEVEL))
    fc = []
    inputs = ["-i", str(montage),
              "-ss", "%.3f" % (music_offset or 0.0), "-i", str(music)]
    # BRAND INPUT (the watermark chain references [2:v] only when the PNG is
    # actually added as input 2 - a filter referencing a missing input dies
    # with 'matches no streams')
    if brand:
        bpath, bx, by, bfade, bop = brand
        # bot.py may pass a BARE 'brand.png' (generated in the out dir):
        # anchor it to the out dir like every other final-pass input
        # (CI run 46922590141: bare name resolved against the repo root).
        _bp = Path(bpath)
        bpath = (_bp if _bp.is_absolute() else out_mp4.parent / _bp).resolve()
        inputs += ["-loop", "1", "-t", "%.3f" % total, "-i", str(bpath)]
        fc.append("[2:v]format=rgba,colorchannelmixer=aa=%.2f,"
                  "fade=t=in:st=0:d=%.1f:alpha=1[br]" % (bop, bfade))
        fc.append("[0:v][br]overlay=x='%s':y=%s:eof_action=pass[v0]"
                  % (bx, by))
        v_in = "[v0]"
    else:
        v_in = "[0:v]"
    if ass_path and Path(ass_path).exists():
        ass_p = Path(ass_path)
        # ffmpeg runs with cwd=out dir (same contract as render_final_movie):
        # captions.ass, brand.png and fontsdir=fonts all resolve there.
        if ass_p.resolve().parent != out_mp4.parent:
            shutil.copyfile(ass_p, out_mp4.parent / ass_p.name)
        # fontsdir=fonts resolves against the FINAL-PASS cwd (the out dir):
        # mirror the committed fonts/ there so caption rendering never
        # depends on the runner's fontconfig defaults.
        fonts_src = Path(__file__).resolve().parent / "fonts"
        if fonts_src.is_dir():
            (out_mp4.parent / "fonts").mkdir(exist_ok=True)
            for f in fonts_src.iterdir():
                if f.is_file():
                    shutil.copy2(f, out_mp4.parent / f.name)
        fc.append("%sass=%s:fontsdir=fonts[v]" % (v_in, ass_p.name))
        v_in = "[v]"
    if v_in == "[0:v]":
        map_v = "0:v"
    else:
        map_v = v_in
    # MASTERING BY MEASUREMENT, not by loudnorm. Measure the exact mix the
    # encode will produce (dialogue upward-comp + ducked bed), then apply one
    # constant gain: the integrated level lands on -14 LUFS and the programme's
    # own dynamic range survives untouched. The [style] pass does the -9.7
    # reference master afterwards.
    base_audio = _montage_audio_filters(MONTAGE_MUSIC_BED, norm=False,
                                        drop_t=drop_t)
    i_mix = _measure_mix_i(inputs, base_audio)
    gain_db = None if i_mix is None else (MONTAGE_TARGET_LUFS - i_mix)
    if gain_db is None:
        C.log("[montage] mix I unmeasurable -> legacy loudnorm -14 (LRA risk)")
    else:
        C.log("[montage] mix measured I=%.1f LUFS -> constant %+.1f dB gain, "
              "no loudnorm (LRA preserved)" % (i_mix, gain_db))
    fc.extend(_montage_audio_filters(MONTAGE_MUSIC_BED, norm=True,
                                     gain_db=gain_db, drop_t=drop_t))
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"] + inputs + [
        "-filter_complex", ";".join(fc),
        "-map", map_v, "-map", "[aout]",
        # FINAL DELIVERY PASS: preset medium + CRF 19 (same rationale as
        # render_final_movie - keep detail YouTube's re-encode can use).
        "-c:v", "libx264", "-preset", "medium", "-crf", "19",
        "-pix_fmt", "yuv420p", "-r", str(fps),
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart", "-t", "%.3f" % total, str(out_mp4)]
    C.must_run(cmd, capture=True, timeout=1800, cwd=str(out_mp4.parent))
    return out_mp4


def render_final(clip, music, voice, out_mp4, dur, layout="blur", fps=30,
                 orig_vol=0.0, mus_vol=0.16, vo_delay=0.0, brand=None,
                 duck_original=True, mus_start=0.0, mus_fade_in=0.0,
                 mus_fade_out=0.0, effects=None):
    """clip/music/voice/captions.ass/fonts must share the same cwd (relative paths).

    vo_delay: silence (seconds) prepended to the voice track. Must equal the
    captions' t0 offset so the karaoke highlight lands exactly on each word.
    brand: None | (png_path, x_expr, y_expr, fade_in_s, opacity) - the channel
    watermark is composited on top of everything (captions included).
    duck_original: when True and orig_vol > 0, the source audio is side-chain
    ducked under the VO; orig_vol <= 0 removes the source audio entirely.
    """
    clip = Path(clip)
    info = C.ffprobe(clip)
    # FAIL-CLOSED: the [0:v] filtergraph CANNOT match a video-less input
    # (exit 234 in run 44710560465). Reject explicitly and early.
    if not info.get("has_video"):
        raise RuntimeError(
            "render REJECTED: %s has NO video stream - [0:v] would match no streams" % clip)
    has_audio = info["has_audio"]

    inputs = ["-i", clip.name]
    audio_src = None
    idx = 1
    if has_audio:
        audio_src = "0:a"
    else:
        inputs += ["-f", "lavfi", "-t", "%.3f" % dur, "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        audio_src = "%d:a" % idx
        idx += 1
    if music:
        inputs += ["-i", Path(music).name]
        music_idx = idx
        idx += 1
    else:
        inputs += ["-f", "lavfi", "-t", "%.3f" % dur, "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        music_idx = idx
        idx += 1
    inputs += ["-i", Path(voice).name]
    voice_idx = idx
    # CRITICAL (CI runs 44710560465 + 44722179405, exit 234): without this
    # increment brand_spec reused the VOICE's input index, so the watermark
    # chain referenced [2:v] on the audio-only voice.mp3 -> "matches no
    # streams". Locally reproduced then fixed (vf_render_test).
    idx += 1

    brand_spec = None
    if brand:
        png_path, bx, by, bfade, bop = brand
        # -loop 1 with NO time bound makes the PNG an endless frame source:
        # the graph never reaches EOF and the encode runs forever (local test
        # 2026-11-20: 22+ min for a 5 s clip, output growing at audio pace
        # while 4 cores burned on brand frames). Bound the image input to the
        # output duration AND hard-bound the output with -t. Frames still
        # start at t=0, so the fade-in keeps working on real timestamps.
        inputs += ["-loop", "1", "-t", "%.3f" % dur, "-i", Path(png_path).name]
        brand_spec = (idx, bx, by, bfade, bop)
        idx += 1

    if effects is None:
        effects = dict(_DEFAULT_EFFECTS)
    graph = _video_chain(layout, fps, brand_spec, effects, dur) + ";\n" + _audio_chain(audio_src, music_idx, voice_idx, dur,
                                                                         orig_vol, mus_vol, vo_delay=vo_delay,
                                                                         duck_original=duck_original,
                                                                         mus_start=mus_start,
                                                                         mus_fade_in=mus_fade_in,
                                                                         mus_fade_out=mus_fade_out)
    fc = Path(clip.parent) / "fc.txt"
    fc.write_text(graph, encoding="utf-8")

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"] + inputs + [
        "-filter_complex_script", "fc.txt",
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart", "-r", str(fps), "-t", "%.3f" % dur,
        Path(out_mp4).name,
    ]
    C.must_run(cmd, cwd=str(clip.parent), capture=True, timeout=3600)
    return out_mp4
