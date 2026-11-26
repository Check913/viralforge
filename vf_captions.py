"""Word-by-word karaoke captions as ASS (Montserrat Bold).

Each caption "card" holds up to N words. Layer 0 renders the full card in white;
Layer 1 renders the card again with ONLY the currently spoken word recolored to a
fluo highlight (yellow / neon green / alternating) with a quick pop-scale ease-in,
so the highlight lands exactly on the pronounced word.

v3 additions:
- optional HOOK card (layer 2): big accent-colored text pinned above the
  captions for the first ~2 s - on-screen text in the first 3 s is the single
  strongest Shorts ranking signal (YouTube parses it as a topic signal), and
  it is the visual hook the retention curve demands.
- all event times are clamped >= 0 (ASS rejects negative timestamps) and the
  highlight window never starts before the card itself.
"""
from pathlib import Path

WHITE = "&H00FFFFFF&"          # ASS colors are &HBBGGRR&
YELLOW = "&H0000FFFF&"         # pure fluo yellow
GREEN = "&H0014FF39&"          # neon green (57,255,20)

FONTNAME = "Montserrat"


def _esc(s):
    return s.replace("{", "(").replace("}", ")")


def _wrap(tokens, max_chars=16):
    """Split card tokens into at most 2 balanced lines."""
    lines = []
    cur = ""
    for tk in tokens:
        if not cur:
            cur = tk
        elif len(cur) + 1 + len(tk) <= max_chars:
            cur = cur + " " + tk
        else:
            lines.append(cur)
            cur = tk
    if cur:
        lines.append(cur)
    if len(lines) <= 2:
        return lines
    total = sum(len(x) for x in lines)
    best_i, best_d = 1, None
    acc = 0
    for i in range(1, len(lines)):
        acc += len(lines[i - 1]) + 1
        d = abs(acc - total / 2.0)
        if best_d is None or d < best_d:
            best_d, best_i = d, i
    return [" ".join(lines[:best_i]), " ".join(lines[best_i:])]


def chunk_words(words, max_words=4, max_chars=20, gap=0.55):
    """Group timed words into caption cards (break on pause, word count, width)."""
    cards = []
    cur = []
    for w in words:
        if cur:
            prev = cur[-1]
            joined = len(" ".join(x["display"] for x in cur + [w]))
            if (w["start"] - prev["end"] > gap or len(cur) >= max_words
                    or joined > max_chars * 2):
                cards.append(cur)
                cur = []
        cur.append(w)
    if cur:
        cards.append(cur)
    return cards


HOOK_COLOR = "&H0000FFFF&"      # fluo yellow hook text
HOOK_ACCENT = "&H0000A800&"     # science-blue accent bar color


def _pop_tag(enabled):
    if not enabled:
        return ""
    return "{\\fscx112\\fscy112\\t(0,90,\\fscx100\\fscy100)}"


def _highlight_color(index, mode):
    if mode == "yellow":
        return YELLOW
    if mode == "green":
        return GREEN
    return YELLOW if index % 2 == 0 else GREEN


def _card_body(card_words, active_idx, mode, pop):
    """ASS dialogue text for the card, coloring token number active_idx.

    Must mirror the Layer-0 layout exactly: tokens inside a line are separated
    by spaces, and the two wrapped lines are separated by \\N.
    """
    disp = [w["display"] for w in card_words]
    lines = _wrap(disp)
    out_lines = []
    wi = 0
    for ln in lines:
        parts = []
        for tok in ln.split(" "):
            if wi == active_idx:
                seg = ("{\\c%s}" % _highlight_color(wi, mode)) + _pop_tag(pop) + _esc(tok) + "{\\c%s}" % WHITE
            else:
                seg = _esc(tok)
            parts.append(seg)
            wi += 1
        out_lines.append(" ".join(parts))
    return "\\N".join(out_lines)


def _ts(t):
    t = max(0.0, float(t))
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return "%d:%02d:%05.2f" % (h, m, s)


def _hook_body(text):
    """Hook card body: uppercase, wrapped to <=3 short lines.

    Color/outline come from the HOOK style itself (fluo yellow, thick outline,
    box shadow) - no inline override tags, so nothing can inherit wrongly."""
    clean = " ".join(str(text or "").split())
    words = clean.split(" ")
    lines, cur = [], ""
    for wd in words:
        cand = (cur + " " + wd).strip()
        if len(cand) > 14 and cur:
            lines.append(cur)
            cur = wd
        else:
            cur = cand
        if len(lines) == 3:
            break
    if cur and len(lines) < 3:
        lines.append(cur)
    return "\\N".join(_esc(ln.upper()) for ln in lines[:3])


def write_ass(words, path, fontsize=58, marginv=340, highlight="alternate",
              pop=True, fontname=FONTNAME, max_words=4,
              hook=None, hook_until=2.2, hook_fontsize=64, hook_marginv=880):
    """words: [{display, start, end}] with times already in CLIP-local seconds.

    hook: None | str - big hook text pinned at the top for the first seconds
    (hook_until), rendered on layer 2 in the HOOK style.
    """
    events = []
    cards = chunk_words(words, max_words=max_words)
    for card in cards:
        cstart = max(0.0, card[0]["start"])
        cend = card[-1]["end"]
        if cend <= cstart:
            cend = cstart + 0.30
        # Layer 0: the full card in white for the whole card duration.
        disp = [w["display"] for w in card]
        lines = _wrap(disp)
        body0 = "\\N".join(_esc(ln) for ln in lines)
        events.append((cstart, cend, 0, body0))
        # Layer 1: per-word highlight events (exact spoken-word sync).
        for i, w in enumerate(card):
            start = max(cstart, w["start"] - 0.02)
            end = w["end"] + 0.06
            events.append((start, max(start + 0.08, end), 1,
                           _card_body(card, i, highlight, pop)))
    if hook:
        hu = max(0.6, float(hook_until))
        events.append((0.0, hu, 2, _hook_body(hook)))
    events.sort(key=lambda e: (e[0], e[1]))
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "PlayResX: 1080\n"
        "PlayResY: 1920\n"
        "ScaledBorderAndShadow: yes\n"
        "WrapStyle: 2\n"
        "YCbCr Matrix: TV.709\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: CAP,%s,%d,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,"
        "1,3,1,2,60,60,%d,1\n"
        "Style: HOOK,%s,%d,&H0000FFFF,&H000000FF,&H00000000,&HC8000000,-1,0,0,0,100,100,0,0,"
        "1,4,2,2,60,60,%d,1\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    ) % (fontname, fontsize, marginv, fontname, hook_fontsize, hook_marginv)
    rows = ["Dialogue: %d,%s,%s,%s,,0,0,0,,%s"
            % (layer, _ts(a), _ts(b), "HOOK" if layer == 2 else "CAP", text)
            for (a, b, layer, text) in events]
    Path(path).write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
    return len(events)
