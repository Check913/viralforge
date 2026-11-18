"""Full verification for a ViralForge deliverable.

Usage: python verify_fujj.py [video_id]   (default: FuJj5F9FmuQ)

Checks:
1. ffprobe specs of final_short.mp4 (1080x1920, audio, duration)
2. glue check on captions.ass (no suspicious glued tokens)
3. karaoke fluo highlight really burned into frames (yellow/green pixels)
4. volumedetect proof that the voice starts at ~0.6s (adelay=600|600)
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

VID = sys.argv[1] if len(sys.argv) > 1 else "FuJj5F9FmuQ"
OUT = Path("output") / VID
FINAL = OUT / "final_short.mp4"
W, H = 1080, 1920


def run_txt(cmd, timeout=120):
    return subprocess.run([str(c) for c in cmd], stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=timeout)


def run_bytes(cmd, timeout=120):
    return subprocess.run([str(c) for c in cmd], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                          timeout=timeout).stdout


def check_specs():
    r = run_txt(["ffprobe", "-v", "error", "-print_format", "json",
                 "-show_streams", "-show_format", FINAL])
    ok = False
    try:
        data = json.loads(r.stdout)
        streams = data.get("streams", [])
        v = next((s for s in streams if s.get("codec_type") == "video"), {})
        a = next((s for s in streams if s.get("codec_type") == "audio"), {})
        fmt = data.get("format", {})
        print("[1] ffprobe specs:")
        print("    duration: %s s" % fmt.get("duration"))
        print("    size:     %s bytes" % fmt.get("size"))
        print("    video:    %sx%s @ %s (%s)" % (v.get("width"), v.get("height"),
                                                  v.get("avg_frame_rate"), v.get("codec_name")))
        print("    audio:    %s %s Hz %s ch" % (a.get("codec_name"), a.get("sample_rate"),
                                                a.get("channels")))
        ok = (str(v.get("width")) == "1080" and str(v.get("height")) == "1920"
              and bool(a.get("codec_name")))
    except Exception as exc:  # noqa: BLE001
        print("    ffprobe FAILED: %s" % exc)
    print("    SPECS: %s" % ("OK" if ok else "PROBLEM"))
    return ok


def check_glue():
    txt = (OUT / "captions.ass").read_text(encoding="utf-8", errors="replace")
    bad = set()
    n_lines = 0
    for m in re.finditer(r"Dialogue: \d,[^,]*,[^,]*,CAP,[^\r\n]*", txt):
        body = m.group(0).split("CAP,,0,0,0,,", 1)[1]
        plain = re.sub(r"\{[^}]*\}", "", body).replace("\\N", " ")
        n_lines += 1
        for tok in plain.split():
            if len(tok) > 14 and not any(c.isdigit() for c in tok):
                bad.add(tok)
    ok = not bad
    print("[2] captions.ass glue: %d dialogue lines, suspicious: %s -> %s"
          % (n_lines, sorted(bad)[:10] if bad else "NONE", "OK" if ok else "PROBLEM"))
    return ok


def band_stats(img):
    band = img[int(H * 0.55):int(H * 0.92), int(W * 0.08):int(W * 0.92)]
    r, g, b = band[..., 0], band[..., 1], band[..., 2]
    yellow = ((r > 200) & (g > 200) & (b < 90)).sum()
    green = ((r < 140) & (g > 200) & (b < 110)).sum()
    white = ((r > 220) & (g > 220) & (b > 220)).sum()
    return int(yellow), int(green), int(white)


def check_highlight():
    ok = False
    print("[3] karaoke highlight pixel check:")
    for t in (2, 4, 6, 8, 10, 12, 14, 16):
        jpg = OUT / ("verify_frame_%d.jpg" % t)
        run_txt(["ffmpeg", "-y", "-loglevel", "error", "-ss", t, "-i", FINAL,
                 "-frames:v", "1", jpg], timeout=60)
        if not jpg.exists():
            print("    frame %2ds: extraction FAILED" % t)
            continue
        raw = run_bytes(["ffmpeg", "-loglevel", "error", "-i", jpg,
                         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], timeout=60)
        if len(raw) < W * H * 3:
            print("    frame %2ds: decode FAILED" % t)
            continue
        img = np.frombuffer(raw[:W * H * 3], dtype=np.uint8).reshape(H, W, 3).astype(np.int32)
        y, g, w = band_stats(img)
        print("    frame %2ds: yellow=%5d green=%5d white=%6d px" % (t, y, g, w))
        if y > 50 or g > 50:
            ok = True
    print("    HIGHLIGHT: %s" % ("CONFIRMED" if ok else "NOT DETECTED"))
    return ok


def check_vo_delay():
    print("[4] volumedetect VO-delay proof (adelay=600|600):")
    windows = ((0.0, 0.55, "0.00-0.55s before VO"), (0.70, 2.0, "0.70-2.70s VO speaking"),
               (5.0, 2.0, "5.00-7.00s VO speaking"))
    vols = []
    for start, dur, label in windows:
        r = run_txt(["ffmpeg", "-hide_banner", "-ss", start, "-t", dur, "-i", FINAL,
                     "-map", "0:a", "-af", "volumedetect", "-f", "null", "-"],
                    timeout=120)
        mean = re.search(r"mean_volume:\s*(-?[\d.]+) dB", r.stdout)
        peak = re.search(r"max_volume:\s*(-?[\d.]+) dB", r.stdout)
        m = float(mean.group(1)) if mean else float("nan")
        p = float(peak.group(1)) if peak else float("nan")
        vols.append(m)
        print("    %s: mean %s dB, max %s dB" % (label, m, p))
    ok = len(vols) == 3 and vols[1] - vols[0] > 6 and vols[2] - vols[0] > 6
    print("    VO-DELAY: %s" % ("CONFIRMED" if ok else "INCONCLUSIVE"))
    return ok


def main():
    fc = OUT / "fc.txt"
    if fc.exists():
        fc_txt = fc.read_text(encoding="utf-8", errors="replace")
        print("[0] fc.txt contains adelay=600|600: %s" % ("adelay=600|600" in fc_txt))
    results = {
        "specs": check_specs(),
        "glue": check_glue(),
        "highlight": check_highlight(),
        "vo_delay": check_vo_delay(),
    }
    print("")
    print("SUMMARY: " + ", ".join("%s=%s" % (k, "OK" if v else "FAIL")
                                  for k, v in results.items()))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
