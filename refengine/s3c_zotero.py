"""Use the user's Zotero library (copy of zotero.sqlite + storage/<KEY>/*.pdf; paths.zotero_db / paths.zotero_storage,
default data/zotero.sqlite + data/zotero_storage/).

1. match Zotero items (with PDF attachment) to pool papers by DOI, arXiv id or title
2. matched: copy the PDF to data/pdf/<key>.pdf (Zotero copy = usually the published version; replaces arXiv copies
   unless --keep-existing), pdf_source='zotero'
3. unmatched: add as pool paper (origin 'zotero', metadata from Zotero), score dense relevance against the current chapter;
   select those at least as relevant as the --quantile of already selected papers
usage: python s3c_zotero.py [--dry] [--quantile 0.25] [--keep-existing]
"""
import argparse
import json
import re
import shutil
import sqlite3

import numpy as np

from lib import CFG, DATA, PDF_DIR, TOPICS, db, log, norm_arxiv, norm_doi, norm_title, upsert, find_existing
from audit_pdfs import pdf_matches
from s3_download import valid_pdf

ZDB = CFG.path(CFG.get("paths.zotero_db")) or DATA / "zotero.sqlite"
ZST = CFG.path(CFG.get("paths.zotero_storage")) or DATA / "zotero_storage"


def zotero_items():
    z = sqlite3.connect(f"file:{ZDB}?mode=ro&immutable=1", uri=True)
    z.row_factory = sqlite3.Row
    fields = {}
    for r in z.execute("SELECT d.itemID, f.fieldName, v.value FROM itemData d JOIN fields f ON f.fieldID=d.fieldID "
                       "JOIN itemDataValues v ON v.valueID=d.valueID WHERE f.fieldName IN "
                       "('title','date','DOI','publicationTitle','volume','pages','url','extra','abstractNote')"):
        fields.setdefault(r[0], {})[r[1]] = r[2]
    authors = {}
    for r in z.execute("SELECT ic.itemID, c.firstName, c.lastName FROM itemCreators ic JOIN creators c "
                       "ON c.creatorID=ic.creatorID ORDER BY ic.itemID, ic.orderIndex"):
        authors.setdefault(r[0], []).append(f"{r[1] or ''} {r[2] or ''}".strip())
    colls = {}
    for r in z.execute("SELECT ci.itemID, c.collectionName FROM collectionItems ci JOIN collections c "
                       "ON c.collectionID=ci.collectionID"):
        colls.setdefault(r[0], []).append(r[1])
    types = {r[0]: r[1] for r in z.execute("SELECT i.itemID, t.typeName FROM items i JOIN itemTypes t ON t.itemTypeID=i.itemTypeID")}
    out = {}
    for r in z.execute("SELECT ia.itemID, ia.parentItemID, i.key, ia.path FROM itemAttachments ia JOIN items i "
                       "ON i.itemID=ia.itemID WHERE ia.contentType='application/pdf' AND ia.parentItemID IS NOT NULL"):
        pid = r["parentItemID"]
        f = fields.get(pid, {})
        if not f.get("title") or not (r["path"] or "").startswith("storage:"):
            continue
        pdf = ZST / r["key"] / r["path"][len("storage:"):]
        if not pdf.exists():
            cands = list((ZST / r["key"]).glob("*.pdf")) if (ZST / r["key"]).exists() else []
            if not cands:
                continue
            pdf = cands[0]
        ym = re.search(r"(19|20)\d\d", f.get("date", "") or "")
        ax = None
        m = re.search(r"arxiv[:./ ]+(\d{4}\.\d{4,5}|[a-z\-]+/\d{7})", (f.get("url", "") + " " + f.get("extra", "") + " " +
                                                                    (f.get("DOI") or "")), re.I)
        if m:
            ax = norm_arxiv(m.group(1))
        item = dict(doi=norm_doi(f.get("DOI")), arxiv=ax, title=f["title"], year=int(ym.group(0)) if ym else None,
                    authors=authors.get(pid, []), venue=f.get("publicationTitle") or "", volume=f.get("volume") or "",
                    pages=f.get("pages") or "", abstract=f.get("abstractNote") or "", type=types.get(pid, ""),
                    pdf=pdf, collections=colls.get(pid, []))
        if pid not in out or pdf.stat().st_size > out[pid]["pdf"].stat().st_size:
            out[pid] = item
    return list(out.values())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--quantile", type=float, default=0.25)
    ap.add_argument("--keep-existing", action="store_true")
    a = ap.parse_args()
    con = db()
    items = zotero_items()
    log(f"zotero: {len(items)} items with PDF on disk", "zotero")
    matched, new = [], []
    for it in items:
        row = find_existing(con, it)
        (matched if row else new).append((it, row))
    sel = sum(1 for _, r in matched if r["selected"])
    log(f"zotero: {len(matched)} match pool papers ({sel} of them selected), {len(new)} not in pool", "zotero")
    if a.dry:
        return
    PDF_DIR.mkdir(exist_ok=True)
    from lib import tdb
    t = tdb()
    copied = 0
    for it, row in matched:
        dest = PDF_DIR / f"{row['key']}.pdf"
        if dest.exists() and (a.keep_existing or (row["pdf_source"] or "").startswith(("published", "zotero", "own", "thesis"))):
            continue
        if valid_pdf(it["pdf"]) and pdf_matches(row, it["pdf"]):
            shutil.copy(it["pdf"], dest)
            con.execute("UPDATE papers SET pdf_status='ok', pdf_source='zotero' WHERE id=?", (row["id"],))
            con.execute("INSERT OR IGNORE INTO origins VALUES (?, 'zotero')", (row["id"],))
            for tab in ("text_done", "sentences", "claims_done", "claims"):  # re-extract from the new PDF
                try:
                    t.execute(f"DELETE FROM {tab} WHERE paper_id=?", (row["id"],))
                except Exception:  # noqa: BLE001
                    pass
            copied += 1
    con.commit(); t.commit()
    log(f"zotero: copied {copied} PDFs for pool papers", "zotero")

    # unmatched: relevance vs the current chapter (same dense measure as s2_expand.score)
    from s2_expand import CAND_SCHEMA, chapter_paragraphs, embed_cached
    con.executescript(CAND_SCHEMA)
    topics = json.load(open(TOPICS))["topics"]
    targets = chapter_paragraphs() + [t["profile"] for t in topics.values()]
    tv = embed_cached(con, [f"target:{i}:{hash(t)}" for i, t in enumerate(targets)], targets)
    T = np.stack(list(tv.values()))

    def dense(keys, texts):
        ev = embed_cached(con, keys, texts)
        E = np.stack([ev[k] for k in keys])
        S = E @ T.T
        return 0.5 * S.max(1) + 0.5 * np.sort(S, 1)[:, -3:].mean(1)

    selrows = con.execute("SELECT id, title, abstract FROM papers WHERE selected=1").fetchall()
    if not selrows or not new:
        log("zotero: nothing to score (pool not selected yet or no new items)", "zotero"); return
    dsel = dense([f"p:{r['id']}" for r in selrows], [f"{r['title']}. {r['abstract'] or ''}" for r in selrows])
    thr = float(np.quantile(dsel, a.quantile))
    dnew = dense([f"z:{norm_title(it['title'])[:80]}" for it, _ in new], [f"{it['title']}. {it['abstract']}" for it, _ in new])
    added = 0
    for (it, _), d in zip(new, dnew):
        if d < thr or it["type"] in ("thesis", "book", "presentation", "document", "report") or not valid_pdf(it["pdf"]):
            continue
        if it["pdf"].stat().st_size > 40_000_000:
            continue
        rec = {k: it[k] for k in ("doi", "arxiv", "title", "year", "authors", "venue", "volume", "pages", "abstract", "type")}
        pid = upsert(con, rec, origin="zotero", tier=0)
        key = con.execute("SELECT key FROM papers WHERE id=?", (pid,)).fetchone()[0]
        shutil.copy(it["pdf"], PDF_DIR / f"{key}.pdf")
        con.execute("UPDATE papers SET selected=1, relevance=coalesce(relevance, 0.9), pdf_status='ok', pdf_source='zotero' "
                    "WHERE id=?", (pid,))
        added += 1
    con.commit()
    log(f"zotero: added {added} new papers from Zotero (dense >= {thr:.3f}, quantile {a.quantile} of selected); "
        f"skipped {len(new) - added} off-topic / theses / books", "zotero")


if __name__ == "__main__":
    main()
