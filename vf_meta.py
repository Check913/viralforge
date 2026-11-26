"""US-optimized packaging: viral title, description, tags, pinned-comment text.

Default engine is transcript-grounded heuristics (nothing is invented - every
claim comes from the video's own words). With GEMINI_API_KEY / OPENAI_API_KEY
set, an LLM rewrites everything with viral-copy craft while staying grounded.
"""
import json
import re

import vf_common as C

EMOJI_THEMES = [
    (re.compile(r"\$\s?\d|million|billion|dollars|money|rich|wealth|salary|price|cost", re.I), "💰"),
    (re.compile(r"\bbrain|mind|psycholog|memory|think|learn|habit", re.I), "🧠"),
    (re.compile(r"\bscience|study|research|experiment|data|physics|space", re.I), "🔬"),
    (re.compile(r"\bworkout|gym|health|diet|sleep|body|fitness", re.I), "💪"),
    (re.compile(r"\bbusiness|startup|company|market|brand|customer", re.I), "📈"),
    (re.compile(r"\btechnology|ai|robot|computer|software|internet", re.I), "🤖"),
    (re.compile(r"\bsuccess|motivation|discipline|dream|goal|win|failure", re.I), "🔥"),
    (re.compile(r"\bhistory|war|empire|ancient|century", re.I), "🏛️"),
    (re.compile(r"\bfood|cook|recipe|eat|kitchen", re.I), "🍽️"),
    (re.compile(r"\btravel|city|country|world|place", re.I), "🌍"),
]


def keywords(text, k=14):
    words = re.findall(r"[a-zA-Z']{3,}", text.lower())
    tf = {}
    for w in words:
        if w in vf_stopwords():
            continue
        tf[w] = tf.get(w, 0) + 1
    ranked = sorted(tf.items(), key=lambda kv: -kv[1])
    return [w for w, _ in ranked[:k]]


def vf_stopwords():
    from vf_analyze import STOPWORDS
    return STOPWORDS


def _money_quote(moment_text):
    sents = re.split(r"(?<=[.!?])\s+", moment_text.strip())
    best, best_sc = None, -1
    for s in sents:
        n_words = len(s.split())
        if not (5 <= n_words <= 22):
            continue
        low = s.lower()
        sc = 2 * len(re.findall(r"[!?]", s))
        sc += sum(1 for w in re.findall(r"[a-z']+", low) if w in ("secret", "nobody", "truth", "mistake",
                                                                  "never", "always", "insane", "crazy",
                                                                  "shocking", "unbelievable", "million"))
        sc += min(3, len(re.findall(r"\d", s)))
        if best_sc < sc:
            best, best_sc = s, sc
    if not best and sents:
        best = sents[0]
    return (best or moment_text.strip())[:110].strip()


def _theme_emoji(text):
    for rx, emoji in EMOJI_THEMES:
        if rx.search(text):
            return emoji
    return "🔥"


def _title_heuristic(moment, video_title):
    quote = _money_quote(moment["text"]).rstrip(".!? ")
    emoji = _theme_emoji(moment["text"])
    title = "%s %s" % (emoji, quote)
    # 2026 Shorts data: ~60-70 visible chars max in the feed; front-loaded
    # keywords survive truncation. The first ~40 chars carry ALL the CTR.
    if len(title) > 70:
        title = title[:67].rstrip() + "..."
    return title


def extract_hook(commentary_text, max_chars=56):
    """Short punchy on-screen hook from the VO script (first sentence).

    Used for the first-seconds hook card and the thumbnail headline.
    Quotes/dashes stripped, capped at max_chars on a word boundary.
    """
    text = " ".join(str(commentary_text or "").split())
    sents = re.split(r"(?<=[.!?])\s+", text)
    hook = sents[0] if sents else text
    hook = hook.strip().strip('"\u201c\u201d').rstrip(".!,;:")
    # drop a leading attribution like: The question nobody asks:
    hook = re.sub(r"^(this is|here is|the question nobody asks|nobody talks about "
                  r"what this actually cost)\s*[:]\s*", "", hook, flags=re.I)
    hook = hook.strip().strip('"\u201c\u201d')
    if len(hook) > max_chars:
        cut = hook[:max_chars]
        sp = cut.rfind(" ")
        hook = (cut[:sp] if sp > max_chars // 2 else cut).rstrip(",;:.")
    return hook.strip()


def _tags_heuristic(moment, video_title):
    kws = keywords(moment["text"], k=10)
    extra = ["shorts", "viral", "fyp", "youtubeshorts", "mustwatch", "viralshorts"]
    tags = []
    for t in kws + extra:
        if t not in tags:
            tags.append(t)
    out = []
    total = 0
    for t in tags:
        piece = t if total == 0 else "," + t
        if total + len(piece) > 480:
            break
        out.append(t)
        total += len(piece)
    return ",".join(out)


def _description_heuristic(moment, title, tags):
    quote = _money_quote(moment["text"])
    kws = keywords(moment["text"], k=6)
    line2 = "This moment says it all: %s" % quote if quote.lower() != moment["text"].lower() else quote
    hashtags = ["#shorts"] + ["#" + re.sub(r"[^a-z0-9]", "", k) for k in kws[:3]]
    hashtags = [h for h in hashtags if len(h) > 2][:4]
    desc = (
        "%s\n\n%s\n\n🔔 Follow for daily breakdowns of the moments everyone is talking about.\n\n%s"
        % (title.replace("&", "and"), line2, " ".join(hashtags))
    )
    return desc.strip()


def _comment_heuristic(moment):
    quote = _money_quote(moment["text"])
    q = quote.rstrip(".!? ")
    options = [
        "Be honest: did %s surprise you too? 👇" % ('"' + q[:60] + '"'),
        "Which part of this hit you the hardest? 👇",
        "Would you have done the same? 👇",
        "Agree or disagree? Defend your take 👇",
    ]
    return options[0] if len(q) > 12 else options[1]


def heuristic_packaging(moment, video_title):
    title = _title_heuristic(moment, video_title)
    tags = _tags_heuristic(moment, video_title)
    description = _description_heuristic(moment, title, tags)
    comment = _comment_heuristic(moment)
    return {"title": title, "description": description, "tags": tags, "comment": comment}


LLM_PACK_PROMPT = """You are a viral short-form packaging expert for a US audience.
Below is the transcript of the chosen video moment. Write the packaging for a YouTube Short.

STRICT RULES:
- Everything in US English.
- Use ONLY facts/statements present in the transcript. Never invent facts, names, or numbers.
- title: <= 70 characters (front-load the main keyword in the first 40 chars,
  add exactly one relevant emoji, make a specific promise).
- description: 2-4 short sentences (first line = hook), then a follow CTA line, then exactly 3-4 hashtags (first one #shorts).
- tags: comma-separated, 15-25 tags, <= 480 characters total, no '#'.
- comment: one high-engagement pinned comment (<= 200 chars) that makes viewers reply, with one emoji.
- hook_script is NOT wanted here.

MOMENT TRANSCRIPT:
%s

VIDEO TITLE: %s

Return strict JSON: {"title":"...","description":"...","tags":"...","comment":"..."}"""


def llm_packaging(moment, video_title):
    prompt = LLM_PACK_PROMPT % (moment["text"][:6000], video_title)
    from vf_analyze import _llm_request
    data = _llm_request(prompt)
    out = {
        "title": str(data.get("title", ""))[:100],
        "description": str(data.get("description", "")),
        "tags": str(data.get("tags", ""))[:480],
        "comment": str(data.get("comment", ""))[:250],
    }
    if not all(out.values()):
        raise RuntimeError("LLM packaging incomplete")
    return out


def packaging(moment, video_title, api="auto"):
    import os
    has_key = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
                   or os.environ.get("OPENAI_API_KEY"))
    if api == "llm" or (api in ("auto", "gemini", "openai") and has_key):
        try:
            return llm_packaging(moment, video_title)
        except Exception as exc:  # noqa: BLE001
            C.log("LLM packaging failed (%s) - using heuristic packaging" % exc)
            if api == "llm":
                raise
    return heuristic_packaging(moment, video_title)


# ---------------------------------------------------------------- commentary

COMMENTARY_LLM_PROMPT = """You write voice-over commentary for viral YouTube Shorts, for a US audience.
Below is the exact transcript of the chosen video moment (a clip of a longer video).

STRICT RULES:
- US English only, natural spoken style, deep-calm-intense storyteller tone.
- 25-45 words maximum. It will be read aloud over the clip.
- Grounded ONLY in the transcript below. Never invent facts, names or numbers.
- Structure: a 1-2 line hook, then the sharpest quote/statement (you may quote it), then a payoff line.
- No hashtags, no emoji, no stage directions.

MOMENT TRANSCRIPT:
%s

Return strict JSON: {"commentary":"..."}"""


def _interest(s):
    low = s.lower()
    words = re.findall(r"[a-z']+", low)
    sc = sum(1 for w in words if w in CURIOSITY_LOCAL)
    sc += 1.5 * sum(1 for w in words if w in EMOTION_LOCAL)
    sc += min(3, len(re.findall(r"\d", s)))
    return sc


from vf_analyze import CURIOSITY as CURIOSITY_LOCAL, EMOTION as EMOTION_LOCAL  # noqa: E402


def heuristic_commentary(moment, clip_dur=40.0):
    """Grounded VO script that scales with clip length. Nothing is invented.

    Structure: hook line, then the sharpest quote VERBATIM, then (for longer
    clips) the next most striking verbatim sentences from the moment, then CTA.
    """
    from vf_analyze import MONEY_RE
    full = moment["text"].strip()
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", full) if s.strip()]
    quote = _money_quote(full).rstrip(".!? ")
    text_head = full[:140]
    if "?" in text_head:
        hook = "The question nobody asks:"
    elif MONEY_RE.search(full):
        hook = "Nobody talks about what this actually cost:"
    elif re.search(r"\b(never|stop|warning|mistake|wrong)\b", text_head, re.I):
        hook = "This is the mistake almost everyone makes:"
    else:
        hook = "This is the part everyone replays:"
    cta = "Follow for more."
    budget = max(12, int((clip_dur - 1.5) * 2.45))

    parts = ['%s "%s."' % (hook, quote)]
    used = set()
    qnorm = quote.lower().rstrip(".!? ")
    for s in sorted(sents, key=_interest, reverse=True):
        sn = s.lower().rstrip(".!? ")
        if sn == qnorm or s in used:
            continue
        used.add(s)
        parts.append(s.rstrip())
        if len(" ".join(parts).split()) + len(cta.split()) >= budget - 4:
            break
    body = " ".join(parts) + " " + cta
    words = body.split()
    while len(words) > budget:
        words = words[:-1]
    return " ".join(words)


def llm_commentary(moment):
    from vf_analyze import _llm_request
    data = _llm_request(COMMENTARY_LLM_PROMPT % moment["text"][:6000])
    text = str(data.get("commentary", "")).strip()
    if not text:
        raise RuntimeError("LLM commentary empty")
    return text


def commentary(moment, clip_dur, api="auto"):
    import os
    has_key = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
                   or os.environ.get("OPENAI_API_KEY"))
    if api == "llm" or (api in ("auto", "gemini", "openai") and has_key):
        try:
            return llm_commentary(moment)
        except Exception as exc:  # noqa: BLE001
            C.log("LLM commentary failed (%s) - using grounded heuristic script" % exc)
            if api == "llm":
                raise
    return heuristic_commentary(moment, clip_dur)
