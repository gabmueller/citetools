"""Mechanical check of a review file: every suggestion's key must exist, its PDF text must contain the quote
(whitespace/hyphenation/ligature-insensitive), and the page is corrected to where the quote was found.

  python check_review.py out/review/<file>.json [--fix-pages]
Prints one line per problem; exit code 1 if any quote is unverified.
"""
import json
import re
import sys
import unicodedata

from lib import db, tdb


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).lower()
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "", s)


def paper_pages(con, t, key):
    p = con.execute("SELECT id FROM papers WHERE key=?", (key,)).fetchone()
    if not p:
        return None
    pages = {}
    for page, text in t.execute("SELECT page, text FROM sentences WHERE paper_id=? ORDER BY idx", (p[0],)):
        pages[page] = pages.get(page, "") + norm(text)
    if not pages:  # no PDF text: fall back to title + abstract (page 0 = "abstract only")
        a = con.execute("SELECT title, abstract FROM papers WHERE id=?", (p[0],)).fetchone()
        if a and a[1]:
            pages[0] = norm(f"{a[0]}. {a[1]}")
    return pages


def find_quote(pages, quote):
    """Return (status, page). status: exact | partial | missing."""
    q = norm(quote)
    if len(q) < 20:
        return "missing", None
    allt = "".join(pages[k] for k in sorted(pages))
    for pg in sorted(pages):
        if q in pages[pg]:
            return "exact", pg
    if q in allt:
        return "exact", None
    # partial: a 60-char window from start, middle or end must match (quotes joined across sentences, small slips)
    wins = [q[:60], q[len(q) // 2 - 30: len(q) // 2 + 30], q[-60:]]
    hits = [w for w in wins if len(w) >= 40 and w in allt]
    if len(hits) >= 2:
        for pg in sorted(pages):
            if hits[0] in pages[pg]:
                return "partial", pg
        return "partial", None
    return "missing", None


def check(path, fix=False):
    con, t = db(), tdb()
    js = json.load(open(path))
    bad = 0
    for st in js.get("statements", []):
        for g in st.get("suggestions", []):
            pages = paper_pages(con, t, g.get("key", ""))
            if pages is None:
                print(f"line {st['line']}: UNKNOWN KEY {g.get('key')}"); bad += 1; g["quote_check"] = "unknown_key"; continue
            if not pages:
                print(f"line {st['line']}: {g['key']} has no extracted text (PDF missing?)"); bad += 1
                g["quote_check"] = "no_text"; continue
            status, pg = find_quote(pages, g.get("quote", ""))
            if list(pages) == [0]:  # abstract only
                g["pdf_missing"] = True
                if status != "missing":
                    status, pg = "abstract", None
                    g["page"] = None
            g["quote_check"] = status
            if status == "missing":
                print(f"line {st['line']}: {g['key']} QUOTE NOT FOUND: {g.get('quote', '')[:90]}"); bad += 1
            elif pg and g.get("page") != pg:
                if fix:
                    g["page"] = pg
                else:
                    print(f"line {st['line']}: {g['key']} page {g.get('page')} -> found on {pg}")
    if fix:
        json.dump(js, open(path, "w"), indent=1, ensure_ascii=False)
    return bad


if __name__ == "__main__":
    n = check(sys.argv[1], "--fix-pages" in sys.argv)
    print(f"{sys.argv[1]}: {n} problem(s)")
    sys.exit(1 if n else 0)
