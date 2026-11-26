"""ViralForge v3 - auto thumbnail for Shorts.

A custom thumbnail is set on EVERY upload (thumbnails.set, 50 quota units,
already inside the publish budget): Shorts feed and search surface the chosen
frame, and a hook headline + brand mark on a high-contrast frame measurably
lifts CTR versus the random mid-frame YouTube picks by default.

Frame choice is measured, not guessed: N candidate frames are sampled across
the clip and scored on sharpness (Laplacian variance) + contrast (luma std).
The hook headline is rendered with the same Montserrat Bold used by captions.
"""
import shutil
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageFilter

import vf_common as C

W, H = 1080, 1920
ACCENT = (0, 168, 232)          # science-blue #00A8E8
YELLOW = (255, 255, 0)
DARK = (12, 14, 18)


def _laplacian_variance(gray):
    """Sharpness proxy: variance of a 4-neighbor Laplacian (pure numpy)."""
    import numpy as np
    g = gray.astype(np.float32)
    lap = (4.0 * g[1:-1, 1:-1]
           - g[:-2, 1:-1] - g[2:, 1:-1]
           - g[1:-1, :-2] - g[1:-1, 2:])
    return float(lap.var())


def pick_frame(clip, n=10):
    """Best-looking frame of the clip: (PIL.Image, t_seconds)."""
    clip = Path(clip)
    import numpy as np
    dur = C.ffprobe(clip)["duration"] or 0.0
    if dur <= 0:
        raise RuntimeError("no duration for %s" % clip)
    tmp = Path(tempfile.mkdtemp(prefix="vf_thumb_"))
    try:
        n = max(3, min(n, int(dur)))
        fps = n / max(1.0, dur)
        C.must_run(["ffmpeg", "-y", "-v", "error", "-i", str(clip),
                    "-vf", "fps=%.4f,scale=270:480" % fps, "-frames:v", str(n),
                    "-vsync", "0", str(tmp / "f%02d.png")],
                   capture=True, timeout=300)
        best, best_score, best_t = None, -1.0, 0.0
        frames = sorted(tmp.glob("f*.png"))
        for i, f in enumerate(frames):
            img = Image.open(f).convert("L")
            gray = np.asarray(img, dtype=np.uint8)
            sharp = _laplacian_variance(gray)
            contrast = float(gray.std())
            score = 0.7 * sharp + 0.3 * contrast
            if score > best_score:
                best, best_score = f, score
                best_t = (i + 0.5) / fps
        if best is None:
            raise RuntimeError("no frames extracted from %s" % clip)
        return Image.open(best).convert("RGB"), round(best_t, 2)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _fit_font(font_path, text_lines, max_width, start_size=132, min_size=64):
    """Largest font size whose widest line still fits max_width."""
    for size in range(start_size, min_size - 1, -6):
        font = ImageFont.truetype(str(font_path), size)
        widest = 0
        probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
        for ln in text_lines:
            w = probe.textlength(ln, font=font)
            widest = max(widest, w)
        if widest <= max_width:
            return font, size
    return ImageFont.truetype(str(font_path), min_size), min_size


def _wrap_hook(text, max_chars=13, max_lines=3):
    words = " ".join(str(text or "").split()).upper().split(" ")
    lines, cur = [], ""
    for wd in words:
        cand = (cur + " " + wd).strip()
        if len(cand) > max_chars and cur:
            lines.append(cur)
            cur = wd
        else:
            cur = cand
        if len(lines) == max_lines:
            break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    return lines[:max_lines]


def render(clip, hook_text, out_png, brand_png=None, fonts_dir=None):
    """Build the 1080x1920 thumbnail: best frame + dim + hook headline + brand.

    Returns the output path. Never raises on cosmetic failures of the brand
    overlay; frame extraction failures DO raise (a thumbnail must exist).
    """
    fonts_dir = Path(fonts_dir or (Path(__file__).resolve().parent / "fonts"))
    font_path = fonts_dir / "Montserrat-Bold.ttf"
    if not font_path.exists():
        font_path = fonts_dir / "Montserrat-Bold.otf"
    if not font_path.exists():
        raise RuntimeError("Montserrat-Bold font not found in %s" % fonts_dir)

    frame, _ = pick_frame(clip)
    # cover-crop to 9:16
    fw, fh = frame.size
    target = 9.0 / 16.0
    if fw / fh > target:
        nw = int(fh * target)
        x0 = (fw - nw) // 2
        frame = frame.crop((x0, 0, x0 + nw, fh))
    else:
        nh = int(fw / target)
        y0 = (fh - nh) // 2
        frame = frame.crop((0, y0, fw, y0 + nh))
    img = frame.resize((W, H), Image.LANCZOS)

    # dim + slight blur under the text band: text legibility = CTR
    overlay = Image.new("RGB", (W, H), DARK)
    img = Image.blend(img, overlay, 0.28)
    img = img.filter(ImageFilter.SMOOTH_MORE)

    draw = ImageDraw.Draw(img)
    lines = _wrap_hook(hook_text)
    if not lines:
        lines = ["WATCH THIS"]
    font, size = _fit_font(font_path, lines, max_width=W - 160, start_size=132)
    line_h = int(size * 1.16)
    block_h = line_h * len(lines)
    y = int(H * 0.16) - block_h // 2 + line_h // 2
    if y < 120:
        y = 120
    for ln in lines:
        w = draw.textlength(ln, font=font)
        x = (W - w) / 2
        draw.text((x, y), ln, font=font, fill=YELLOW,
                  stroke_width=max(4, size // 14), stroke_fill=DARK)
        y += line_h
    # accent bar under the hook block
    draw.rounded_rectangle([W // 2 - 180, y + 18, W // 2 + 180, y + 34],
                           radius=8, fill=ACCENT)

    # brand watermark (top-right, below the Shorts UI zone like the render)
    if brand_png and Path(brand_png).exists():
        try:
            wm = Image.open(brand_png).convert("RGBA")
            scale = 0.9
            wm = wm.resize((int(wm.width * scale), int(wm.height * scale)),
                           Image.LANCZOS)
            img.paste(wm, (W - wm.width - 36, 286 + 40), wm)
        except Exception as exc:  # noqa: BLE001
            C.log("[thumbnail] brand overlay skipped (%s)" % exc)

    out_png = Path(out_png)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, format="PNG")
    C.log("[thumbnail] rendered %s (frame score kept, hook=%r)"
          % (out_png.name, (lines[0] + "...") if lines else ""))
    return out_png
