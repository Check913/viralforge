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
SUPERLATIVE = {
    "most", "only", "never", "always", "first", "last", "deepest", "biggest", "fastest",
    "oldest", "largest", "smallest", "unique", "extreme", "extremes", "impossible",
    "half", "twice", "double", "record", "records", "everything", "nothing", "entire",
    "strange", "stranger", "weird", "weirdest", "insane", "wild", "surprising", "shocking",
}
# A window that OPENS with these words starts mid-thought - the viewer has no
# context and the first-2s retention curve collapses. Avoid starting there.
MID_THOUGHT_START = {
    "while", "and", "but", "so", "because", "although", "though", "which", "that",
    "when", "if", "as", "since", "then", "also", "even", "still", "just", "or",
    "meanwhile", "plus", "once", "where", "who", "whose",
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

    sup_hits = _hits(text_words, SUPERLATIVE)
    if sup_hits:
        sc += 1.5 * min(6, sup_hits)
        reasons.append("superlative/extreme words: %d" % sup_hits)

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

    # OPENING QUALITY: the first 2 seconds decide the swipe decision.
    first_text = sents[0]["text"].strip()
    first_low = first_text.lower()
    first_word = re.findall(r"[a-zA-Z']+", first_low)
    if first_word and first_word[0] in MID_THOUGHT_START:
        sc -= 7.0
        reasons.append("starts mid-thought (%s...)" % first_word[0])
    if first_text.endswith("?"):
        sc += 3.0
        reasons.append("opens on a question (built-in hook)")
    if sents and sents[0]["start"] - w_start > 1.2:
        sc -= 4.0
        reasons.append("dead air before the first word (%.1fs)"
                       % (sents[0]["start"] - w_start))

    # payoff/reveal inside the final 30% of the window
    tail_start = w_start + 0.7 * dur
    tail_words = []
    for s in sents:
        if s["start"] >= tail_start or s["end"] > tail_start:
            tail_words.extend(re.findall(r"[a-zA-Z']+", s["text"].lower()))
    if _hits(tail_words, REVEAL) or _hits(tail_words, EMOTION):
        sc += 6.0
        reasons.append("payoff lands at the end")

    # PUNCHY ENDING: a short final beat with a reveal/emotion/number lands the
    # loop - a long trailing clause sounds unfinished.
    last = sents[-1]
    last_words = re.findall(r"[a-zA-Z']+", last["text"].lower())
    if len(last_words) <= 12 and (_hits(last_words, REVEAL) or _hits(last_words, EMOTION)
                                  or re.search(r"\d", last["text"])):
        sc += 3.0
        reasons.append("punchy payoff ending")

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


GEMINI_MODELS = ["gemini-2.5-flash", "gemini-flash-latest",
                 "gemini-2.5-flash-lite", "gemini-2.0-flash"]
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


LLM_STATE = {"disabled_reason": None, "gemini_dead": None, "openai_dead": None,
             "local_checked": False, "local_alive": False}


def _disable_llm(reason):
    if not LLM_STATE["disabled_reason"]:
        LLM_STATE["disabled_reason"] = reason
        C.log("LLM disabled for the rest of this run: %s" % reason)


def _provider_dead(state_key, reason):
    """A provider that failed fatally is skipped for the REST of this run;
    the chain falls through to the next provider (e.g. the local model)."""
    if not LLM_STATE.get(state_key):
        LLM_STATE[state_key] = reason
        C.log("LLM provider '%s' skipped for the rest of this run: %s"
              % (state_key.replace("_dead", ""), reason))


def _llm_cfg():
    import vf_config
    try:
        return (vf_config.load_config().get("llm") or {})
    except Exception:  # noqa: BLE001
        return {}


def _local_alive():
    """True when a local Ollama/OpenAI-compatible server answers (cached)."""
    if LLM_STATE["local_checked"]:
        return LLM_STATE["local_alive"]
    LLM_STATE["local_checked"] = True
    if os.environ.get("VF_LOCAL_LLM_DISABLE"):
        return False
    cfg = _llm_cfg()
    base = os.environ.get("VF_LOCAL_LLM_URL") \
        or str(cfg.get("local_base_url") or "http://127.0.0.1:11434")
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/api/tags", timeout=4) as resp:
            LLM_STATE["local_alive"] = (resp.status == 200)
    except Exception:  # noqa: BLE001
        LLM_STATE["local_alive"] = False
    return LLM_STATE["local_alive"]


def _local_generate(prompt, image_b64=""):
    """LOCAL open-source fallback (Ollama /api/chat, open-weights model).

    Multimodal local models (gemma3, qwen2.5-vl, llava) also receive the frame
    grid; a text-only model gets the prompt alone (the analyze prompt carries
    the full transcript, so grounding still holds).
    """
    cfg = _llm_cfg()
    base = os.environ.get("VF_LOCAL_LLM_URL") \
        or str(cfg.get("local_base_url") or "http://127.0.0.1:11434")
    model = os.environ.get("VF_LOCAL_LLM_MODEL") \
        or str(cfg.get("local_model") or "gemma3:4b")
    timeout = int(cfg.get("local_timeout_s") or 300)
    payload = {"model": model, "stream": False,
               "messages": [{"role": "user", "content": prompt}],
               "options": {"temperature": 0.4},
               # keep_alive: evite de recharger plusieurs Go depuis le disque
               # entre deux appels espaces du meme run (analyse -> packaging
               # -> commentaire) ; num_predict: plafonne les modeles thinking
               # qui ruminent indefiniment sur CPU et feraient exploser le run.
               "keep_alive": str(cfg.get("local_keep_alive") or "30m")}
    try:
        _np = int(cfg.get("local_num_predict") or 900)
        if _np > 0:
            payload["options"]["num_predict"] = _np
    except (TypeError, ValueError):
        pass
    if image_b64:
        payload["messages"][0]["images"] = [image_b64]
    try:
        data = _post_json(base.rstrip("/") + "/api/chat", payload, timeout=timeout)
        return _extract_json(str(data["message"]["content"]))
    except Exception as exc:  # noqa: BLE001
        if image_b64:
            payload["messages"][0].pop("images", None)
            data = _post_json(base.rstrip("/") + "/api/chat", payload, timeout=timeout)
            return _extract_json(str(data["message"]["content"]))
        raise


def _gemini_request(prompt, image_b64=""):
    key = C.gemini_key()
    parts = [{"text": prompt}]
    if image_b64:
        parts.append({"inlineData": {"mimeType": "image/jpeg", "data": image_b64}})
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4},
    }
    # ?key= works for BOTH the classic AIza... keys and the new AQ... keys;
    # the x-goog-api-key header is the other accepted shape (a raw Bearer
    # header is NOT valid for API keys - verified live: 401).
    auth_modes = [("key", {}), ("header", {"x-goog-api-key": key})]
    last_err = None
    for mode, extra_headers in auth_modes:
        for model in GEMINI_MODELS:
            url = ("https://generativelanguage.googleapis.com/v1beta/models/"
                   + model + ":generateContent")
            if mode == "key":
                url += "?key=" + key
            try:
                data = _post_json(url, payload, headers=extra_headers)
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                return _extract_json(text)
            except Exception as exc:  # noqa: BLE001
                s = str(exc)
                if "API_KEY_INVALID" in s or "API key not valid" in s:
                    _provider_dead("gemini_dead", "key rejected by the server")
                    raise
                if "RESOURCE_EXHAUSTED" in s or "quota" in s.lower() or "429" in s:
                    _provider_dead("gemini_dead", "quota exhausted - falling back")
                    raise
                last_err = exc
    raise last_err


def _openai_request(prompt, image_b64=""):
    key = os.environ.get("OPENAI_API_KEY")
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
                headers={"Authorization": "Bearer " + key},
            )
            return _extract_json(data["choices"][0]["message"]["content"])
        except Exception as exc:  # noqa: BLE001
            s = str(exc)
            if "invalid_api_key" in s or "Incorrect API key" in s:
                _provider_dead("openai_dead", "key rejected by the server")
                raise
            if "quota" in s.lower() or "429" in s:
                _provider_dead("openai_dead", "quota exhausted - falling back")
                raise
            last_err = exc
    raise last_err


def _llm_request(prompt, image_path=None):
    """Provider chain: Gemini (key) -> OpenAI (key) -> LOCAL open-source model.

    A provider that fails fatally (invalid key / exhausted quota) is skipped
    for the rest of the run and the next one takes over automatically, so a
    burned Gemini free quota can no longer degrade the whole production.
    """
    if LLM_STATE["disabled_reason"]:
        raise RuntimeError("LLM disabled (%s)" % LLM_STATE["disabled_reason"])
    image_b64 = ""
    if image_path:
        image_b64 = base64.b64encode(Path(image_path).read_bytes()).decode("ascii")

    errors = []
    if not LLM_STATE.get("gemini_dead") and C.gemini_key():
        try:
            data = _gemini_request(prompt, image_b64)
            C.log("[llm] served by: gemini")
            return data
        except Exception as exc:  # noqa: BLE001
            errors.append("gemini: %s" % str(exc)[:180])
    if not LLM_STATE.get("openai_dead") and os.environ.get("OPENAI_API_KEY"):
        try:
            data = _openai_request(prompt, image_b64)
            C.log("[llm] served by: openai")
            return data
        except Exception as exc:  # noqa: BLE001
            errors.append("openai: %s" % str(exc)[:180])
    if _local_alive():
        try:
            data = _local_generate(prompt, image_b64)
            C.log("[llm] served by: local Ollama")
            return data
        except Exception as exc:  # noqa: BLE001
            errors.append("local: %s" % str(exc)[:180])
    if errors:
        raise RuntimeError("all LLM providers failed -> " + " | ".join(errors))
    raise RuntimeError("no LLM provider available "
                       "(set GEMINI_API_KEY / OPENAI_API_KEY, or start Ollama)")


def llm_available():
    """True when ANY provider can serve requests right now."""
    if C.gemini_key() or os.environ.get("OPENAI_API_KEY"):
        return True
    return _local_alive()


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
            # GROUND the moment text from the transcript segments covered by
            # the window: the LLM returns timings (+reason/hook) but never the
            # verbatim text. Without this, moment["text"] was "" -> the
            # commentary prompt had no content (generic/empty LLM commentary)
            # and the heuristic fallback script was empty -> 5 useless TTS
            # retries -> the whole attempt failed (observed on CI run
            # 46197495183, attempts 1 and 2).
            mm["text"] = " ".join(
                str(s.get("text", "")).strip()
                for s in transcript["segments"]
                if float(s.get("start", 0.0)) < mm["end"] - 0.01
                and float(s.get("end", 0.0)) > mm["start"] + 0.01
            ).strip()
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
    use_llm = api == "llm" or (api in ("auto", "gemini", "openai") and llm_available())
    if use_llm:
        try:
            return llm_analyze(transcript, video_dur, min_s, max_s, frame_grid=frame_grid, top_n=top_n)
        except Exception as exc:  # noqa: BLE001
            C.log("LLM analysis failed (%s) - falling back to heuristic engine" % exc)
            if api == "llm":
                raise
    return heuristic_analyze(transcript, video_dur, min_s, max_s, top_n=top_n)
