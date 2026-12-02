"""Context helper for reviewers.

  python ctx.py KEY                 # metadata, abstract, extracted own claims
  python ctx.py KEY PAGE            # all sentences of that page
  python ctx.py KEY --grep WORD     # sentences containing WORD (case-insensitive), with page
"""
import json
import sys

from lib import db, tdb


def main():
    if len(sys.argv) < 2:
        print(__doc__); return
    key = sys.argv[1]
    con, t = db(), tdb()
    p = con.execute("SELECT * FROM papers WHERE key=?", (key,)).fetchone()
    if not p:
        print("unknown key"); return
    if len(sys.argv) == 2:
        authors = json.loads(p["authors"] or "[]")
        print(f"{key}: {p['title']} ({p['year']}) {p['venue'] or ''} doi={p['doi']} arxiv={p['arxiv']} "
              f"review={p['is_review']} pdf={p['pdf_status']}")
        print("authors:", ", ".join(authors[:8]) + (" et al." if len(authors) > 8 else ""))
        print("abstract:", (p["abstract"] or "")[:1500])
        kind = t.execute("SELECT paper_kind FROM claims_done WHERE paper_id=?", (p["id"],)).fetchone()
        print("kind:", kind[0] if kind else None)
        if not t.execute("SELECT 1 FROM sentences WHERE paper_id=? LIMIT 1", (p["id"],)).fetchone():
            print("NOTE: PDF MISSING - only title/abstract available; quotes can only come from the abstract above")
        for c in t.execute("SELECT claim, page, quote FROM claims WHERE paper_id=?", (p["id"],)):
            print(f"- [p.{c[1]}] {c[0]}\n    quote: {c[2][:400]}")
    elif sys.argv[2] == "--grep":
        w = sys.argv[3].lower()
        for r in t.execute("SELECT page, text FROM sentences WHERE paper_id=? ORDER BY idx", (p["id"],)):
            if w in r[1].lower():
                print(f"[p.{r[0]}] {r[1]}")
    else:
        for r in t.execute("SELECT section, text FROM sentences WHERE paper_id=? AND page=? ORDER BY idx",
                           (p["id"], int(sys.argv[2]))):
            print(f"({r[0]}) {r[1]}")


if __name__ == "__main__":
    main()
