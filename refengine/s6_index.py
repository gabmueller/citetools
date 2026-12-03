"""Stage 6: retrieval index over claims and sentences.

units: kind='claim' (LLM-condensed own claim, quote = literal sentence[s]) or kind='sent' (literal sentence).
  round 1 (default): all claims + candidate sentences;  --all: additionally every citation-free sentence.
Dense vectors (qwen3-embedding, float16) in table `vec`; literal BM25 via SQLite FTS5 table `units_fts`.
usage: python s6_index.py [--all] [--max-minutes M] [--no-embed]   (--no-embed: BM25 units only, no ollama)
"""
import argparse
import time

import numpy as np

from lib import log, tdb
from llm import embed

SCHEMA = """
CREATE TABLE IF NOT EXISTS units (id INTEGER PRIMARY KEY, kind TEXT, ref_id INTEGER, paper_id INTEGER, text TEXT,
  page INTEGER, UNIQUE(kind, ref_id));
CREATE TABLE IF NOT EXISTS vec (unit_id INTEGER PRIMARY KEY, v BLOB);
CREATE VIRTUAL TABLE IF NOT EXISTS units_fts USING fts5(text, content='units', content_rowid='id',
  tokenize='porter unicode61');
"""


def sync_units(t, all_sentences):
    n0 = t.execute("SELECT count(*) FROM units").fetchone()[0]
    t.execute("INSERT OR IGNORE INTO units (kind, ref_id, paper_id, text, page) "
              "SELECT 'claim', id, paper_id, claim, page FROM claims")
    cond = "has_cite=0" if all_sentences else "cand=1"
    t.execute(f"INSERT OR IGNORE INTO units (kind, ref_id, paper_id, text, page) "
              f"SELECT 'sent', id, paper_id, text, page FROM sentences WHERE {cond}")
    # abstracts of selected papers without PDF text (so paywalled papers stay findable; kind='abstract', ref_id=paper_id)
    from lib import db
    have = {r[0] for r in t.execute("SELECT paper_id FROM text_done WHERE status='ok' AND n_sent > 0")}
    t.execute("DELETE FROM units WHERE kind='abstract' AND paper_id IN (SELECT paper_id FROM text_done WHERE status='ok' AND n_sent > 0)")
    for r in db().execute("SELECT id, title, abstract FROM papers WHERE selected=1 AND length(coalesce(abstract,'')) > 200"):
        if r["id"] not in have:
            t.execute("INSERT OR IGNORE INTO units (kind, ref_id, paper_id, text, page) VALUES ('abstract',?,?,?,NULL)",
                      (r["id"], r["id"], f"{r['title']}. {r['abstract'][:1800]}"))
    # drop units whose claim/sentence vanished (re-extraction)
    t.execute("DELETE FROM units WHERE kind='claim' AND ref_id NOT IN (SELECT id FROM claims)")
    t.execute("DELETE FROM units WHERE kind='sent' AND ref_id NOT IN (SELECT id FROM sentences)")
    t.execute("DELETE FROM vec WHERE unit_id NOT IN (SELECT id FROM units)")
    t.execute("INSERT INTO units_fts(units_fts) VALUES('rebuild')")
    t.commit()
    log(f"index: units {n0} -> {t.execute('SELECT count(*) FROM units').fetchone()[0]}", "index")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--max-minutes", type=float, default=1e9)
    ap.add_argument("--batch", type=int, default=64)
    ap.add_argument("--no-embed", action="store_true", help="only sync the units and the BM25 index")
    a = ap.parse_args()
    t = tdb()
    t.executescript(SCHEMA)
    sync_units(t, a.all)
    if a.no_embed:
        log("index: --no-embed, BM25 only", "index")
        return
    # claims first, then sentences of most relevant papers (paper order = claims_done order ~ relevance)
    todo = t.execute("SELECT u.id, u.text FROM units u LEFT JOIN vec v ON v.unit_id=u.id WHERE v.unit_id IS NULL "
                     "ORDER BY (u.kind='claim') DESC, u.paper_id").fetchall()
    # claims first, then sentences of the most relevant papers
    from lib import db
    rel = {r[0]: (r[1] or 0) for r in db().execute("SELECT id, relevance FROM papers")}
    kinds = {r[0]: r[1] for r in t.execute("SELECT id, kind || ':' || paper_id FROM units")}
    todo = sorted(todo, key=lambda r: (not kinds[r[0]].startswith("claim"), -rel.get(int(kinds[r[0]].split(":")[1]), 0)))
    log(f"index: {len(todo)} units to embed", "index")
    t0 = time.time()
    for i in range(0, len(todo), a.batch):
        if (time.time() - t0) / 60 > a.max_minutes:
            log("index: time budget reached", "index"); break
        chunk = todo[i:i + a.batch]
        vecs = embed([r[1][:1500] for r in chunk])
        for (uid, _), v in zip(chunk, vecs):
            x = np.asarray(v, dtype=np.float32)
            x /= np.linalg.norm(x) + 1e-9
            t.execute("INSERT OR REPLACE INTO vec VALUES (?,?)", (uid, x.astype(np.float16).tobytes()))
        t.commit()  # commit every batch: keep write locks short for the other stages
        if (i // a.batch) % 50 == 0:
            log(f"  embedded {i}/{len(todo)} ({(i + 1) / max(time.time() - t0, 1):.0f}/s)", "index")
    t.commit()
    left = t.execute("SELECT count(*) FROM units u LEFT JOIN vec v ON v.unit_id=u.id WHERE v.unit_id IS NULL").fetchone()[0]
    log(f"index done; {left} units without vector", "index")


if __name__ == "__main__":
    main()
