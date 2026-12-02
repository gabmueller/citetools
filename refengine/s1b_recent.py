"""Recency pass: Semantic Scholar search (year >= --since) for all topic queries; new papers are scored against
the current chapter (dense, like s3c_zotero) and selected if at least as relevant as the --quantile of the selected pool.
usage: python s1b_recent.py [--since 2024] [--quantile 0.35]
"""
import argparse
import json

import numpy as np

from lib import DATA, TOPICS, S2, Http, db, find_existing, log, s2_to_record, upsert
from s2_expand import CAND_SCHEMA, chapter_paragraphs, embed_cached


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", type=int, default=2024)
    ap.add_argument("--quantile", type=float, default=0.35)
    a = ap.parse_args()
    con = db()
    con.executescript(CAND_SCHEMA)
    s2 = S2(Http(min_interval=1.1))
    topics = json.load(open(TOPICS))["topics"]
    queries = [q for t in topics.values() for q in t["queries"]]
    extra = DATA / "extra_queries.json"
    if extra.exists():
        queries += json.load(open(extra))
    new = {}
    for i, q in enumerate(dict.fromkeys(queries)):
        st, js = s2._get("/paper/search", {"query": q, "limit": 20, "year": f"{a.since}-", "fields": S2.fields})
        for p in (js or {}).get("data", []) if st == 200 else []:
            rec = s2_to_record(p)
            if rec.get("title") and rec.get("abstract") and not find_existing(con, rec):
                new[rec["s2"]] = rec
        if i % 40 == 0:
            log(f"recent: {i} queries, {len(new)} new candidates", "seed")
    log(f"recent: {len(new)} candidates not in pool", "seed")
    if not new:
        return
    tp = json.load(open(TOPICS))["topics"]
    targets = chapter_paragraphs() + [t["profile"] for t in tp.values()]
    tv = embed_cached(con, [f"target:{i}:{hash(t)}" for i, t in enumerate(targets)], targets)
    T = np.stack(list(tv.values()))

    def dense(keys, texts):
        ev = embed_cached(con, keys, texts)
        S = np.stack([ev[k] for k in keys]) @ T.T
        return 0.5 * S.max(1) + 0.5 * np.sort(S, 1)[:, -3:].mean(1)

    sel = con.execute("SELECT id, title, abstract FROM papers WHERE selected=1").fetchall()
    thr = float(np.quantile(dense([f"p:{r['id']}" for r in sel], [f"{r['title']}. {r['abstract'] or ''}" for r in sel]),
                            a.quantile))
    recs = list(new.values())
    d = dense([f"S2:{r['s2']}" for r in recs], [f"{r['title']}. {r['abstract']}" for r in recs])
    n = 0
    for rec, x in zip(recs, d):
        if x >= thr:
            pid = upsert(con, rec, origin="search_recent", tier=0)
            con.execute("UPDATE papers SET selected=1, relevance=coalesce(relevance, 0.85) WHERE id=?", (pid,))
            n += 1
    con.commit()
    log(f"recent: selected {n} of {len(recs)} (dense >= {thr:.3f})", "seed")


if __name__ == "__main__":
    main()
