"""Free-text hybrid search over the pool (for reviewers and for manual use).

  python search.py "suspended graphene electron mobility room temperature" [-k 12] [--reviews]
Prints the top papers with their best matching passages (claims / sentences) and pages.
"""
import argparse
from collections import defaultdict

import numpy as np

from lib import db, tdb
from llm import embed
from s7_match import QUERY_INSTR, Index, rrf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("-k", type=int, default=12)
    ap.add_argument("--reviews", action="store_true", help="only review articles")
    a = ap.parse_args()
    con, t = db(), tdb()
    papers = {r["id"]: r for r in con.execute("SELECT id, key, title, year, is_review FROM papers")}
    kinds = {r[0]: r[1] for r in t.execute("SELECT paper_id, paper_kind FROM claims_done")}
    idx = Index(t)
    q = np.asarray(embed([QUERY_INSTR + a.query])[0], dtype=np.float32)
    q /= np.linalg.norm(q)
    fused = rrf(idx.dense(q, 300), idx.bm25(a.query, 300))
    units = {r[0]: r for r in t.execute(
        f"SELECT id, kind, paper_id, text, page FROM units WHERE id IN ({','.join(map(str, fused))})")}
    per = defaultdict(list)
    for uid, sc in sorted(fused.items(), key=lambda x: -x[1]):
        if uid in units:
            per[units[uid][2]].append((sc, units[uid]))
    n = 0
    for pid, us in sorted(per.items(), key=lambda kv: -kv[1][0][0]):
        p = papers[pid]
        rev = bool(p["is_review"]) or kinds.get(pid) == "review"
        if a.reviews and not rev:
            continue
        print(f"\n{p['key']} ({p['year']}){' [REVIEW]' if rev else ''}: {p['title']}")
        for sc, u in us[:2]:
            print(f"   [{u[1]} p.{u[4]}] {u[3][:350]}")
        n += 1
        if n >= a.k:
            break


if __name__ == "__main__":
    main()
