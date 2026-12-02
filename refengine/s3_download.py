"""Stage 3: download PDFs for selected papers (or for given keys).

Order: local copy of an own paper (own_papers.local_pdfs in the config) -> arXiv -> OpenAlex OA url -> Unpaywall.  Files are stored as data/pdf/<key>.pdf.
Papers without a downloadable PDF are marked pdf_status='manual' and listed in out/missing_pdfs.csv; drop a
manually downloaded file as data/pdf/<key>.pdf (or into data/manual_inbox/ named <key>.pdf) and re-run.

usage: python s3_download.py [--keys K1,K2] [--all-selected] [--hosts-only] [--workers 4]
"""
import argparse
import csv
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import fitz
import httpx

from lib import CFG, CONTACT, DATA, OUT, PDF_DIR, THESIS, UA, Http, db, log

# own papers with a local PDF (paths relative to the thesis root)
LOCAL = {k: CFG.path(v, THESIS) for k, v in (CFG.get("own_papers.local_pdfs") or {}).items()}
INBOX = DATA / "manual_inbox"
_arxiv_lock = threading.Lock()
_arxiv_last = [0.0]


def valid_pdf(path) -> bool:
    try:
        if path.stat().st_size < 20_000:
            return False
        with open(path, "rb") as f:
            if not f.read(5).startswith(b"%PDF"):
                return False
        doc = fitz.open(path)
        ok = doc.page_count > 0
        doc.close()
        return ok
    except Exception:
        return False


def fetch(client, url, dest) -> bool:
    tmp = dest.with_suffix(".part")
    try:
        with client.stream("GET", url) as r:
            if r.status_code != 200:
                return False
            with open(tmp, "wb") as f:
                for chunk in r.iter_bytes(1 << 16):
                    f.write(chunk)
        if valid_pdf(tmp):
            tmp.replace(dest)
            return True
    except Exception:
        pass
    tmp.unlink(missing_ok=True)
    return False


def arxiv_fetch(client, arxiv, dest):
    with _arxiv_lock:  # be polite to arXiv: >= 1 s between requests
        wait = 1.0 - (time.time() - _arxiv_last[0])
        if wait > 0:
            time.sleep(wait)
        _arxiv_last[0] = time.time()
    return fetch(client, f"https://arxiv.org/pdf/{arxiv}", dest)


def unpaywall_urls(http, doi):
    if not CONTACT or not doi:
        return []
    st, js = http.get_json(f"https://api.unpaywall.org/v2/{doi}", {"email": CONTACT})
    if st != 200 or not js:
        return []
    urls = []
    for loc in [js.get("best_oa_location")] + (js.get("oa_locations") or []):
        if loc and loc.get("url_for_pdf"):
            urls.append(loc["url_for_pdf"])
    return list(dict.fromkeys(urls))


def download_one(row, client, http):
    """Download, then reject files that belong to another paper (wrong arXiv id / OA link in the metadata)."""
    from audit_pdfs import pdf_matches
    key, status, src = _download_one(row, client, http)
    dest = PDF_DIR / f"{key}.pdf"
    if status == "ok" and src not in ("existing", "manual", "thesis_publications") and not pdf_matches(row, dest):
        (DATA / "pdf_rejected").mkdir(exist_ok=True)
        shutil.move(str(dest), str(DATA / "pdf_rejected" / f"{key}.pdf"))
        log(f"  rejected (authors not found in PDF): {key} from {src}", "download")
        return key, "manual", None
    return key, status, src


def _download_one(row, client, http):
    key = row["key"]
    dest = PDF_DIR / f"{key}.pdf"
    if dest.exists() and valid_pdf(dest):
        return key, "ok", "existing"
    inbox = INBOX / f"{key}.pdf"
    if inbox.exists() and valid_pdf(inbox):
        shutil.copy(inbox, dest)
        return key, "ok", "manual"
    if key in LOCAL and LOCAL[key].exists():
        shutil.copy(LOCAL[key], dest)
        return key, "ok", "thesis_publications"
    # 1. published open-access version (publisher / repository), 2. arXiv, 3. manual list
    tried = set()
    arxiv_urls = []
    for url in [row["oa_pdf_url"]] + unpaywall_urls(http, row["doi"]):
        if not url or url in tried:
            continue
        tried.add(url)
        host = urlparse(url).netloc
        if "arxiv.org" in host:
            arxiv_urls.append(url)
            continue
        if HOST_FAIL.get(host, 0) >= 6 and not HOST_OK.get(host):
            continue  # host consistently refuses scripted downloads
        if fetch(client, url, dest):
            HOST_OK[host] = HOST_OK.get(host, 0) + 1
            return key, "ok", "published:" + host
        HOST_FAIL[host] = HOST_FAIL.get(host, 0) + 1
        FAILED_HOSTS.add(host)
    if row["arxiv"] and arxiv_fetch(client, row["arxiv"], dest):
        return key, "ok", "arxiv"
    for url in arxiv_urls:
        if arxiv_fetch(client, url.split("arxiv.org/")[-1].replace("pdf/", "").replace("abs/", ""), dest):
            return key, "ok", "arxiv"
    return key, "manual", None


def enrich_arxiv(con, rows):
    """Look up arXiv ids / OA urls on Semantic Scholar (batch by DOI) for papers without arXiv id."""
    from lib import S2, norm_arxiv
    need = [r for r in rows if not r["arxiv"] and r["doi"] and not r["doi"].startswith("10.48550")
            and not con.execute("SELECT 1 FROM kv WHERE k=?", (f"s2enrich:{r['id']}",)).fetchone()]
    if not need:
        return
    s2 = S2(Http(min_interval=1.1))
    s2.fields = "externalIds,openAccessPdf"
    n = 0
    for i in range(0, len(need), 400):
        chunk = need[i:i + 400]
        for r, p in zip(chunk, s2.batch([f"DOI:{r['doi']}" for r in chunk])):
            if p:
                ax = norm_arxiv((p.get("externalIds") or {}).get("ArXiv"))
                url = (p.get("openAccessPdf") or {}).get("url") or None
                if ax:
                    con.execute("UPDATE papers SET arxiv=? WHERE id=?", (ax, r["id"])); n += 1
                if url and not r["oa_pdf_url"]:
                    con.execute("UPDATE papers SET oa_pdf_url=? WHERE id=?", (url, r["id"]))
                if p.get("paperId"):
                    con.execute("UPDATE papers SET s2=? WHERE id=? AND s2 IS NULL", (p["paperId"], r["id"]))
            con.execute("INSERT OR IGNORE INTO kv VALUES (?, '1')", (f"s2enrich:{r['id']}",))
        con.commit()
    log(f"download: S2 enrichment for {len(need)} papers -> {n} new arXiv ids", "download")


FAILED_HOSTS = set()
HOST_FAIL, HOST_OK = {}, {}


def write_missing(con):
    OUT.mkdir(parents=True, exist_ok=True)
    rows = con.execute("SELECT key,title,year,venue,doi,arxiv,oa_pdf_url FROM papers WHERE selected=1 AND "
                       "pdf_status='manual' ORDER BY relevance DESC").fetchall()
    with open(OUT / "missing_pdfs.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["save_as", "title", "year", "venue", "doi_link", "arxiv", "tried_oa_url"])
        for r in rows:
            w.writerow([f"{r['key']}.pdf", r["title"], r["year"], r["venue"],
                        f"https://doi.org/{r['doi']}" if r["doi"] else "", r["arxiv"] or "", r["oa_pdf_url"] or ""])
    return len(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keys")
    ap.add_argument("--all-selected", action="store_true")
    ap.add_argument("--retry-manual", action="store_true")
    ap.add_argument("--hosts-only", action="store_true", help="print OA hosts needed (for the network allowlist)")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--max-minutes", type=float, default=1e9)
    a = ap.parse_args()
    con = db()
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    INBOX.mkdir(parents=True, exist_ok=True)
    if a.keys:
        keys = a.keys.split(",")
        rows = [con.execute("SELECT * FROM papers WHERE key=?", (k,)).fetchone() for k in keys]
    else:
        cond = "selected=1 AND (pdf_status IS NULL" + (" OR pdf_status='manual')" if a.retry_manual else ")")
        rows = con.execute(f"SELECT * FROM papers WHERE {cond} ORDER BY relevance DESC").fetchall()
    rows = [r for r in rows if r]
    if not a.hosts_only:
        enrich_arxiv(con, rows)
        ids = [r["id"] for r in rows]
        rows = [con.execute("SELECT * FROM papers WHERE id=?", (i,)).fetchone() for i in ids]
    if a.hosts_only:
        hosts = {}
        for r in rows:
            if r["oa_pdf_url"] and not r["arxiv"]:
                h = urlparse(r["oa_pdf_url"]).netloc
                hosts[h] = hosts.get(h, 0) + 1
        for h, n in sorted(hosts.items(), key=lambda x: -x[1]):
            print(n, h)
        return
    client = httpx.Client(timeout=90, follow_redirects=True, headers={"User-Agent": UA, "Accept": "application/pdf,*/*"})
    http = Http()
    log(f"download: {len(rows)} papers", "download")
    stats = {}
    t0 = time.time()

    def job(r):
        if (time.time() - t0) / 60 > a.max_minutes:
            return r["key"], None, None
        return download_one(r, client, http)

    with ThreadPoolExecutor(a.workers) as ex:
        for key, status, src in ex.map(job, rows):
            if status is None:
                continue
            con.execute("UPDATE papers SET pdf_status=?, pdf_source=? WHERE key=?", (status, src, key))
            con.commit()
            stats[src or status] = stats.get(src or status, 0) + 1
            if status != "ok":
                log(f"  manual: {key}", "download")
    with open(DATA / "logs" / "failed_hosts.txt", "a") as f:
        f.write("\n".join(sorted(h for h in FAILED_HOSTS if h)) + "\n")
    n = write_missing(con)
    log(f"download done: {stats}; missing list {n}", "download")


if __name__ == "__main__":
    sys.exit(main())
