"""ViralForge v2 - professional channel branding on every video.

- discovers the real channel name from YouTube itself (channels.list mine=true)
  when a valid OAuth token is available, so the watermark always carries the
  exact public identity of the publishing channel;
- renders a transparent-but-visible watermark PNG with PIL: Montserrat Bold
  (the same font family as the karaoke captions = perfect visual consistency),
  white uppercase wordmark, science-blue accent bar, dark outline + soft shadow;
- overlays it with ffmpeg below the Shorts top UI, with a short fade-in.
"""
import json
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

import vf_common as C

IDENTITY_FILE = "data/channel_identity.json"


def _hex_to_rgba(hexcolor, alpha=255):
    hexcolor = (hexcolor or "").strip().lstrip("#")
    if len(hexcolor) != 6:
        hexcolor = "00A8E8"
    return tuple(int(hexcolor[i:i + 2], 16) for i in (0, 2, 4)) + (alpha,)


def _load_identity_cache(root):
    p = Path(root) / IDENTITY_FILE
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _save_identity_cache(identity, root):
    p = Path(root) / IDENTITY_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(identity, ensure_ascii=False, indent=2), encoding="utf-8")


def get_channel_identity(cfg=None, root=None, refresh=False):
    """Fetch MY channel identity via the YouTube API (the bot has upload access,
    therefore it can and must discover its own channel name). Falls back to
    config, then to the cached copy, then to a neutral placeholder."""
    import vf_config
    cfg = cfg or vf_config.load_config()
    root = Path(root) if root else vf_config.ROOT
    if not refresh:
        cached = _load_identity_cache(root)
        if cached and cached.get("title"):
            return cached
    name_cfg = (cfg["brand"].get("channel_name") or "").strip()
    cs_p, tk_p = vf_config.resolve_credentials(cfg, root)
    if tk_p and Path(tk_p).exists():
        try:
            import vf_upload
            yt = vf_upload.get_service(cfg, root=root)
            resp = yt.channels().list(part="snippet,brandingSettings", mine=True).execute()
            items = resp.get("items") or []
            if items:
                sn = items[0].get("snippet", {})
                br = (items[0].get("brandingSettings") or {}).get("channel", {})
                identity = {
                    # le titre API peut rester l'ancien nom pendant des semaines
                    # apres un changement fait dans YouTube Studio -> la marque
                    # de config passe en premier pour que le watermark soit juste
                    "title": name_cfg or sn.get("title"),
                    "api_title": sn.get("title") or "",
                    "handle": sn.get("customUrl") or "",
                    "country": br.get("country") or cfg["network"].get("geo_expected_country", "US"),
                    "source": "youtube_api",
                }
                if identity["title"]:
                    _save_identity_cache(identity, root)
                    C.log("[brand] channel identity (live API): %s (@%s)"
                          % (identity["title"], identity["handle"].lstrip("@")))
                    return identity
        except Exception as exc:  # noqa: BLE001
            C.log("[brand] live channel lookup failed (%s) -> local fallback" % exc)
    if name_cfg:
        return {"title": name_cfg, "handle": "", "country": "US", "source": "config"}
    cached = _load_identity_cache(root)
    if cached and cached.get("title"):
        return cached
    return {"title": "WONDARIUM", "handle": "@wondarium",
            "country": "US", "source": "placeholder"}


def _letter_spaced(draw, xy, text, font, fill, spacing_px, anchor_right=None):
    """Draw text with manual letter tracking; optionally right-aligned."""
    widths = [draw.textlength(ch, font=font) for ch in text]
    total = sum(widths) + spacing_px * max(0, len(text) - 1)
    x = xy[0] if anchor_right is None else anchor_right - total
    y = xy[1]
    for ch, w in zip(text, widths):
        draw.text((x, y), ch, font=font, fill=fill)
        x += w + spacing_px
    return total


def render_watermark(channel_name, out_png, cfg, fonts_dir, video_w=1080, video_h=1920):
    """Render the channel wordmark PNG (RGBA, supersampled 4x for crispness).

    Style: uppercase Montserrat Bold, white 96%, thin dark outline, soft drop
    shadow, science-blue accent bar on the left. Transparent background so the
    video shows through (opacity applied at overlay time).
    """
    import vf_font
    font_path = vf_font.ensure_font(Path(fonts_dir))
    font_name = str(font_path) if font_path else "Arial"

    name = re.sub(r"\s+", " ", str(channel_name or "WONDARIUM")).strip()
    if cfg.get("text_style", "upper") == "upper":
        name = name.upper()
    tagline = str(cfg.get("tagline") or "").strip()
    text = name if not tagline else name + "  " + tagline

    ss = 4  # supersample
    target_h = max(30.0, float(cfg.get("font_size_ratio", 0.028)) * video_h)
    margin_x = int(cfg.get("margin_x", 36))
    accent = _hex_to_rgba(cfg.get("accent_color", "#00A8E8"), 235)
    outline_px = float(cfg.get("outline_px", 3)) * ss
    spacing = max(1, int(target_h * 0.08)) * ss

    # Fit the text inside (video_w - 2*margin - accent - gaps)
    def font_at(size):
        return ImageFont.truetype(font_name, int(size))

    size = target_h * ss
    while size > 18:
        font = font_at(size)
        tmp = Image.new("RGBA", (10, 10))
        d = ImageDraw.Draw(tmp)
        widths = [d.textlength(ch, font=font) for ch in text]
        total = sum(widths) + spacing * max(0, len(text) - 1)
        if total <= (video_w - 2 * margin_x - 14 * ss) * ss:
            break
        size *= 0.94
    font = font_at(size)
    ascent, descent = font.getmetrics()
    text_h = ascent + descent

    pad = (8 * ss, 6 * ss)
    W = int(total + pad[0] * 2 + 10 * ss)   # + accent bar zone
    H = int(text_h + pad[1] * 2)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    sx = pad[0] + 10 * ss  # text starts right of the accent bar zone
    # soft drop shadow layer (blurred, offset)
    if cfg.get("shadow", True):
        sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dsh = ImageDraw.Draw(sh)
        _letter_spaced(dsh, (sx + 2 * ss, pad[1] + 3 * ss), text, font, (0, 0, 0, 200), spacing)
        sh = sh.filter(ImageFilter.GaussianBlur(radius=2.2 * ss))
        img.alpha_composite(sh)
    d = ImageDraw.Draw(img)
    # accent bar (rounded, left) - the science-blue signature
    bar_w = max(4, int(4 * ss))
    bar_h = int(text_h * 0.82)
    bar_y = pad[1] + (text_h - bar_h) // 2
    d.rounded_rectangle([pad[0], bar_y, pad[0] + bar_w, bar_y + bar_h],
                        radius=bar_w // 2, fill=accent)
    # wordmark: per-letter tracking + thin outline (crisp at 4x supersample)
    x = sx
    for ch in text:
        d.text((x, pad[1]), ch, font=font, fill=(255, 255, 255, 245),
               stroke_width=int(round(outline_px / 2)), stroke_fill=(10, 10, 12, 210))
        x += d.textlength(ch, font=font) + spacing

    img = img.resize((max(1, W // ss), max(1, H // ss)), Image.LANCZOS)
    out_png = Path(out_png)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png)
    return out_png


def overlay_params(cfg, video_w=1080, video_h=1920):
    """ffmpeg overlay x/y expression + fade-in for the watermark."""
    pos = cfg.get("position", "top-right")
    mx = int(cfg.get("margin_x", 36))
    my = int(cfg.get("margin_y", 286))
    if pos == "top-right":
        x = "%d-w" % (video_w - mx)
        y = str(my)
    elif pos == "top-left":
        x, y = str(mx), str(my)
    elif pos == "top-center":
        x = "(W-w)/2"
        y = str(my)
    else:  # bottom-right fallback
        x = "%d-w" % (video_w - mx)
        y = "%d-h" % (video_h - int(cfg.get("margin_y", 286)) - 60)
    fade = max(0.0, float(cfg.get("fade_in", 0.8)))
    opacity = min(1.0, max(0.15, float(cfg.get("opacity", 0.78))))
    return x, y, fade, opacity


def brand_clip(clip_dir, cfg=None, identity=None, video_w=1080, video_h=1920):
    """High-level helper: identity -> watermark PNG + ffmpeg overlay args.

    Returns (brand_png_path_or_None, ffmpeg_inputs_extra, overlay_chain_extra).
    """
    import vf_config
    cfg = cfg or vf_config.load_config()
    if not cfg["brand"].get("enabled", True):
        return None, [], ""
    identity = identity or get_channel_identity(cfg, root=vf_config.ROOT)
    png = render_watermark(identity["title"], Path(clip_dir) / "brand.png",
                           cfg["brand"], vf_config.ROOT / "fonts", video_w, video_h)
    x, y, fade, opacity = overlay_params(cfg["brand"], video_w, video_h)
    inputs = ["-loop", "1", "-t", "1e9", "-i", "brand.png"]
    chain = ("[%d:v]format=rgba,fade=t=in:st=0.2:d=%.2f:alpha=1,"
             "colorchannelmixer=aa=%.2f[brand];"
             "[v1][brand]overlay=x='%s':y=%s:format=auto,format=yuv420p[brandout]")
    return png, inputs, chain
