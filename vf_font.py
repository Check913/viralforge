"""Download the Montserrat Bold font (free, OFL license) used for karaoke captions.

Futura is a commercial font, so the bot ships with Montserrat Bold - the closest
free equivalent and the standard for viral caption styles.
"""
import urllib.request
from pathlib import Path

import vf_common as C

CANDIDATE_URLS = [
    # static Bold, JulietaUla official repo (tag 1.0)
    "https://github.com/JulietaUla/Montserrat/raw/1.0/fonts/Montserrat-Bold.ttf",
    # static Bold via fontsource CDN (weight 700)
    "https://cdn.jsdelivr.net/fontsource/fonts/montserrat@latest/latin-700-normal.ttf",
    # variable font (last resort: libass then renders the default instance)
    "https://raw.githubusercontent.com/google/fonts/main/ofl/montserrat/Montserrat%5Bwght%5D.ttf",
]

FONT_MAGIC = (b"\x00\x01\x00\x00", b"true", b"OTTO")


def ensure_font(fonts_dir):
    """Ensure fonts_dir contains a usable Montserrat Bold. Returns Path or None."""
    fonts_dir = Path(fonts_dir)
    fonts_dir.mkdir(parents=True, exist_ok=True)
    target = fonts_dir / "Montserrat-Bold.ttf"
    if target.exists() and target.stat().st_size > 20000:
        return target
    for url in CANDIDATE_URLS:
        try:
            C.log("Downloading Montserrat Bold: " + url)
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 ViralForge"})
            with urllib.request.urlopen(req, timeout=90) as resp:
                data = resp.read()
            if len(data) > 20000 and data[:4] in FONT_MAGIC:
                is_variable = b"fvar" in data
                if is_variable and not any(b"fvar" in (target.read_bytes() if target.exists() else b"") for _ in [0]):
                    C.log("Variable-font candidate kept only as last resort (%.1f KB)" % (len(data) / 1024))
                    stash = fonts_dir / "Montserrat-Variable.ttf"
                    stash.write_bytes(data)
                    continue
                target.write_bytes(data)
                C.log("Font saved: %s (%.1f KB%s)" % (target, len(data) / 1024,
                                                      ", variable" if is_variable else ""))
                return target
            C.log("Font candidate rejected (size/magic), trying next URL")
        except Exception as exc:  # noqa: BLE001
            C.log("Font download failed (%s), trying next URL" % exc)
    # System-installed Montserrat Bold, then the stashed variable font.
    for p in Path("C:/Windows/Fonts").glob("Montserrat*Bold*.ttf"):
        try:
            target.write_bytes(p.read_bytes())
            return target
        except OSError:
            pass
    stash = fonts_dir / "Montserrat-Variable.ttf"
    if stash.exists():
        target.write_bytes(stash.read_bytes())
        return target
    return None
