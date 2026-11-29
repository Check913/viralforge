"""Cut the chosen moment and render the final 9:16 short.

Pass 1: frame-accurate cut of the source (re-encode, not keyframe-copy).
Pass 2: vertical 1080x1920 render - blurred or cropped layout, burned karaoke
captions (fontsdir=fonts), audio mix: TTS voice + ducked music bed; the
source narration is suppressed by default (orig_vol=0) or, when kept,
side-chain ducked under the voice.
"""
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
    """brand=None | (input_idx, x_expr, y_expr, fade_in_s, opacity)."""
    if layout == "crop":
        head = ("[0:v]crop='min(iw,ih*9/16)':'min(ih,iw*16/9)',scale=1080:1920")
    else:  # blur - nothing is cut off, full frame stays visible
        # PERF (runs 44710560465/44722179405 era): blurring at 1080x1920 with
        # luma_radius=40:luma_power=2 runs at ~1 fps (CI runner: no GPU,
        # 2 cores) -> 50 s clip = 50+ min per render x 3 attempts = run
        # timeout. Blur the DOWN-SCALED copy (108x192) then upscale: the
        # upscale itself adds softness, visually identical backdrop, ~100x
        # cheaper CPU.
        head = ("[0:v]scale=108:192:force_original_aspect_ratio=increase,crop=108:192,"
                "boxblur=8:1,eq=brightness=-0.05,scale=1080:1920[bg];"
                "[0:v]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[v1];[v1]")
    tail = _effects_chain(effects, fps, dur) + \
        "ass=captions.ass:fontsdir=fonts,fps=%d,setsar=1,format=yuv420p[vout]" % fps
    if brand:
        idx, x, y, fade, opacity = brand
        tail = (_effects_chain(effects, fps, dur) +
                "ass=captions.ass:fontsdir=fonts,fps=%d,setsar=1[vcap];"
                "[%d:v]format=rgba,fade=t=in:st=0.15:d=%.2f:alpha=1,"
                "colorchannelmixer=aa=%.2f[brandwm];"
                "[vcap][brandwm]overlay=x='%s':y=%s:format=auto,format=yuv420p[vout]"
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
