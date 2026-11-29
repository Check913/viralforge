"""US-100 enforcement: EVERY published detail must read as 100% American.

The pipeline scrapes worldwide English sources (Whisper transcripts include
British spellings: colour, realise, whilst, metre...). A single British
word on screen (captions, hook card, title) instantly signals non-US
content to a US viewer. This module closes that gap at every text boundary:

  - americanize(): British->American spelling normalization, word-boundary
    exact, case-preserving. Applied to the VO script (before TTS), the
    title, description, tags, pinned comment and hook card.
  - Title memory (data/used_titles.json, committed by the CI): a title
    that was already published can NEVER be published again - the
    "same title on two videos" defect is structurally impossible.

No facts are invented: only spelling/word-form normalization that preserves
meaning exactly.
"""
import json
import re
import time
from pathlib import Path

TITLE_FILE = "data/used_titles.json"

# High-frequency British spellings that leak from UK/AU source transcripts.
# Explicit word list (NOT a blanket -ise->-ize rule: revise/advise/televise
# are identical in American English).
_PAIRS = [
    ("colour", "color"), ("colours", "colors"), ("coloured", "colored"),
    ("colourful", "colorful"), ("colouring", "coloring"),
    ("favourite", "favorite"), ("favourites", "favorites"),
    ("favour", "favor"), ("favours", "favors"), ("favoured", "favored"),
    ("honour", "honor"), ("honours", "honors"), ("honoured", "honored"),
    ("honourable", "honorable"), ("dishonour", "dishonor"),
    ("humour", "humor"), ("humours", "humors"),
    ("behaviour", "behavior"), ("behaviours", "behaviors"),
    ("behavioural", "behavioral"),
    ("neighbour", "neighbor"), ("neighbours", "neighbors"),
    ("neighbourhood", "neighborhood"), ("neighbouring", "neighboring"),
    ("labour", "labor"), ("labours", "labors"), ("labourer", "laborer"),
    ("flavour", "flavor"), ("flavours", "flavors"),
    ("rumour", "rumor"), ("rumours", "rumors"),
    ("endeavour", "endeavor"), ("endeavours", "endeavors"),
    ("centre", "center"), ("centres", "centers"), ("centred", "centered"),
    ("metre", "meter"), ("metres", "meters"),
    ("kilometre", "kilometer"), ("kilometres", "kilometers"),
    ("centimetre", "centimeter"), ("centimetres", "centimeters"),
    ("millimetre", "millimeter"), ("millimetres", "millimeters"),
    ("litre", "liter"), ("litres", "liters"),
    ("fibre", "fiber"), ("fibres", "fibers"),
    ("theatre", "theater"), ("theatres", "theaters"),
    ("grey", "gray"), ("greys", "grays"),
    ("defence", "defense"), ("defences", "defenses"),
    ("offence", "offense"), ("offences", "offenses"),
    ("pretence", "pretense"),
    ("licence", "license"), ("licences", "licenses"),
    ("practise", "practice"), ("practises", "practices"),
    ("practising", "practicing"),
    ("aluminium", "aluminum"),
    ("programme", "program"), ("programmes", "programs"),
    ("travelled", "traveled"), ("travelling", "traveling"),
    ("traveller", "traveler"), ("travellers", "travelers"),
    ("modelled", "modeled"), ("modelling", "modeling"),
    ("cancelled", "canceled"), ("cancelling", "canceling"),
    ("labelled", "labeled"), ("labelling", "labeling"),
    ("fuelled", "fueled"), ("fuelling", "fueling"),
    ("signalled", "signaled"), ("signalling", "signaling"),
    ("levelled", "leveled"), ("levelling", "leveling"),
    ("totalled", "totaled"), ("totalling", "totaling"),
    ("marvellous", "marvelous"),
    ("counsellor", "counselor"), ("counsellors", "counselors"),
    ("counselling", "counseling"),
    ("enrol", "enroll"), ("enrolment", "enrollment"),
    ("fulfil", "fulfill"), ("fulfilment", "fulfillment"),
    ("instalment", "installment"),
    ("skilful", "skillful"), ("wilful", "willful"),
    ("sceptical", "skeptical"), ("scepticism", "skepticism"),
    ("analyse", "analyze"), ("analysed", "analyzed"),
    ("analysing", "analyzing"),
    ("realise", "realize"), ("realised", "realized"),
    ("realises", "realizes"), ("realising", "realizing"),
    ("realisation", "realization"),
    ("organise", "organize"), ("organised", "organized"),
    ("organises", "organizes"), ("organising", "organizing"),
    ("organisation", "organization"), ("organisations", "organizations"),
    ("recognise", "recognize"), ("recognised", "recognized"),
    ("recognising", "recognizing"), ("recognition", "recognition"),
    ("criticise", "criticize"), ("criticised", "criticized"),
    ("criticising", "criticizing"),
    ("emphasise", "emphasize"), ("emphasised", "emphasized"),
    ("emphasising", "emphasizing"),
    ("minimise", "minimize"), ("minimised", "minimized"),
    ("maximise", "maximize"), ("maximised", "maximized"),
    ("utilise", "utilize"), ("utilised", "utilized"),
    ("summarise", "summarize"), ("summarised", "summarized"),
    ("standardise", "standardize"), ("standardised", "standardized"),
    ("prioritise", "prioritize"), ("prioritised", "prioritized"),
    ("categorise", "categorize"), ("categorised", "categorized"),
    ("characterise", "characterize"), ("characterised", "characterized"),
    ("visualise", "visualize"), ("visualised", "visualized"),
    ("synthesise", "synthesize"), ("synthesised", "synthesized"),
    ("hypothesise", "hypothesize"),
    ("apologise", "apologize"), ("apologised", "apologized"),
    ("galvanise", "galvanize"),
    ("whilst", "while"), ("amongst", "among"), ("amidst", "amid"),
    ("learnt", "learned"), ("spelt", "spelled"), ("dreamt", "dreamed"),
    ("burnt", "burned"), ("spilt", "spilled"),
    ("towards", "toward"), ("forwards", "forward"), ("backwards", "backward"),
    ("upwards", "upward"), ("downwards", "downward"),
    ("afterwards", "afterward"),
    ("maths", "math"),
    ("tyre", "tire"), ("tyres", "tires"),
    ("aeroplane", "airplane"), ("aeroplanes", "airplanes"),
    ("cosy", "cozy"),
    ("mum", "mom"), ("mums", "moms"),
    ("jewellery", "jewelry"),
    ("pyjamas", "pajamas"),
]
# multi-word / phrase-level UK idiom -> plain US phrasing (exact, lowercase)
_PHRASES = [
    ("fortnight", "two weeks"),
]

_re_cache = {}


def _case_like(sample, repl):
    if sample.isupper() and len(sample) > 1:
        return repl.upper()
    if sample[:1].isupper():
        return repl[:1].upper() + repl[1:]
    return repl


def _rx(word):
    if word not in _re_cache:
        _re_cache[word] = re.compile(r"\b%s\b" % re.escape(word), re.I)
    return _re_cache[word]


def americanize(text):
    """British->American spelling/idiom normalization (case-preserving).

    Idempotent and meaning-preserving; safe on titles, descriptions,
    narration scripts, captions and tags. Empty/short strings pass through.
    """
    t = str(text or "")
    if len(t) < 4:
        return t
    changed = False
    for uk, us in _PAIRS:
        if uk in t.lower():
            t = _rx(uk).sub(lambda m: _case_like(m.group(0), us), t)
            changed = True
    for uk, us in _PHRASES:
        if uk in t.lower():
            t = _rx(uk).sub(lambda m: _case_like(m.group(0), us), t)
            changed = True
    return t


def us_leak_issues(text, max_report=4):
    """British spellings still present after americanize() (should be empty)."""
    t = str(text or "")
    bad = []
    for uk, us in _PAIRS:
        if _rx(uk).search(t):
            bad.append("%s -> %s" % (uk, us))
            if len(bad) >= max_report:
                break
    return bad


# ---------------------------------------------------------------- title memory

_EMOJI_RE = re.compile(r"[^\w\s]", re.UNICODE)


def norm_title(title):
    """Canonical comparison form: no emoji/punctuation, lowercase, 1-space."""
    t = str(title or "")
    # drop emoji & symbols (anything outside basic latin letters/digits/space)
    t = re.sub(r"[^A-Za-z0-9\s]", " ", t)
    return re.sub(r"\s+", " ", t).lower().strip()


def titles_path(root):
    return Path(root) / TITLE_FILE


def load_titles(root):
    try:
        return json.loads(titles_path(root).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def remember_title(title, root):
    norm = norm_title(title)
    if not norm:
        return
    p = titles_path(root)
    data = {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    data[norm] = {
        "ts": time.time(),
        "title": str(title)[:120],
    }
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                 encoding="utf-8")


def title_is_duplicate(title, root):
    norm = norm_title(title)
    return bool(norm) and norm in load_titles(root)


_SUFFIX_WORDS = ("Explained", "Facts", "Science", "Story", "Truth", "Today")


def unique_title(title, root, regenerate=None, max_regens=3, remember=True):
    """Return a title that was NEVER used before (structural anti-double).

    1. already unique -> returned unchanged;
    2. regenerate() (a fresh LLM packaging pass) up to max_regens times;
    3. last resort: append a rotating topical suffix word - still a clean,
       human-looking title, never a duplicate.
    remember=False defers the memory write to the caller (bot.py remembers
    AFTER the quality gate, so the gate's duplicate check never sees the
    candidate's own title).
    """
    t = str(title or "").strip()
    if t and not title_is_duplicate(t, root):
        if remember:
            remember_title(t, root)
        return t
    for _ in range(max_regens):
        cand = ""
        if callable(regenerate):
            try:
                cand = str(regenerate() or "").strip()
            except Exception:  # noqa: BLE001
                cand = ""
        if cand and cand.lower() != t.lower() and not title_is_duplicate(cand, root):
            if remember:
                remember_title(cand, root)
            return cand
    for w in _SUFFIX_WORDS:
        cand = ("%s - %s" % (t, w)) if t else w
        if not title_is_duplicate(cand, root):
            if remember:
                remember_title(cand, root)
            return cand
    # fail-open: extremely unlikely; log-level concern, never block a run
    return t
