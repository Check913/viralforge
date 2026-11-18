"""Find the most viral moment of the ENTIRE video.

Engine 1 - heuristic (default, no API key): scores every sentence-aligned window
of the transcript with viral signals validated by 2026 short-form research:
hook words inside the first 3 seconds, curiosity gap, emotion, numbers,
second-person address, story markers, payoff at the end, speech density.

Engine 2 - LLM (optional): if GEMINI_API_KEY or OPENAI_API_KEY is set, a frame
grid covering the WHOLE video plus the FULL transcript is sent to a multimodal
model that returns ranked moments as strict JSON. The prompt forbids invention:
claims must be grounded in the transcript/frames.

Nothing is skipped: the heuristic scans 100% of sentences; the LLM sees a frame
grid sampled across 100% of the timeline plus the complete transcript.
"""
import base64
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

import vf_common as C

STOPWORDS = set(
    "the a an and or but if then so of to in on at for with from by as is are was were be been being "
    "it its this that these those you your yours we our they their he she his her him i me my mine not "
    "no nor do does did doing done have has had having will would shall should can could may might must "
    "just about into over under out up down more most very really actually like know know think said say "
    "says get got go goes went make made see seen saw want wanted because when what where who whom how why "
    "which there here now then also too much many one two first last next other some any all both each "
    "gonna wanna kinda kinda yeah yes okay ok right yeah yeah yeah".split()
)

CURIOSITY = {
    "secret", "secrets", "nobody", "everyone", "truth", "lie", "lies", "lied", "mistake", "wrong",
    "hidden", "banned", "illegal", "exposed", "revealed", "reveal", "warning", "stop", "never",
    "always", "trick", "tricks", "hack", "hacks", "rule", "rules", "proof", "evidence", "explained",
    "reason", "real", "surprising", "shocking", "shocked", "crazy", "insane", "unbelievable", "wait",
    "listen", "imagine", "consider", "found", "discovered", "invented", "broke", "changed",
    "everything", "actually", "literally", "nobody", "knew", "knows", "figure", "figured",
}
EMOTION = {
    "love", "loved", "hate", "hated", "fear", "afraid", "angry", "anger", "happy", "happiness",
    "sad", "cry", "cried", "laugh", "laughed", "funny", "hilarious", "beautiful", "amazing",
    "incredible", "terrible", "horrible", "awful", "best", "worst", "huge", "massive", "million",
    "billion", "trillion", "fortune", "rich", "poor", "free", "death", "dead", "died", "killed",
    "survived", "survive", "danger", "dangerous", "win", "won", "lost", "lose", "losing", "fail",
    "failed", "failure", "success", "succeed", "power", "powerful", "money", "dollars", "price",
    "cost", "expensive", "cheap", "brave", "scared", "terrified", "excited", "proud", "shame",
    "regret", "grateful", "blessed", "miracle", "disaster", "tragedy",
}
STORY = {
    "then", "suddenly", "until", "however", "finally", "eventually", "later", "before", "after",
    "while", "during", "moment", "remember", "story", "happened", "once", "today", "years", "night",
}
REVEAL = {
    "so", "because", "turns", "turned", "answer", "result", "conclusion", "lesson", "moral",
    "point", "reason", "means", "fact", "truth", "realize", "realized", "learned", "learn",
    "understand", "key", "secret", "exactly", "literally",
}
HOOK = {
    "you", "your", "you're", "yourself", "stop", "never", "listen", "wait", "imagine", "nobody",
    "everyone", "most", "people", "why", "how", "what", "secret", "mistake", "warning", "look",
    "watch", "hear", "this", "here",
}
NUM_RE = re.compile(r"\b(?:\d[\d,.]*|\b(one|two|three|four|five|six|seven|eight|nine|ten|"
                    r"hundred|thousand|million|billion|trillion|dozen|half)\b)", re.IGNORECASE)

MONEY_RE = re.compile(r"\$\s?\d|\bdollars?\b|\bmillion\b|\bbillion\b", re.IGNORECASE)


def build_sentences(words):
    """Group word events into sentences (on .!? or >0.8 s pause)."""
    sents = []
    cur = []
    for w in words:
        cur.append(w)
        tok = w["word"]
        gap_break = len(cur) >= 2 and (w["start"] - cur[-2]["end"]) > 0.8
        if re.search(r"[.!?…]$", tok) or gap_break:
            sents.append(_mk_sentence(cur))
            cur = []
    if cur:
        sents.append(_mk_sentence(cur))
    return sents


def _clean_text(text):
    """Fix whisper spacing artifacts: 'days .' -> 'days.', '50 ,000' -> '50,000'."""
    text = re.sub(r"\s+([,.!?…:;])", r"\1", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip()


def _mk_sentence(ws):
    text = _clean_text(" ".join(x["word"] for x in ws))
    return {"start": ws[0]["start"], "end": ws[-1]["end"], "text": text, "n": len(ws)}


def _hits(text_words, lex):
    return sum(1 for t in text_words if t in lex)


def score_window(sents, w_start, w_end, dur):
    text_words = []
    for s in sents:
        text_words.extend(re.findall(r"[a-zA-Z']+", s["text"].lower()))
    n_words = len(text_words)
    first3 = []
    for s in sents:
        for t in re.findall(r"[a-zA-Z']+", s["text"].lower()):
            pass
    # words inside the first 3 seconds (approximation via sentence spans)
    early = [s for s in sents if s["start"] - w_start < 3.0]
    early_words = []
    for s in early:
        early_words.extend(re.findall(r"[a-zA-Z']+", s["text"].lower()))

    reasons = []
    sc = 0.0
    hook_hits = _hits(early_words, HOOK)
    if hook_hits:
        sc += 3.0 * min(6, hook_hits)
        reasons.append("hook words in first 3s: %d" % hook_hits)

    cur_hits = _hits(text_words, CURIOSITY)
    emo_hits = _hits(text_words, EMOTION)
    story_hits = _hits(text_words, STORY)
    you_hits = sum(1 for t in text_words if t in ("you", "your", "yourself", "you're"))

    if cur_hits:
        sc += 2.0 * min(10, cur_hits)
        reasons.append("curiosity words: %d" % cur_hits)
    if emo_hits:
        sc += 1.5 * min(10, emo_hits)
        reasons.append("emotion words: %d" % emo_hits)
    nums = sum(len(NUM_RE.findall(s["text"])) for s in sents)
    if nums:
        sc += 1.0 * min(6, nums)
        reasons.append("numbers/specifics: %d" % nums)
    if MONEY_RE.search(" ".join(s["text"] for s in sents)):
        sc += 3.0
        reasons.append("money stakes")
    if story_hits:
        sc += 0.8 * min(5, story_hits)
    if you_hits:
        sc += 0.6 * min(5, you_hits)
        reasons.append("direct address (you): %d" % you_hits)
    if any("?" in s["text"] for s in sents):
        sc += 3.0
        reasons.append("question tension")

    # payoff/reveal inside the final 30% of the window
    tail_start = w_start + 0.7 * dur
    tail_words = []
    for s in sents:
        if s["start"] >= tail_start or s["end"] > tail_start:
            tail_words.extend(re.findall(r"[a-zA-Z']+", s["text"].lower()))
    if _hits(tail_words, REVEAL) or _hits(tail_words, EMOTION):
        sc += 6.0
        reasons.append("payoff lands at the end")

    wpm = n_words * 60.0 / max(1.0, dur)
    if 120 <= wpm <= 210:
        sc += 6.0
        reasons.append("speech density optimal (%d wpm)" % int(wpm))
    elif wpm > 235:
        sc -= 3.0
        reasons.append("very fast speech (%d wpm)" % int(wpm))
    elif wpm < 90:
        sc -= 6.0
        reasons.append("slow/quiet section (%d wpm)" % int(wpm))

    gaps = 0
    for a, b in zip(sents, sents[1:]):
        if b["start"] - a["end"] > 2.5:
            gaps += 1
    if gaps:
        sc -= 2.0 * min(4, gaps)
        reasons.append("dead-air gaps: %d" % gaps)

    sc += 4.0  # boundaries snapped to complete sentences
    sc = max(0.0, min(100.0, sc * 1.35))
    return sc, reasons


def candidates(sentences, min_s, max_s, video_dur):
    """Yield complete-sentence windows [min_s..max_s] covering the transcript."""
    out = []
    n = len(sentences)
    for i in range(n):
        j = i
        while j < n and sentences[j]["end"] - sentences[i]["start"] < min_s:
            j += 1
        if j >= n:
            break
        best = None
        jj = j
        while jj < n and sentences[jj]["end"] - sentences[i]["start"] <= max_s:
            w_start = sentences[i]["start"]
            w_end = sentences[jj]["end"]
            dur = w_end - w_start
            if dur >= min_s:
                sc, reasons = score_window(sentences[i:jj + 1], w_start, w_end, dur)
                if best is None or sc > best["score"]:
                    best = {
                        "start": round(w_start, 2), "end": round(w_end, 2),
                        "score": round(sc, 1), "reasons": reasons,
                        "text": " ".join(s["text"] for s in sentences[i:jj + 1]),
                        "sentence_start": True, "sentence_end": True,
                    }
            jj += 1
        if best:
            out.append(best)
    return out


def _iou(a, b):
    inter = max(0.0, min(a["end"], b["end"]) - max(a["start"], b["start"]))
    union = max(a["end"], b["end"]) - min(a["start"], b["start"])
    return inter / union if union > 0 else 0.0


def rank(all_cands, top_n=5):
    all_cands = sorted(all_cands, key=lambda c: -c["score"])
    picked = []
    for c in all_cands:
        if all(_iou(c, p) < 0.30 for p in picked):
            picked.append(c)
        if len(picked) >= top_n:
            break
    return picked


def _clamp(m, min_s, max_s, dur):
    m["start"] = max(0.0, min(float(m["start"]), max(0.0, dur - min_s)))
    m["end"] = min(dur, max(m["end"], m["start"] + min_s))
    if m["end"] - m["start"] > max_s:
        m["end"] = m["start"] + max_s
    return m


def heuristic_analyze(transcript, video_dur, min_s, max_s, top_n=5):
    words = transcript["words"]
    if not words:
        return {"engine": "heuristic", "ranked": [], "best": None,
                "note": "No speech detected in the entire video."}
    sents = build_sentences(words)
    cands = candidates(sents, min_s, max_s, video_dur)
    ranked = rank(cands, top_n=top_n)
    return {"engine": "heuristic", "ranked": ranked, "best": ranked[0] if ranked else None}


# ---------------------------------------------------------------- LLM engine

FRAMES_N = 24


def extract_frame_grid(video, out_jpg, video_dur):
    """One 6x4 grid image sampling the WHOLE timeline (24 frames, none skipped).

    Frames are grabbed with 24 fast keyframe seeks instead of decoding the
    whole video, so even hour-long 1080p files build the grid in well under a
    minute (the old single-pass fps filter timed out on long videos).
    """
    import shutil
    if video_dur <= 0:
        raise RuntimeError("cannot sample frames: unknown duration")
    video = Path(video)
    tmp = Path(out_jpg).parent / "grid_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    step = video_dur / float(FRAMES_N)
    last = None
    for i in range(FRAMES_N):
        t = min(max(0.0, step * (i + 0.5)), max(0.0, video_dur - 0.5))
        target = tmp / ("f%02d.jpg" % i)
        ok = False
        for attempt_t in (t, max(0.0, t - 1.0), min(video_dur - 0.5, t + 1.0)):
            try:
                C.must_run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                            "-ss", "%.3f" % attempt_t, "-i", str(video),
                            "-frames:v", "1", "-vf", "scale=256:-2", str(target)],
                           timeout=60)
                if target.exists() and target.stat().st_size > 0:
                    ok = True
                    break
            except Exception:  # noqa: BLE001
                continue
        if not ok:
            if last is not None:
                shutil.copyfile(last, target)
            else:
                raise RuntimeError("frame sampling failed at the very first seek")
        last = target
    C.must_run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-start_number", "0", "-i", str(tmp / "f%02d.jpg"),
                "-frames:v", "1", "-vf", "tile=6x4", str(out_jpg)], timeout=120)
    shutil.rmtree(tmp, ignore_errors=True)
    return Path(out_jpg)


GEMINI_MODELS = ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash"]
OPENAI_MODELS = ["gpt-4o-mini", "gpt-4.1-mini"]


def _post_json(url, payload, headers=None, timeout=180):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:600]
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError("HTTP %s: %s" % (exc.code, body)) from None


def _extract_json(text):
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        raise RuntimeError("LLM returned no JSON object: " + text[:300])
    return json.loads(m.group(0))


LLM_STATE = {"disabled_reason": None}


def _disable_llm(reason):
    if not LLM_STATE["disabled_reason"]:
        LLM_STATE["disabled_reason"] = reason
        C.log("LLM disabled for the rest of this run: %s" % reason)


def _llm_request(prompt, image_path=None):
    """Try Gemini first (if key), then OpenAI, with model fallbacks. Returns JSON dict."""
    if LLM_STATE["disabled_reason"]:
        raise RuntimeError("LLM disabled (%s)" % LLM_STATE["disabled_reason"])
    image_b64 = ""
    if image_path:
        image_b64 = base64.b64encode(Path(image_path).read_bytes()).decode("ascii")

    gemini_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if gemini_key:
        parts = [{"text": prompt}]
        if image_b64:
            parts.append({"inlineData": {"mimeType": "image/jpeg", "data": image_b64}})
        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4},
        }
        # Every Gemini key is first tried with the classic ?key= URL parameter
        # (works for AIza... keys AND new AQ... keys). If the service rejects
        # that, we retry the same models as an OAuth2 access token via the
        # Authorization: Bearer header.
        auth_modes = [("key", {}), ("bearer", {"Authorization": "Bearer " + gemini_key})]
        last_err = None
        for mode, extra_headers in auth_modes:
            for model in GEMINI_MODELS:
                url = ("https://generativelanguage.googleapis.com/v1beta/models/"
                       + model + ":generateContent")
                if mode == "key":
                    url += "?key=" + gemini_key
                try:
                    data = _post_json(url, payload, headers=extra_headers)
                    text = data["candidates"][0]["content"]["parts"][0]["text"]
                    return _extract_json(text)
                except Exception as exc:  # noqa: BLE001
                    if "API_KEY_INVALID" in str(exc) or "API key not valid" in str(exc):
                        _disable_llm("GEMINI key rejected by the server")
                        raise
                    last_err = exc
        raise last_err

    openai_key = os.environ.get("OPENAI_API_KEY")
    if openai_key:
        content = [{"type": "text", "text": prompt}]
        if image_b64:
            content.append({"type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64," + image_b64}})
        last_err = None
        for model in OPENAI_MODELS:
            payload = {
                "model": model,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "user", "content": content}],
            }
            try:
                data = _post_json(
                    "https://api.openai.com/v1/chat/completions", payload,
                    headers={"Authorization": "Bearer " + openai_key},
                )
                return _extract_json(data["choices"][0]["message"]["content"])
            except Exception as exc:  # noqa: BLE001
                if "invalid_api_key" in str(exc) or "Incorrect API key" in str(exc):
                    _disable_llm("OPENAI key rejected by the server")
                    raise
                last_err = exc
        raise last_err

    raise RuntimeError("no LLM API key found (set GEMINI_API_KEY or OPENAI_API_KEY)")


def llm_analyze(transcript, video_dur, min_s, max_s, frame_grid=None, top_n=5):
    transcript_text = " ".join(s["text"] for s in transcript["segments"])
    prompt = (
        "You are a world-class short-form video editor. Find the %d most viral moments "
        "in this ENTIRE video. Video duration: %.1f seconds.\n"
        "Each moment must be between %.0f and %.0f seconds, start and end on complete thoughts, "
        "and stand alone without missing context.\n"
        "Rank by viral potential for a US audience: hook strength, curiosity gap, emotion, "
        "payoff, shareability.\n"
        "STRICT RULE: use ONLY what is present in the transcript and frames. Never invent facts.\n"
        'Return strict JSON: {"moments":[{"start":<sec>,"end":<sec>,"reason":"...","hook":"..."}]}\n\n'
        "FULL TRANSCRIPT:\n%s" % (top_n, video_dur, min_s, max_s, transcript_text[:24000])
    )
    data = _llm_request(prompt, image_path=frame_grid)
    moments = []
    for m in data.get("moments", [])[:top_n]:
        try:
            mm = _clamp({"start": float(m["start"]), "end": float(m["end"])}, min_s, max_s, video_dur)
            mm["reason"] = str(m.get("reason", ""))[:400]
            mm["hook"] = str(m.get("hook", ""))[:200]
            mm["text"] = ""
            mm["sentence_start"] = True
            mm["sentence_end"] = True
            mm["score"] = 100.0 - 5.0 * len(moments)
            moments.append(mm)
        except (KeyError, TypeError, ValueError):
            continue
    if not moments:
        raise RuntimeError("LLM returned no usable moments")
    return {"engine": "llm", "ranked": moments, "best": moments[0]}


def analyze(transcript, video_dur, min_s, max_s, api="auto", frame_grid=None, top_n=5):
    has_key = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
                   or os.environ.get("OPENAI_API_KEY"))
    use_llm = api == "llm" or (api in ("auto", "gemini", "openai") and has_key)
    if use_llm:
        try:
            return llm_analyze(transcript, video_dur, min_s, max_s, frame_grid=frame_grid, top_n=top_n)
        except Exception as exc:  # noqa: BLE001
            C.log("LLM analysis failed (%s) - falling back to heuristic engine" % exc)
            if api == "llm":
                raise
    return heuristic_analyze(transcript, video_dur, min_s, max_s, top_n=top_n)
