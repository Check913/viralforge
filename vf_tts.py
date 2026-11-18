"""Deep male American storyteller voice-over via edge-tts (free) + word timings.

Default voice: en-US-AndrewMultilingualNeural - deep, warm, calm but intense.
Requires edge-tts >= 7.3.0 (Microsoft Sec-MS-GEC v2 handshake fix).

Microsoft's free TTS backend intermittently drops requests (known upstream issue
#512: NoAudioReceived / websocket closed after ~2.5 s). The synth() wrapper
therefore retries with exponential backoff and falls back across deep US male
voices before giving up.
"""
import asyncio
import re
import time
from pathlib import Path

import vf_common as C

DEFAULT_VOICE = "en-US-AndrewMultilingualNeural"
FALLBACK_VOICES = [
    "en-US-AndrewMultilingualNeural",
    "en-US-GuyNeural",
    "en-US-ChristopherNeural",
]
VOICE_HELP = {
    "en-US-AndrewMultilingualNeural": "deep warm storyteller (recommended)",
    "en-US-AndrewNeural": "deep storyteller (non-multilingual twin)",
    "en-US-ChristopherNeural": "news anchor authority",
    "en-US-GuyNeural": "energetic news",
    "en-US-EricNeural": "rational, calm",
    "en-US-BrianMultilingualNeural": "casual sincere",
}


async def _synth(text, voice, rate, pitch, out_path):
    import edge_tts

    try:
        com = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, boundary="WordBoundary")
    except TypeError:
        com = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
    audio = bytearray()
    words = []
    async for chunk in com.stream():
        ctype = chunk.get("type")
        if ctype == "audio":
            audio.extend(chunk["data"])
        elif ctype == "WordBoundary":
            words.append({
                "text": chunk.get("text", ""),
                "start": (chunk.get("offset") or 0) / 1e7,
                "dur": (chunk.get("duration") or 0) / 1e7,
            })
    Path(out_path).write_bytes(bytes(audio))
    return words


def synth(text, voice=DEFAULT_VOICE, rate="-4%", pitch="-3Hz", out_path="voice.mp3", retries=5):
    """Synthesize text with retries; return word boundaries [{text,start,dur}] in seconds.

    Returns [] only if audio was produced but the service sent no word boundaries
    (the caller can then recover timings by transcribing the voice file).
    """
    out_path = Path(out_path)
    chain = [voice] + [v for v in FALLBACK_VOICES if v != voice]
    last_err = None
    for attempt in range(max(1, retries)):
        v = chain[min(attempt, len(chain) - 1)]
        wait_s = 0.0 if attempt == 0 else min(2.0 * (2 ** (attempt - 1)), 12.0)
        if wait_s:
            time.sleep(wait_s)
        try:
            words = asyncio.run(_synth(text, v, rate, pitch, out_path))
            size = out_path.stat().st_size if out_path.exists() else 0
            if size > 500 and words:
                if v != voice:
                    C.log("TTS: fallback voice used: %s" % v)
                return align_punct(words, text)
            if size > 500 and not words:
                C.log("TTS: audio OK but no word boundaries (voice=%s) - caller may transcribe" % v)
                return []
            last_err = RuntimeError("no audio received (voice=%s)" % v)
            C.log("TTS attempt %d/%d failed: %s" % (attempt + 1, retries, last_err))
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            C.log("TTS attempt %d/%d failed (voice=%s): %s" % (attempt + 1, retries, v, exc))
    raise RuntimeError("edge-tts failed after %d attempts: %s" % (retries, last_err))


_TOKEN_RE = re.compile(r"[^\w']+")


def align_punct(bound_words, script_text):
    """Map TTS boundary events back onto the scripted words (punctuation, splits).

    Two problems are fixed here:
    1. WordBoundary events usually drop punctuation - re-attach it from the script.
    2. Some events merge several words ("stuck in", "creator, inspired"). Those
       are matched against multi-token script spans when possible, and otherwise
       split into per-word events with durations allocated by character count,
       so captions never render glued words.
    """
    tokens = re.findall(r"\S+", script_text)
    mapped = []
    ti = 0
    for w in bound_words:
        base = _TOKEN_RE.sub("", w["text"]).lower()
        display = w["text"]
        matched = False
        j = ti
        while j < len(tokens) and j <= ti + 3:
            tnorm = _TOKEN_RE.sub("", tokens[j]).lower()
            if tnorm and tnorm == base:
                display = tokens[j]
                ti = j + 1
                matched = True
                break
            j += 1
        if not matched:
            # try to match a multi-token span (merged boundary event)
            for k in (2, 3):
                if ti + k <= len(tokens):
                    span = "".join(_TOKEN_RE.sub("", tokens[ti + i]).lower()
                                   for i in range(k))
                    if base and span == base:
                        display = " ".join(tokens[ti:ti + k])
                        ti += k
                        break
        mapped.append({"text": display, "start": w["start"], "dur": w["dur"]})
    # split any remaining merged events into single-word events
    out = []
    for w in mapped:
        parts = w["text"].split()
        if len(parts) <= 1:
            out.append(w)
            continue
        total = sum(len(p) for p in parts) or 1
        t = w["start"]
        for p in parts:
            d = w["dur"] * (len(p) / total)
            out.append({"text": p, "start": round(t, 3), "dur": round(d, 3)})
            t += d
    return out


def list_us_male_voices():
    """Best-effort listing of available en-US male voices (for doctor/help)."""
    async def _list():
        import edge_tts
        from edge_tts import VoicesManager
        try:
            vm = await VoicesManager.create()
            return [v for v in vm.voices if v.get("Locale") == "en-US" and v.get("Gender") == "Male"]
        except Exception:
            return []
    try:
        return asyncio.run(_list())
    except Exception:
        return []
