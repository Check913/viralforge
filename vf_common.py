"""ViralfForge - shared helpers (logging, subprocess, ffprobe)."""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        # Windows consoles (cp1252) cannot print emoji - degrade gracefully
        enc = sys.stdout.encoding or "ascii"
        print(line.encode(enc, errors="replace").decode(enc), flush=True)


def run(cmd, cwd=None, timeout=None, capture=False, env=None):
    """Run a command. Returns (returncode, combined_output_or_empty)."""
    cmd = [str(c) for c in cmd]
    log("RUN: " + " ".join(cmd))
    try:
        # stdin=DEVNULL: some sandbox/detached consoles expose an invalid
        # STD_INPUT_HANDLE, which makes Popen raise WinError 6.
        p = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.STDOUT if capture else None,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )
        if capture:
            return p.returncode, (p.stdout or "")
        return p.returncode, ""
    except subprocess.TimeoutExpired:
        return 124, "TIMEOUT"


def must_run(cmd, **kw):
    code, out = run(cmd, **kw)
    if code != 0:
        tail = "\n".join(out.splitlines()[-40:]) if out else ""
        raise RuntimeError("command failed (exit %s): %s\n%s" % (code, " ".join(str(c) for c in cmd), tail))
    return out


def ytdlp_cmd():
    """Prefer the yt-dlp module inside the active interpreter; fall back to PATH exe.

    Global datacenter hardening appended to EVERY yt-dlp invocation:
    - YT_COOKIES_FILE: logged-in Netscape cookies file (decisive against the
      'Sign in to confirm you're not a bot' wall on datacenter IPs);
    - VF_POT_SERVER_HOME: bgutil PO-token provider server home (script mode)
      when the CI checked it out and built it.
    """
    try:
        import yt_dlp  # noqa: F401
        base = [sys.executable, "-m", "yt_dlp"]
    except ImportError:
        exe = shutil.which("yt-dlp")
        if not exe:
            raise RuntimeError("yt-dlp is not installed (pip install yt-dlp)")
        base = [exe]
    import os
    cookies = os.environ.get("YT_COOKIES_FILE") or ""
    if cookies and Path(cookies).is_file():
        base += ["--cookies", cookies]
    pot_home = os.environ.get("VF_POT_SERVER_HOME") or ""
    if pot_home and Path(pot_home).is_dir():
        base += ["--extractor-args",
                 "youtubepot-bgutilscript:server_home=%s" % pot_home]
    return base


def ffprobe(path):
    """Return dict with duration, has_audio, width, height, fps."""
    code, out = run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
        capture=True,
        timeout=60,
    )
    info = {"duration": 0.0, "has_audio": False, "has_video": False,
            "width": 0, "height": 0, "fps": 0.0}
    if code != 0:
        return info
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return info
    streams = data.get("streams", []) or []
    fmt = data.get("format", {}) or {}
    dur = 0.0
    try:
        dur = float(fmt.get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    if dur <= 0:
        for s in streams:
            try:
                d = float(s.get("duration") or 0)
                if d > dur:
                    dur = d
            except (TypeError, ValueError):
                pass
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    has_video = any(s.get("codec_type") == "video" for s in streams)
    vs = next((s for s in streams if s.get("codec_type") == "video"), {})
    fps = 0.0
    rate = vs.get("avg_frame_rate") or vs.get("r_frame_rate") or "0/1"
    try:
        num, den = str(rate).split("/")
        denf = float(den)
        fps = float(num) / denf if denf else 0.0
    except (ValueError, ZeroDivisionError):
        fps = 0.0
    info.update(
        {
            "duration": dur,
            "has_audio": has_audio,
            "has_video": has_video,
            "width": int(vs.get("width") or 0),
            "height": int(vs.get("height") or 0),
            "fps": fps,
        }
    )
    return info


_KEY_CACHE = {"value": None}


def gemini_key():
    """Resolve the Gemini API key: key file FIRST, then env.

    Rationale: the host once carried a stale system-wide GEMINI_API_KEY
    ('AIz...' key rejected as API_KEY_INVALID) while the known-good 'AQ.' key
    lived only in a file - env must never shadow a known-good file key.
    Candidates: <project>/gemini_key.txt, C:/temp/viralforge/gemini_key.txt,
    ~/.viralforge/gemini_key.txt. Never logs or returns partial key material.
    """
    if _KEY_CACHE["value"] is not None:
        return _KEY_CACHE["value"]
    import os
    cands = [Path(__file__).resolve().parent / "gemini_key.txt",
             Path("C:/temp/viralforge/gemini_key.txt"),
             Path.home() / ".viralforge" / "gemini_key.txt"]
    for cand in cands:
        try:
            txt = cand.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        key = ""
        for line in txt.splitlines():
            line = line.strip().strip('"').strip("'")
            if not line or line.startswith("#"):
                continue
            if "=" in line and line.split("=", 1)[0].strip().upper().startswith("GEMINI"):
                line = line.split("=", 1)[1].strip().strip('"').strip("'")
            key = line
            break
        if key:
            _KEY_CACHE["value"] = key
            return key
    _KEY_CACHE["value"] = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
    return _KEY_CACHE["value"]


def ffprobe_streams(path):
    """Raw ffprobe stream list ([] on ANY failure) - for per-stream checks."""
    code, out = run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams",
         "-show_format", str(path)],
        capture=True,
        timeout=60,
    )
    if code != 0:
        return []
    try:
        return json.loads(out).get("streams") or []
    except json.JSONDecodeError:
        return []
