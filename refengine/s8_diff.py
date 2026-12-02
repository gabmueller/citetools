"""Compare a new shortlist with the one used for the delivered review and list sentences worth re-reviewing.

A sentence is re-reviewed when (a) the new shortlist contains papers that were not in the old shortlist and that the
local judge rates p_support >= --min-support (or review fit >= 0.8), or (b) the delivered review said it needs a
citation but recommended none.
usage: python s8_diff.py out/shortlist/ch3_final.json out/shortlist/ch3.json final  -> prints JSON {lines, groups, detail}
"""
import glob
import json
import sys

from lib import OUT


def main():
    old = {s["line"]: s for s in json.load(open(sys.argv[1]))}
    new = {s["line"]: s for s in json.load(open(sys.argv[2]))}
    tag = sys.argv[3]
    thr = float(sys.argv[4]) if len(sys.argv) > 4 else 0.6
    rev = {}
    for f in sorted(glob.glob(str(OUT / "review" / f"{tag}_g*.json"))):
        for st in json.load(open(f))["statements"]:
            rev[st["line"]] = st
    lines, detail = [], {}
    for ln, s in sorted(new.items()):
        old_keys = {c["key"] for c in old.get(ln, {}).get("candidates", [])}
        used = {g["key"] for g in rev.get(ln, {}).get("suggestions", [])}
        fresh = [c["key"] for c in s["candidates"] if c["key"] not in old_keys and c["key"] not in used and
                 (c["p_support"] >= thr or (c.get("p_review_fit") or 0) >= 0.8)]
        r = rev.get(ln, {})
        unresolved = bool(r.get("needs_citation")) and not any(g.get("cite") for g in r.get("suggestions", []))
        if not r.get("needs_citation", True) and not fresh:
            continue
        if (fresh and r.get("needs_citation", True)) or unresolved:
            lines.append(ln)
            detail[ln] = {"new_candidates": fresh, "unresolved": unresolved}
    groups = [lines[i:i + 8] for i in range(0, len(lines), 8)]
    print(json.dumps({"lines": lines, "groups": groups, "detail": detail}))


if __name__ == "__main__":
    main()
