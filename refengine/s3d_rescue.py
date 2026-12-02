"""Rescue pass for selected papers without PDF (pdf_status='manual'):
1. Semantic Scholar per paper (by DOI, else title match) -> arXiv id / OA url
2. arXiv title search (s3b_arxiv_lookup.lookup) for the rest (year >= 1992)
Papers with a new source get pdf_status=NULL so s3_download.py retries them.  Resumable (kv 'rescue:<id>').
usage: python s3d_rescue.py [--max-minutes M]
"""
import argparse
import time

import httpx
from rapidfuzz import fuzz

from lib import S2, UA, Http, db, log, norm_arxiv, norm_title
from s3b_arxiv_lookup import lookup


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-minutes", type=float, default=1e9)
    a = ap.parse_args()
    con = db()
    rows = con.execute("SELECT * FROM papers WHERE selected=1 AND pdf_status='manual' ORDER BY relevance DESC").fetchall()
    rows = [r for r in rows if not con.execute("SELECT 1 FROM kv WHERE k=?", (f"rescue:{r['id']}",)).fetchone()]
    s2 = S2(Http(min_interval=1.1))
    s2.fields = "title,year,externalIds,openAccessPdf"
    client = httpx.Client(timeout=40, follow_redirects=True, headers={"User-Agent": UA})
    log(f"rescue: {len(rows)} papers", "download")
    t0, n_s2, n_ax = time.time(), 0, 0
    for n, r in enumerate(rows):
        if (time.time() - t0) / 60 > a.max_minutes:
            break
        ax, url = r["arxiv"], None
        p = None  # DOI-based lookup already done in bulk by s3_download.enrich_arxiv
        if not r["doi"] and r["title"] and len(r["title"].split()) >= 4:
            m = s2.match(r["title"])
            if m and fuzz.ratio(norm_title(m.get("title")), norm_title(r["title"])) >= 92 and (
                    not m.get("year") or not r["year"] or abs(m["year"] - r["year"]) <= 2):
                p = m
        if p:
            ax = ax or norm_arxiv((p.get("externalIds") or {}).get("ArXiv"))
            url = (p.get("openAccessPdf") or {}).get("url") or None
        src = "s2" if (ax and not r["arxiv"]) or (url and url != r["oa_pdf_url"]) else None
        if not ax and (r["year"] or 2000) >= 1992 and r["title"] and len(r["title"].split()) >= 4:
            ax2, st = lookup(client, r["title"], r["year"])
            time.sleep(3)
            if ax2:
                ax, src = ax2, "arxiv"
        if src:
            con.execute("UPDATE papers SET arxiv=coalesce(arxiv, ?), oa_pdf_url=coalesce(?, oa_pdf_url), pdf_status=NULL "
                        "WHERE id=?", (ax, url if url != r["oa_pdf_url"] else None, r["id"]))
            n_s2 += src == "s2"; n_ax += src == "arxiv"
        con.execute("INSERT OR IGNORE INTO kv VALUES (?, '1')", (f"rescue:{r['id']}",))
        con.commit()
        if n % 25 == 0:
            log(f"  rescue {n}/{len(rows)}: new sources s2={n_s2} arxiv={n_ax}", "download")
    log(f"rescue done: new sources s2={n_s2} arxiv={n_ax} of {len(rows)}", "download")


if __name__ == "__main__":
    main()
