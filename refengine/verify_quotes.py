"""Independent quote check with poppler's pdftotext (not the engine's PyMuPDF text).
usage: uv run python verify_quotes.py out/ch2_citations.csv [more.csv]"""
import collections
import csv
import re
import subprocess
import sys
import unicodedata

from lib import CFG, PDF_DIR

VERSION_KEYS = list(CFG.get("own_papers.version_report_keys") or [])  # print published/arXiv counts for these


def norm(s):
    s = unicodedata.normalize("NFKD", s).lower()
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "", s)


cache = {}
for path in sys.argv[1:]:
    rows = list(csv.DictReader(open(path)))
    res, bad = collections.Counter(), []
    for r in rows:
        if not r["key"] or not r["pdf"].startswith("data/"):
            continue
        k = r["key"]
        if k not in cache:
            cache[k] = [norm(p) for p in subprocess.run(["pdftotext", str(PDF_DIR / f"{k}.pdf"), "-"], capture_output=True,
                                                        text=True).stdout.split("\f")]
        q, pg = norm(r["quote"]), int(float(r["page"] or 0))
        fr = [q[:50], q[len(q) // 2 - 25: len(q) // 2 + 25], q[-50:]]
        a = any(f and pg and pg <= len(cache[k]) and f in cache[k][pg - 1] for f in fr)
        b = any(f and f in "".join(cache[k]) for f in fr)
        res["on stated page" if a else "elsewhere in PDF" if b else "NOT FOUND"] += 1
        if not b:
            bad.append((r["line"], k, r["page"]))
    own = collections.Counter(r["version"] for r in rows if r["key"] in VERSION_KEYS)
    print(path, dict(res), "| not found:", bad, f"| {'/'.join(VERSION_KEYS)} rows by version:", dict(own),
          "| verdicts:", dict(collections.Counter(r["verdict"] for r in rows)))
