"""Audit: does each PDF belong to its paper record?  Compares title words and first-author surname with the text
of the first two pages.  Prints suspicious keys (title coverage low AND surname absent).
usage: uv run python audit_pdfs.py [--all]   (default: only suspicious)"""
import json
import re
import sys
import unicodedata

import fitz

from lib import PDF_DIR, db, surname


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").lower()
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9 ]+", " ", s)


def pdf_matches(row, path) -> bool:
    """True unless the PDF clearly belongs to another paper: none of the first three author surnames occurs on the
    first three pages or the last page (records without authors and PDFs without text layer pass)."""
    authors = [a for a in json.loads(row["authors"] or "[]") if a and a.lower() != "anonymous"]
    sns = [s for s in (norm(surname(a)).replace(" ", "") for a in authors[:3]) if len(s) >= 3]
    if not sns:
        return True
    try:
        d = fitz.open(path)
        n = d.page_count
        txt = norm(" ".join(d[i].get_text() for i in list(range(min(3, n))) + ([n - 1] if n > 3 else []))).replace(" ", "")
        d.close()
    except Exception:  # noqa: BLE001
        return True
    return len(txt) < 300 or any(sn in txt for sn in sns)


def main():
    con = db()
    out = []
    for r in con.execute("SELECT id, key, title, authors, year, arxiv, pdf_source FROM papers WHERE pdf_status='ok'"):
        p = PDF_DIR / f"{r['key']}.pdf"
        if not p.exists():
            out.append((r["key"], "FILE MISSING", 0, r["pdf_source"], r["title"])); continue
        try:
            d = fitz.open(p)
            txt = norm(" ".join(d[i].get_text() for i in range(min(3, d.page_count))) + " " + (d.metadata or {}).get("title", ""))
            d.close()
        except Exception as e:  # noqa: BLE001
            out.append((r["key"], f"unreadable {e}", 0, r["pdf_source"], r["title"])); continue
        squashed = txt.replace(" ", "")
        words = [w for w in norm(r["title"]).split() if len(w) > 3]
        cov = sum(1 for w in words if w in squashed) / max(len(words), 1)
        authors = json.loads(r["authors"] or "[]")
        sn = norm(surname(authors[0])).replace(" ", "") if authors else ""
        has_author = bool(sn) and sn in squashed
        if len(txt.strip()) < 200:
            status = "no text layer"
        elif cov < 0.6 and not has_author:
            status = "MISMATCH?"
        elif cov < 0.5 or (cov < 0.8 and not has_author):
            status = "check"
        else:
            status = "ok"
        if status != "ok" or "--all" in sys.argv:
            out.append((r["key"], status, round(cov, 2), r["pdf_source"], r["title"][:70], has_author))
    for o in sorted(out, key=lambda x: (x[1], x[2])):
        print(o)
    print(len(out), "listed")


if __name__ == "__main__":
    main()
