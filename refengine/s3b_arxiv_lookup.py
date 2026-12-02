"""Find arXiv versions by title (arXiv API) for selected papers without arXiv id and without PDF.
Polite: one request per 3 s.  Resumable (kv 'axlookup:<id>').   usage: python s3b_arxiv_lookup.py [--keys ..] [--max-minutes M]
"""
import argparse
import re
import time
import xml.etree.ElementTree as ET

import httpx
from rapidfuzz import fuzz

from lib import UA, db, log, norm_arxiv, norm_title

NS = {"a": "http://www.w3.org/2005/Atom"}


STOP = set("a an the of in on at to for from by with and or as is are via using into its their this that new".split())


def _query(client, q):
    for attempt in range(3):
        try:
            r = client.get("https://export.arxiv.org/api/query", params={"search_query": q, "max_results": 25})
            if r.status_code == 200:
                return ET.fromstring(r.text).findall("a:entry", NS)
        except (httpx.HTTPError, ET.ParseError):
            pass
        time.sleep(5 * (attempt + 1))
    return None


def lookup(client, title, year):
    """Title search on arXiv; returns (arxiv_id or None, 'ok'|'error')."""
    words = [w for w in re.sub(r"[^A-Za-z0-9 ]+", " ", title).split() if w.lower() not in STOP and len(w) > 2
             and not w.isdigit()]
    if len(words) < 2:
        return None, "ok"
    queries = ["ti:" + " AND ti:".join(words[:9]), "ti:" + " AND ti:".join(sorted(words, key=len, reverse=True)[:4])]
    err = False
    for qi, q in enumerate(queries):
        entries = _query(client, q)
        if entries is None:
            err = True
            continue
        for e in entries:
            t = e.findtext("a:title", "", NS)
            y = int((e.findtext("a:published", "", NS) or "0")[:4] or 0)
            if fuzz.ratio(norm_title(t), norm_title(title)) >= 88 and (not year or not y or abs(y - year) <= 3):
                return norm_arxiv(e.findtext("a:id", "", NS)), "ok"
        if qi == 0:
            time.sleep(3)
    return None, "error" if err else "ok"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keys")
    ap.add_argument("--max-minutes", type=float, default=1e9)
    a = ap.parse_args()
    con = db()
    if a.keys:
        rows = [con.execute("SELECT * FROM papers WHERE key=?", (k,)).fetchone() for k in a.keys.split(",")]
        rows = [r for r in rows if r and not r["arxiv"]]
    else:
        rows = con.execute("SELECT * FROM papers WHERE selected=1 AND arxiv IS NULL AND coalesce(pdf_status,'')<>'ok' "
                           "AND coalesce(year, 2000) >= 1992 ORDER BY relevance DESC").fetchall()
        rows = [r for r in rows if not con.execute("SELECT 1 FROM kv WHERE k=?", (f"axlookup:{r['id']}",)).fetchone()]
    client = httpx.Client(timeout=40, follow_redirects=True, headers={"User-Agent": UA})
    log(f"arxiv lookup: {len(rows)} papers", "download")
    t0, found = time.time(), 0
    for n, r in enumerate(rows):
        if (time.time() - t0) / 60 > a.max_minutes:
            break
        if not r["title"] or len(r["title"].split()) < 3:
            continue
        ax, st = lookup(client, r["title"], r["year"])
        if st == "ok":
            if ax:
                con.execute("UPDATE papers SET arxiv=?, pdf_status=NULL WHERE id=?", (ax, r["id"])); found += 1
            con.execute("INSERT OR IGNORE INTO kv VALUES (?, '1')", (f"axlookup:{r['id']}",))
            con.commit()
        time.sleep(3)
        if n % 25 == 0:
            log(f"  arxiv lookup {n}/{len(rows)}, found {found}", "download")
    log(f"arxiv lookup done: found {found}/{len(rows)}", "download")


if __name__ == "__main__":
    main()
