"""US-optimized packaging: viral title, description, tags, pinned-comment text.

Default engine is transcript-grounded heuristics (nothing is invented - every
claim comes from the video's own words). With GEMINI_API_KEY / OPENAI_API_KEY
set, an LLM rewrites everything with viral-copy craft while staying grounded.
"""
import json
import re
import time

import vf_common as C

# Niche-first (Education & Science), tout avec bord de mot : un mot qui passe
# ne doit jamais detourner l'emoji ("creatures" ne donne plus 🍽️, "certain"
# ne donne plus 🤖, "billions of years" ne donne plus 💰).
EMOJI_THEMES = [
    (re.compile(r"\bocean\b|\bseas?\b|\bmarine\b|\bunderwater\b|\bcoral\b|\bwhales?\b|\bsharks?\b|\bdeep sea|\btides?\b", re.I), "🌊"),
    (re.compile(r"\bspace\b|\bgalaxy|\bplanets?\b|\buniverse\b|\bcosmos\b|\bmars\b|\bmoon\b|\bsolar\b|\bcomets?\b|\bastroids?\b|\bblack hole", re.I), "🚀"),
    (re.compile(r"\bmolecules?\b|\bchemistry\b|\bchemicals?\b|\batoms?\b|\breactions?\b|\bparticles?\b|\bquantum\b|\belectrons?\b", re.I), "🧪"),
    (re.compile(r"\bdna\b|\bgenes?\b|\bgenetic\b|\bcells?\b|\bevolution\b|\bspecies\b|\borganisms?\b|\bcreatures?\b|\bextinct\b|\bdinosaurs?\b|\bproteins?\b", re.I), "🧬"),
    (re.compile(r"\bbrain\b|\bminds?\b|\bpsycholog|\bmemory\b|\bmemories\b|\bneurons?\b|\bconscious", re.I), "🧠"),
    (re.compile(r"\bearth\b|\bvolcanoes?\b|\bearthquakes?\b|\bclimate\b|\bweather\b|\bglaciers?\b|\bdeserts?\b|\bforests?\b", re.I), "🌋"),
    (re.compile(r"\bhistory\b|\bwars?\b|\bempires?\b|\bancient\b|\bcenturies?\b|\bpyramids?\b|\barchaeolog", re.I), "🏛️"),
    (re.compile(r"\bfood\b|\bcooking\b|\brecipes?\b|\bkitchen\b|\bdiets?\b", re.I), "🍽️"),
    (re.compile(r"\bworkout\b|\bgym\b|\bhealth\b|\bsleep(ing)?\b|\bfitness\b|\bmuscles?\b", re.I), "💪"),
    (re.compile(r"\bmoney\b|\bdollars?\b|\brich(es)?\b|\bwealth\b|\bsalary\b|\bprices?\b|\bcosts?\b|\bfinanc|\$\s?\d", re.I), "💰"),
    (re.compile(r"\btechnology\b|\brobots?\b|\bcomputers?\b|\bsoftware\b|\binternet\b|\bai\b|\balgorithms?\b", re.I), "🤖"),
    (re.compile(r"\bsuccess(ful)?\b|\bmotivation\b|\bdiscipline\b|\bdreams?\b|\bgoals?\b|\bfailure\b|\bhabits?\b", re.I), "🔥"),
    (re.compile(r"\bbusinesses?\b|\bstartups?\b|\bcompan(y|ies)\b|\bmarkets?\b|\bbrands?\b|\bcustomers?\b", re.I), "📈"),
    (re.compile(r"\btravel(ing|ler)?\b|\bcit(y|ies)\b|\bcountries\b|\bplaces?\b|\bmaps?\b", re.I), "🌍"),
    (re.compile(r"\bscience\b|\bstud(y|ies)\b|\bresearch(ers?)?\b|\bexperiments?\b|\bfacts?\b|\bdiscover(y|ies)\b", re.I), "🔬"),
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


def _word_interest(low):
    """Interest score of a lowercased snippet (curiosity + emotion + numbers)."""
    from vf_analyze import CURIOSITY, EMOTION
    words = re.findall(r"[a-z']+", low)
    sc = sum(1 for w in words if w in CURIOSITY)
    sc += 1.5 * sum(1 for w in words if w in EMOTION)
    sc += min(3, len(re.findall(r"\d", low)))
    return sc


def _fit_sentence(s, max_chars=110):
    """Trim a sentence to <= max_chars WITHOUT ever cutting a word."""
    s = " ".join(str(s or "").split()).strip()
    if len(s) <= max_chars:
        return s
    cut = s[:max_chars]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > max_chars // 2 else cut).rstrip(",;:- ")


def _money_quote(moment_text):
    """The sharpest COMPLETE sentence of the moment (never cut mid-word)."""
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", moment_text.strip()) if s.strip()]
    best, best_sc = None, -1
    for s in sents:
        n_words = len(s.split())
        if not (5 <= n_words <= 24):
            continue
        low = s.lower()
        sc = _word_interest(low)
        sc += 2 * len(re.findall(r"[!?]", s))
        if best_sc < sc:
            best, best_sc = s, sc
    if not best and sents:
        best = max(sents, key=lambda s: _word_interest(s.lower()))
    return _fit_sentence(best or moment_text.strip())


def _theme_emoji(text):
    for rx, emoji in EMOJI_THEMES:
        if rx.search(text):
            return emoji
    return "🔥"


# ATTENTION: l'alternative vide ("|") rendait split()[0] TOUJOURS vide ->
# sujet toujours "the ocean" -> le meme titre sur toutes les videos (bug
# constate en prod). Le separateur doit avoir des espaces des deux cotes.
TITLE_SEPARATORS = re.compile(r"\s+[\|\-\u2013\u2014\u00b7]\s+")
QUESTION_STEMS = [
    re.compile(r"^(what'?s|what is)\s+(hiding|inside|lurking|really)\s+(at|in|on|under|behind)\s+", re.I),
    re.compile(r"^(what(?:'s| is| are)?|why|how)\s+(do|does|did|is|are|was|were)\s+", re.I),
    re.compile(r"^(why|how|what)\s+", re.I),
]


def _clean_subject(chunk):
    """Human-written subject phrase extracted from the source video title."""
    chunk = " ".join(str(chunk or "").split())
    chunk = chunk.strip().strip('"\u201c\u201d\u2018\u2019').strip()
    chunk = re.sub(r"[\|#\*]+", " ", chunk).strip()
    chunk = re.sub(r"\s*\(.*?\)\s*$", "", chunk).strip()
    return chunk


def _subject_from_video_title(video_title):
    """Grounded subject/topic for the title, taken from the SOURCE title.

    The source title is human copywriting - always grammatical, always on
    topic. We never cut it mid-word and never quote the transcript raw.
    Returns (question_title_or_None, topic_short_phrase).
    """
    raw = _clean_subject(str(video_title or "").split("|")[0])
    first = TITLE_SEPARATORS.split(raw)[0] if raw else ""
    first = _clean_subject(first)
    if not first:
        return None, ""
    # Full question titles are strong packaging on their own.
    if first.endswith("?") and len(first) <= 70:
        return first, ""
    # Strip a question stem to get a plain subject: "What's Hiding at the
    # Most Solitary Place on Earth?" -> "the most solitary place on Earth".
    stem = None
    for rx in QUESTION_STEMS:
        m = rx.match(first)
        if m:
            stem = first[m.end():].strip().rstrip("?").strip()
            break
    if stem:
        words = stem.split()
        if len(words) > 9:
            stem = " ".join(words[:9])
        return None, stem
    words = [w for w in first.split() if w]
    topic = " ".join(words[:7]) if len(words) > 7 else first
    return None, topic


def _title_case_first(s):
    s = str(s or "").strip()
    if not s:
        return s
    return s[0].upper() + s[1:]


def _title_heuristic(moment, video_title):
    """Curiosity-gap title built from the SOURCE subject - never a raw quote.

    2026 packaging research: the title is a promise the thumbnail must prove;
    a mid-sentence transcript fragment reads as junk and kills CTR. We build a
    complete, front-loaded, <= 70 chars title from human-written source copy.
    """
    question, subject = _subject_from_video_title(video_title)
    if question:
        return _title_case_first(question)
    subject = (subject or "the ocean").strip()
    topic_words = [w for w in re.findall(r"[A-Za-z][A-Za-z'-]*", subject)]
    topic_short = " ".join(topic_words[:4]) if len(topic_words) > 4 else subject
    patterns = [
        "Why %s is not what you think",
        "The truth about %s",
        "What nobody tells you about %s",
        "What's really going on in %s",
        "The hidden side of %s",
        "This is how %s actually works",
        "The part of %s nobody shows you",
        "Why %s matters more than you think",
    ]
    # Deterministic rotation: same content -> same title, different content
    # varies (stable across retries, varied across videos).
    seed = sum(ord(c) for c in (subject or moment.get("text", ""))[:32])
    title = None
    for i in range(len(patterns)):
        cand = patterns[(seed + i) % len(patterns)] % topic_short
        if len(cand) <= 70:
            title = cand
            break
    if title is None:
        title = _fit_sentence("The truth about %s" % topic_short, 70)
    # "Why the Ocean Matters matters more than you think" -> collapse du mot
    # duplique quand le sujet se termine par le meme mot que le pattern.
    title = re.sub(r"\b(\w+)(\s+\1\b)+", r"\1", title, flags=re.I)
    emoji = _theme_emoji(moment["text"])
    with_emoji = "%s %s" % (emoji, title)
    return _title_case_first(with_emoji if len(with_emoji) <= 70 else title)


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


JUNK_TAGS = {"viral", "fyp", "foryou", "mustwatch", "viralshorts", "youtubeshorts",
             "trending", "tiktok", "reels", "viral_video", "explore"}


def _phrase_tags(moment, video_title, k=6):
    """Multi-word topic tags (bigrams) built from REAL phrases - not stopword
    single words. Search matches topic phrases ('deep sea', 'black holes');
    single generic words add nothing (tags are officially minor, junk tags
    are worse than none)."""
    stop = vf_stopwords()
    words = [w for w in re.findall(r"[a-zA-Z']+", moment["text"].lower())]
    grams, scores = [], {}
    for a, b in zip(words, words[1:]):
        if a in stop or b in stop or len(a) < 3 or len(b) < 3:
            continue
        g = "%s %s" % (a, b)
        scores[g] = scores.get(g, 0) + 1 + (1 if (a in words[:12] or b in words[:12]) else 0)
    for g in sorted(scores, key=lambda x: (-scores[x], x)):
        if g not in grams:
            grams.append(g)
        if len(grams) >= k:
            break
    # topic from the human-written source title
    subj_q, subj = _subject_from_video_title(video_title)
    topic = (subj_q or subj or "").lower()
    topic = re.sub(r"[^a-z0-9 ]", " ", topic)
    topic = " ".join(w for w in topic.split() if w not in stop and len(w) >= 3)
    if topic and topic not in grams:
        grams.insert(0, topic[:40])
    return grams


def _tags_heuristic(moment, video_title):
    phrases = _phrase_tags(moment, video_title, k=5)
    tags = list(phrases)
    for t in ("shorts", "education", "science", "science facts", "did you know",
              "educational shorts"):
        if t not in tags:
            tags.append(t)
    out, total = [], 0
    for t in tags:
        if t.lower() in JUNK_TAGS or len(t) < 3:
            continue
        piece = t if total == 0 else "," + t
        if total + len(piece) > 480:
            break
        out.append(t)
        total += len(piece)
    return ",".join(out)


def _description_heuristic(moment, title, tags):
    quote = _money_quote(moment["text"])
    phrase_tags = [t for t in tags.split(",") if t][:2] or ["science"]
    hashtags = ["#shorts"] + ["#" + re.sub(r"[^a-z0-9]", "", t) for t in phrase_tags]
    hashtags = [h for h in hashtags if len(h) > 2][:3]
    desc = (
        "%s\n\n%s\n\n🔔 Subscribe for a new science fact every day.\n\n%s"
        % (title.replace("&", "and"), quote, " ".join(hashtags))
    )
    return desc.strip()


def _comment_heuristic(moment):
    """Complete-sentence engagement question (never truncated mid-word)."""
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", moment["text"].strip()) if s.strip()]
    seed = sum(ord(c) for c in moment["text"][:24])
    options = [
        "Be honest - did you already know this? 👇",
        "Which part surprised you the most? 👇",
        "What should we break down next? 👇",
        "Would you have guessed this? Defend your answer 👇",
    ]
    q = options[seed % len(options)]
    if sents and 30 <= len(sents[0]) <= 90 and "?" not in sents[0]:
        fact = _fit_sentence(sents[0], 90).rstrip(".!? ")
        q = 'Did you know: "%s"? Tell me below 👇' % fact
    return q


def heuristic_packaging(moment, video_title):
    title = _title_heuristic(moment, video_title)
    tags = _tags_heuristic(moment, video_title)
    description = _description_heuristic(moment, title, tags)
    comment = _comment_heuristic(moment)
    return {"title": title, "description": description, "tags": tags,
            "comment": comment, "engine": "heuristic"}


LLM_PACK_PROMPT = """You are a world-class YouTube Shorts packaging expert (US audience).
Below is the transcript of the chosen video moment plus the SOURCE video title.
Write the packaging for the Short.

GROUNDING RULES:
- Everything in AMERICAN English for a 100%% US audience: US spelling only
  (color, realize, center, favorite, math, meter), US idiom. If the source
  text carries British spellings (colour, realise, whilst, metre), rewrite
  them American. If the transcript gives metric AND imperial values, prefer
  the imperial figure - never invent or convert numbers yourself.
- Use ONLY facts/statements present in the transcript or the source title.
  Never invent facts, names, or numbers.

CRAFT RULES (2026 Shorts research - follow exactly):
- title: <= 70 chars, a COMPLETE thought (never a truncated sentence fragment,
  never end mid-word), main keyword in the first 40 chars, one clear promise or
  curiosity gap. A short human-style question often wins. At most one emoji.
- description: line 1 = the hook promise (<= 90 chars), then ONE grounded
  teaser sentence from the transcript, then one follow CTA line, then 3
  hashtags max (first one #shorts, others real topic words - no #fyp junk).
- tags: comma-separated 10-18 TOPIC tags (multi-word phrases like "deep sea",
  "black holes", "human brain"), <= 480 chars, no '#', NO junk tags
  (no viral/fyp/mustwatch).
- comment: ONE complete engagement question (<= 160 chars) that makes viewers
  reply. It must end with a question mark. No truncation, max one emoji.

MOMENT TRANSCRIPT:
%s

VIDEO TITLE: %s

Return strict JSON: {"title":"...","description":"...","tags":"...","comment":"..."}"""


# LEARNED GUIDANCE (vf_learn): what the scraped niche winners do + what OUR
# own published videos measurably won with. Injected into EVERY LLM prompt so
# every new video is produced by a bot that knows its own track record.
_GUIDANCE = ""


def set_guidance(text):
    global _GUIDANCE
    _GUIDANCE = str(text or "")[:1600]


def _with_guidance(prompt):
    if not _GUIDANCE:
        return prompt
    return (prompt + "\n\nLEARNED GUIDANCE (measured on top Shorts of this "
            "niche and on OUR OWN published videos - follow it when it does "
            "not conflict with the rules above):\n" + _GUIDANCE)


def llm_packaging(moment, video_title):
    prompt = _with_guidance(
        LLM_PACK_PROMPT % (moment["text"][:6000], video_title))
    from vf_analyze import _llm_request
    data = _llm_request(prompt)
    out = {
        "title": str(data.get("title", ""))[:100],
        "description": str(data.get("description", "")),
        "tags": str(data.get("tags", ""))[:480],
        "comment": str(data.get("comment", ""))[:250],
        "engine": "llm",
    }
    if not all(out[k] for k in ("title", "description", "tags", "comment")):
        raise RuntimeError("LLM packaging incomplete")
    return out


def packaging(moment, video_title, api="auto"):
    from vf_analyze import llm_available
    pack = None
    if api == "llm" or (api in ("auto", "gemini", "openai") and llm_available()):
        try:
            pack = llm_packaging(moment, video_title)
        except Exception as exc:  # noqa: BLE001
            C.log("LLM packaging failed (%s) - using heuristic packaging" % exc)
            if api == "llm":
                raise
    if pack is None:
        pack = heuristic_packaging(moment, video_title)
    # US-100 (vf_us): EVERY published string is American spelling - a single
    # British word (colour/whilst/metres) on screen tells a US viewer the
    # channel is not theirs.
    import vf_us
    for k in ("title", "description", "tags", "comment"):
        if pack.get(k):
            pack[k] = vf_us.americanize(pack[k])
    return pack


# ---------------------------------------------------------------- commentary

COMMENTARY_LLM_PROMPT = """You write voice-over commentary for viral YouTube Shorts, US audience.
Below is the exact transcript of the chosen video moment (a clip of a longer video).

STRICT RULES:
- US English only, natural spoken style, deep-calm-intense storyteller tone.
- AMERICAN English only: US spelling (color, realize, center, favorite) and
  US phrasing - never a British spelling from the transcript (colour,
  realise, whilst, metre).
- 25-45 words maximum. It will be read aloud over the clip.
- Grounded ONLY in the transcript below. Never invent facts, names or numbers.
- THREE-BEAT structure (2026 retention research):
  beat 1 (0-2s hook): ONE short line, <= 12 words, that states the most
    surprising claim or asks the sharpest question - it must survive being
    heard with zero context. Never start with "This is the part..." filler.
  beat 2 (the proof): the sharpest sentence from the transcript - you may
    quote it verbatim in quotes, or compress it without changing the meaning.
  beat 3 (payoff): one short line that lands the point or flips perspective.
- End clean: the last sentence must sound finished (loop-friendly), not a
  dangling clause. A single short "Follow for more." CTA is allowed at the end
  but never mid-script.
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
    """Grounded THREE-BEAT VO script that scales with clip length.

    beat 1: content-derived hook (the strongest sentence opener of the moment,
    never a fixed filler phrase repeated on every video);
    beat 2: the sharpest verbatim sentence;
    beat 3: the payoff sentence, then (only for long clips) a soft CTA.
    Nothing is invented - every claim comes from the moment's own words.
    """
    full = moment["text"].strip()
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", full) if s.strip()]
    if not sents:
        return ""
    quote = _money_quote(full)
    qnorm = quote.lower().rstrip(".!? ")

    # beat 1: pick the strongest EARLY sentence as the spoken hook - verbatim
    # when it already reads like a hook, otherwise a tight grounded lead-in.
    early = [s for s in sents[:3] if 4 <= len(s.split()) <= 16]
    hook_s = max(early, key=_interest) if early else None
    seed = sum(ord(c) for c in full[:24])
    if hook_s and (_interest(hook_s.lower()) >= 2 or "?" in hook_s):
        beat1 = hook_s.rstrip(". ")
    else:
        lead = ("Here is a fact that sounds made up.",
                "The story behind this is stranger than you think.",
                "Nobody explains this clearly - so here it is.",
                "This is one of those facts you do not forget.")
        beat1 = lead[seed % len(lead)]

    # beat 3: payoff - the strongest LATE sentence (reveal/emotion words).
    late = sents[max(1, len(sents) - 2):]
    payoff = max(late, key=_interest) if late else sents[-1]
    cta = "Follow for more." if clip_dur >= 42 else ""

    parts = [beat1, quote]
    if payoff.lower().rstrip(".!? ") not in (qnorm, beat1.lower().rstrip(".!? ")):
        parts.append(payoff)
    budget = max(12, int((clip_dur - 1.5) * 2.45))
    body = " ".join(parts) + (" " + cta if cta else "")
    words = body.split()
    if len(words) > budget:
        # never cut the payoff: drop the CTA first, then trim middle sentences
        words = [w for w in words]
        body = " ".join(words[:budget])
        sents_keep = body.split(". ")
        if len(sents_keep) > 1:
            body = ". ".join(sents_keep[:-1]).rstrip() + "." if not body.endswith(".") else body
    return body.strip()


def llm_commentary(moment):
    from vf_analyze import _llm_request
    data = _llm_request(
        _with_guidance(COMMENTARY_LLM_PROMPT % moment["text"][:6000]))
    text = str(data.get("commentary", "")).strip()
    if not text:
        raise RuntimeError("LLM commentary empty")
    return text


def commentary(moment, clip_dur, api="auto"):
    from vf_analyze import llm_available
    if api == "llm" or (api in ("auto", "gemini", "openai") and llm_available()):
        try:
            return llm_commentary(moment)
        except Exception as exc:  # noqa: BLE001
            C.log("LLM commentary failed (%s) - using grounded heuristic script" % exc)
            if api == "llm":
                raise
    script = heuristic_commentary(moment, clip_dur)
    if not script.strip():
        # Fail FAST with a clear reason instead of sending an empty script to
        # edge-tts, which burned 5 retries per attempt on CI run 46197495183.
        raise RuntimeError(
            "empty commentary script (LLM failed and the moment carries no "
            "transcript text)")
    return script


# ---------------------------------------------------------------- quality gate


def validate_package(title, description, tags, comment, hook_text="",
                     credit_in_desc=True, dup_titles=None):
    """Return a list of blocking issues (empty = package may be published).

    This is the last line of defense BEFORE upload: a package with a broken
    title, junk tags or a truncated pinned comment NEVER reaches YouTube.
    Every rule below maps to an observed production defect.
    """
    issues = []
    title = str(title or "").strip()
    if dup_titles is not None:
        # structural anti-double (user-reported: the SAME title shipped on two
        # videos 1h apart): a used title can never pass the gate again.
        import vf_us
        if vf_us.norm_title(title) in {vf_us.norm_title(x) for x in dup_titles}:
            issues.append("duplicate title already used on a previous video")
    if len(title) < 15:
        issues.append("title too short (<15 chars)")
    if len(title) > 100:
        issues.append("title too long (>100 chars)")
    if title.endswith("...") or title.endswith(".."):
        issues.append("title truncated (ends with '...')")
    if re.search(r"[a-z]{3}\.\.\.$", title, re.I):
        issues.append("title ends mid-word")
    if len(title.split()) < 3:
        issues.append("title has <3 words")
    if re.search(r"[\s,;:-]", title[-1:] or " "):
        issues.append("title ends with dangling punctuation")

    tag_list = [t.strip() for t in str(tags or "").split(",") if t.strip()]
    if len(tag_list) < 6:
        issues.append("too few tags (<6): %s" % tag_list[:4])
    junk = [t for t in tag_list if t.lower() in JUNK_TAGS]
    if junk:
        issues.append("junk spam tags present: %s" % junk)
    singles = [t for t in tag_list if " " not in t and len(t) < 4]
    if len(singles) > 2:
        issues.append("stopword-ish single-word tags dominate: %s" % singles[:4])

    desc = str(description or "")
    if len(desc.strip()) < 80:
        issues.append("description too short (<80 chars)")
    if credit_in_desc and "Source video:" not in desc:
        issues.append("description missing source credit")

    c = str(comment or "").strip()
    if len(c) < 20:
        issues.append("pinned comment too short (<20 chars)")
    # A single trailing emoji after the '?' is fine ("...next? 👇"), what is
    # NOT fine is a cut-off sentence. Strip trailing emojis/punctuation first.
    c_test = re.sub(r"[\U0001F000-\U0001FAFF\u2190-\u21FF\u2600-\u27BF\uFE0F\u200D\s!]+$", "", c)
    if not c_test.endswith(("?", "!")):
        issues.append("pinned comment does not end cleanly: %r" % c[-24:])

    h = str(hook_text or "").strip()
    if h:
        if len(h) > 60:
            issues.append("hook card text too long (%d chars)" % len(h))
        if len(h) < 8:
            issues.append("hook card text too short")
    return issues


# --------------------------------------------------------------- movie niche
# MOVIE PACKAGING (user pivot: striking-scene edits of trending US movies).
# Same contract as the education packaging (title/description/tags/comment)
# plus "hook": the burned on-screen text of the first ~2 seconds.
_MOVIE_FALLBACK_HOOKS = [
    "THE SCENE EVERYONE IS TALKING ABOUT",
    "THE MOMENT THAT BROKE THE INTERNET",
    "NOBODY EXPECTED THIS SCENE",
    "THE MOST ICONIC SCENE OF THE YEAR",
    "THIS SCENE LIVES RENT-FREE",
]
_MOVIE_TAG_BASE = ["movie scene", "movie edit", "movie clip", "4k edit",
                   "movie shorts", "iconic scene"]

# v5 TITLE ROTATION: the old heuristic emitted ONE title shape
# ("{movie} | {hook} | 4K Edit") for every video - five 'Moonwalker' uploads
# in ~34 h looked near-identical (repetition kills CTR for returning
# viewers AND YouTube's title-similarity handling). Six distinct formats,
# deterministic per (movie, day) so consecutive videos of the same film
# differ and the same video keeps its title across retries (stable CRC32,
# NOT randomized hash()). Formats come from the 2026 Shorts research:
# curiosity gap, open loop, POV framing, social proof.
_MOVIE_TITLE_TEMPLATES = [
    "{hook} — {movie} 4K",
    "{movie}: {hook}",
    "POV: {hook_lower} — {movie}",
    "The {movie} scene nobody saw coming",
    "{hook}? Watch what happens next ({movie})",
    "{movie} — this scene broke everyone",
]

# v5 COMMENT ROTATION: polarized choice questions (research: binary/ranking
# CTAs drive the reply rate; a single repeated question reads as spam).
_MOVIE_COMMENT_POOL = [
    "Which moment hit harder - this scene or the sequel? 👇",
    "Be honest: did you catch this detail the first time? 👇",
    "Where does this rank among the best scenes of the year? 👇",
    "Would you have made the same choice? Yes or no? 👇",
    "What is the ONE scene that tops this? 👇",
    "Who was right here - and who crossed the line? 👇",
]


def _stable_day_index(*parts, n=1, salt=""):
    """Deterministic per-day rotation index (stable across processes).

    Python's hash() is per-process randomized; CRC32 is not. Same movie on
    the same day = same index everywhere; a new day = a new format.
    """
    import zlib
    key = "|".join(str(p) for p in parts) + "|" + salt
    day = int(time.time() // 86400)
    return (zlib.crc32(key.encode("utf-8")) + day) % max(1, int(n))

LLM_MOVIE_PACK_PROMPT = """You are a world-class YouTube Shorts packaging expert (US audience).
Below is the transcript of the chosen SCENE of the trending movie "%s" (the edit runs %.0f seconds).
Write the packaging for the Short.

GROUNDING RULES:
- US English only (color, realize, center, favorite). Grounded ONLY in the
  scene transcript and the movie title. Never invent facts, names or numbers.

CRAFT RULES (2026 Shorts research - follow exactly):
- title: <= 70 chars, a COMPLETE thought (never truncated), the movie keyword
  in the first 40 chars, one clear curiosity gap. At most one emoji.
- OPEN LOOP contract: the title + hook promise a payoff that the SCENE only
  delivers at its END - never spoil the payoff in the title (completion is
  the #1 Shorts ranking signal; a spoiled payoff kills watch-through).
- description: line 1 = the hook promise (<= 90 chars), then ONE grounded
  teaser from the scene, then one follow CTA line, then 3 hashtags max
  (first one #shorts, others real topic words - no #fyp junk).
- tags: comma-separated 8-14 TOPIC tags (multi-word phrases, MUST include the
  movie title), <= 480 chars, no '#', no junk tags (no viral/fyp/mustwatch).
- comment: ONE POLARIZED engagement question (<= 160 chars) - binary choices
  (team A vs team B, yes/no, rank it) drive the reply rate far more than
  open questions. It must end with a question mark. No truncation, max one
  emoji. NEVER reuse a phrasing that asks viewers to 'subscribe' or 'like'
  (dead CTAs on Shorts; the reply is the signal).
- hook: the burned on-screen text of the first 1.5 seconds (<= 42 chars,
  UPPERCASE, maximum punch, no quotes) - retention is decided before 2s.

SCENE TRANSCRIPT:
%s

MOVIE: %s

Return strict JSON: {"title":"...","description":"...","tags":"...","comment":"...","hook":"..."}"""


def _movie_hook_fallback(movie_title, scene_text):
    """Scene-derived hook, deterministic rotation when the transcript is mute."""
    h = ""
    try:
        h = (extract_hook(scene_text or "", max_chars=42) or "").strip()
    except Exception:  # noqa: BLE001
        h = ""
    if h and len(h) >= 8 and not h.lower().startswith("this video"):
        return h.upper()
    idx = _stable_day_index(movie_title, "hook", n=len(_MOVIE_FALLBACK_HOOKS))
    return _MOVIE_FALLBACK_HOOKS[idx]


def _movie_title_v5(movie_title, hook):
    """Rotating title formats (validate_package-safe: >=15 chars, <=100)."""
    mt = _fit_sentence(movie_title, 48)
    hk = _fit_sentence(hook.rstrip("!?,.:; \"'"), 42)
    hk_lower = (hk[:1].lower() + hk[1:]) if hk else hk
    idx = _stable_day_index(movie_title, "title", n=len(_MOVIE_TITLE_TEMPLATES))
    title = _MOVIE_TITLE_TEMPLATES[idx].format(movie=mt, hook=hk,
                                               hook_lower=hk_lower)
    title = title.rstrip(" !?.,:;-")
    if len(title) < 15 or title.count(" ") < 2:
        title = "%s — %s" % (hk, mt)               # safe rebuild
    if len(title) > 100:
        title = ("%s — %s 4K" % (hk, mt))[:100].rstrip(" !?.,:;-")
    return title


def _movie_hashtag(movie_title):
    """Franchise hashtag (recherche 2026 : les hashtags SPECIFIques
    surperforment les generiques ; '#TheHoliday'-style est la convention
    YouTube). Vide si le titre normalise fait < 4 caracteres."""
    t = re.sub(r"[^a-z0-9]+", "", str(movie_title or "").lower())
    return ("#" + t[:20]) if len(t) >= 4 else ""


def _movie_packaging_heuristic(movie_title, scene_text, dur):
    movie_title = str(movie_title or "").strip() or "This Movie"
    hook = _movie_hook_fallback(movie_title, scene_text)
    hook = hook.rstrip("!?,.:; \"'").strip() or "THE SCENE EVERYONE IS TALKING ABOUT"
    title = _movie_title_v5(movie_title, hook)
    tags = [t for t in _MOVIE_TAG_BASE]
    clean = re.sub(r"[^a-z0-9 ]+", " ", movie_title.lower()).strip()
    clean = re.sub(r"\s+", " ", clean)
    # v5.1-viralite : les titres d'un SEUL mot ('Dune') sont des mots-cles
    # de recherche majeurs - l'ancienne regle (>=6 chars ET multi-mots) les
    # laissait tomber.
    if len(clean) >= 4 and clean not in tags:
        tags.insert(0, clean)
    tags = tags[:14]
    fht = _movie_hashtag(movie_title)
    description = (
        "%s — the scene from %s everyone keeps replaying, cut in 4K for "
        "Shorts.\n\n"
        "The moment fans can't stop watching - in the sharpest cut. Watch "
        "till the last second: the ending flips it.\n\n"
        "Which moment hit hardest? Comment your pick - I read every reply.\n\n"
        "Subscribe for the next iconic scene - a new cut every hour.\n\n"
        "#shorts #movie #edit%s"
        % (hook.title() if hook.isupper() else hook, movie_title,
           (" %s" % fht) if fht else ""))
    if len(description.strip()) < 80:
        description += "\n\nThe most talked-about scene of the moment, edited for Shorts."
    c_idx = _stable_day_index(movie_title, "comment", n=len(_MOVIE_COMMENT_POOL))
    comment = _MOVIE_COMMENT_POOL[c_idx]
    return {"title": title, "description": description, "tags": ", ".join(tags),
            "comment": comment, "hook": hook, "engine": "heuristic-v5"}


def llm_movie_packaging(movie_title, scene_text, dur=45.0):
    # 4 placeholders in the template: movie title, duration, transcript,
    # movie title again (a wrong order once fed the %.0f slot a STRING ->
    # 'must be real number, not str' -> silent heuristic fallback).
    prompt = _with_guidance(LLM_MOVIE_PACK_PROMPT
                            % (str(movie_title or ""), float(dur or 45.0),
                               str(scene_text or "")[:6000],
                               str(movie_title or "")))
    from vf_analyze import _llm_request
    data = _llm_request(prompt)
    fallback_hook = _movie_hook_fallback(movie_title, scene_text)
    out = {
        "title": str(data.get("title", ""))[:100],
        "description": str(data.get("description", "")),
        "tags": str(data.get("tags", ""))[:480],
        "comment": str(data.get("comment", ""))[:250],
        "hook": (str(data.get("hook", "")).strip()[:42] or fallback_hook),
        "engine": "llm",
    }
    if not all(out[k] for k in ("title", "description", "tags", "comment")):
        raise RuntimeError("LLM movie packaging incomplete")
    return out


def movie_packaging(movie_title, scene_text, dur=45.0, api="auto"):
    """Packaging for the MOVIE niche (heuristic + LLM variant)."""
    pack = None
    from vf_analyze import llm_available
    if api == "llm" or (api in ("auto", "gemini", "openai") and llm_available()):
        try:
            pack = llm_movie_packaging(movie_title, scene_text, dur)
        except Exception as exc:  # noqa: BLE001
            C.log("LLM movie packaging failed (%s) - heuristic movie packaging"
                  % str(exc)[:140])
            if api == "llm":
                raise
    if pack is None:
        pack = _movie_packaging_heuristic(movie_title, scene_text, dur)
    import vf_us
    for k in ("title", "description", "tags", "comment", "hook"):
        if pack.get(k):
            pack[k] = vf_us.americanize(pack[k])
    return pack
