"""Scan captions.ass for suspicious glued display tokens."""
import re

txt = open("output/UNP03fDSj1U/captions.ass", encoding="utf-8").read()
bad = set()
samples = []
for m in re.finditer(r"Dialogue: \d,[^,]*,[^,]*,CAP,[^\r\n]*", txt):
    body = m.group(0).split("CAP,,0,0,0,,", 1)[1]
    plain = re.sub(r"\{[^}]*\}", "", body).replace("\\N", " ")
    for tok in plain.split():
        if len(tok) > 14 and not any(c.isdigit() for c in tok):
            bad.add(tok)
    if len(samples) < 6 and m.group(0).startswith("Dialogue: 0"):
        samples.append(plain[:70])
print("suspicious tokens:", sorted(bad)[:10] if bad else "NONE")
for s in samples:
    print("  L0:", s)
