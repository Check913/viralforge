"""Verify the karaoke highlight is burned into the rendered short.

Uses ffmpeg to decode each verification frame to raw RGB, then counts
yellow / neon-green / white pixels inside the caption band (bottom ~40%).
"""
import subprocess
import sys
from pathlib import Path

import numpy as np

W, H = 270, 480


def decode(path):
    cmd = ["ffmpeg", "-loglevel", "error", "-i", str(path),
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    raw = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL).stdout
    if len(raw) < W * H * 3:
        return None
    return np.frombuffer(raw, dtype=np.uint8).reshape(H, W, 3).astype(np.int32)


def band_stats(img):
    # caption band: lower part of the frame, above the very bottom
    band = img[int(H * 0.55):int(H * 0.92), int(W * 0.08):int(W * 0.92)]
    r, g, b = band[..., 0], band[..., 1], band[..., 2]
    yellow = ((r > 200) & (g > 200) & (b < 90)).sum()
    green = ((r < 140) & (g > 200) & (b < 110)).sum()
    white = ((r > 220) & (g > 220) & (b > 220)).sum()
    return int(yellow), int(green), int(white)


def main():
    out = Path("output/UNP03fDSj1U")
    ok = False
    for t in (2, 5, 8, 12):
        img = decode(out / ("verify_frame_%d.jpg" % t))
        if img is None:
            print("frame %ds: decode FAILED" % t)
            continue
        y, g, w = band_stats(img)
        print("frame %2ds: yellow=%5d green=%5d white=%6d px" % (t, y, g, w))
        if y > 50 or g > 50:
            ok = True
    print("HIGHLIGHT:", "CONFIRMED" if ok else "NOT DETECTED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
