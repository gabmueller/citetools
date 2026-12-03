"""Stage 2: one-hop expansion of the seed set (backward references + forward citations), relevance ranking,
selection of the working pool (~2000 papers).

Steps (each resumable):
  fetch   - fetch referenced works of all seeds and citing works of core seeds into table `cand`
  score   - relevance score for seeds + candidates: dense (qwen3-embedding vs chapter paragraphs and topic
            profiles), lexical (TF-IDF) and graph (number of links to seeds, own and dropped papers weighted x3);
            --no-embed: lexical + graph only (no ollama)
  select  - core seeds (own, refs of own, thesis bib, memory) always; then the rest by score up to --target

usage: python s2_expand.py fetch|score|select|all [--target 2000] [--no-embed]
"""
import argparse
import json
import math
import re
import sqlite3
import time
from collections import defaultdict

import numpy as np

from lib import CFG, CH, DATA, TOPICS, UA, S2, Http, OpenAlex, db, log, oa_to_record, s2_to_record, upsert

CORE_ORIGINS = ("own:", "ref_of_own:", "thesis_bib", "memory", "dropped")  # dropped = PDFs the user supplied
BAD_TYPES = {"erratum", "paratext", "dataset", "editorial", "letter", "retraction", "peer-review", "grant", "other",
             "supplementary-materials", "component", "reference-entry", "standard"}
# OpenAlex search filter applied to citing works of highly cited seeds (config: refengine.topic_search; "" = none)
TOPIC_SEARCH = CFG.get("refengine.topic_search") or None
MAX_CAND = int(__import__('os').environ.get('REFENGINE_MAX_CAND', '12000'))
CAND_SCHEMA = """
CREATE TABLE IF NOT EXISTS cand (openalex TEXT PRIMARY KEY, rec TEXT, n_back INTEGER DEFAULT 0, n_fwd INTEGER DEFAULT 0,
                                 w_links REAL DEFAULT 0, dense REAL, lexical REAL, score REAL);
CREATE TABLE IF NOT EXISTS cand_edges (citing TEXT, cited TEXT, PRIMARY KEY (citing, cited));
CREATE TABLE IF NOT EXISTS emb_cache (k TEXT PRIMARY KEY, v BLOB);
"""


def seed_rows(con):
    rows = con.execute("SELECT p.*, group_concat(o.origin, '|') AS origins FROM papers p "
                       "JOIN origins o ON o.paper_id=p.id GROUP BY p.id").fetchall()
    return rows


def is_core(origins: str) -> bool:
    return any(o.startswith(CORE_ORIGINS) for o in origins.split("|"))


def link_weight(origins: str) -> float:
    return 3.0 if any(o.startswith(("own:", "dropped")) for o in origins.split("|")) else 1.0


# --------------------------------------------------------------------------- fetch
def fetch(con):
    con.executescript(CAND_SCHEMA)
    http = Http(min_interval=0.11)
    oa = OpenAlex(http)
    seeds = seed_rows(con)
    seed_oa = {r["openalex"]: r for r in seeds if r["openalex"]}
    log(f"expand fetch: {len(seeds)} seeds, {len(seed_oa)} with OpenAlex id", "expand")

    # backward: referenced works of every seed
    ids = list(seed_oa)
    ref_count, ref_w = defaultdict(int), defaultdict(float)
    for i in range(0, len(ids), 50):
        for w in oa.works_by_ids(ids[i:i + 50]):
            sid = w["id"].replace("https://openalex.org/", "")
            wt = link_weight(seed_oa[sid]["origins"]) if sid in seed_oa else 1.0
            for ref in (w.get("referenced_works") or []):
                ref = ref.replace("https://openalex.org/", "")
                con.execute("INSERT OR IGNORE INTO cand_edges VALUES (?,?)", (sid, ref))
                ref_count[ref] += 1
                ref_w[ref] += wt
        if i % 500 == 0:
            con.commit(); log(f"  backward: {i}/{len(ids)} seeds, {len(ref_count)} refs", "expand")
    con.commit()
    new_refs = [r for r in ref_count if r not in seed_oa]
    log(f"  backward refs: {len(ref_count)} unique, {len(new_refs)} new; fetching metadata", "expand")
    have = {r[0] for r in con.execute("SELECT openalex FROM cand WHERE rec IS NOT NULL")}
    todo = [r for r in new_refs if r not in have]
    for i in range(0, len(todo), 50):
        for w in oa.works_by_ids(todo[i:i + 50]):
            rec = oa_to_record(w); rec.pop("referenced_works")
            con.execute("INSERT OR IGNORE INTO cand (openalex) VALUES (?)", (rec["openalex"],))
            con.execute("UPDATE cand SET rec=? WHERE openalex=?", (json.dumps(rec), rec["openalex"]))
        if i % 2000 == 0:
            con.commit(); log(f"  ref metadata {i}/{len(todo)}", "expand")
    for r in new_refs:
        con.execute("INSERT OR IGNORE INTO cand (openalex) VALUES (?)", (r,))
        con.execute("UPDATE cand SET n_back=?, w_links=w_links+? WHERE openalex=?", (ref_count[r], ref_w[r], r))
    con.commit()

    # forward: works citing core seeds (topic-filtered for highly cited seeds)
    core = [r for r in seeds if r["openalex"] and is_core(r["origins"])]
    done = {r[0] for r in con.execute("SELECT k FROM kv WHERE k LIKE 'fwd_done:%'")}
    fwd_count, fwd_w = defaultdict(int), defaultdict(float)
    for n, r in enumerate(core):
        sid = r["openalex"]
        if f"fwd_done:{sid}" in done:
            continue
        cbc = r["cited_by_count"] or 0
        if cbc == 0:
            con.execute("INSERT OR IGNORE INTO kv VALUES (?, '1')", (f"fwd_done:{sid}",)); continue
        search = TOPIC_SEARCH if cbc > 300 else None
        works = oa.works_filter(f"cites:{sid}", search=search, max_items=2000)
        wt = link_weight(r["origins"])
        for w in works:
            rec = oa_to_record(w); rec.pop("referenced_works")
            cid = rec["openalex"]
            con.execute("INSERT OR IGNORE INTO cand_edges VALUES (?,?)", (cid, sid))
            if cid in seed_oa:
                continue
            con.execute("INSERT OR IGNORE INTO cand (openalex, rec) VALUES (?,?)", (cid, json.dumps(rec)))
            con.execute("UPDATE cand SET n_fwd=n_fwd+1, w_links=w_links+? WHERE openalex=?", (wt, cid))
        con.execute("INSERT OR IGNORE INTO kv VALUES (?, '1')", (f"fwd_done:{sid}",))
        con.commit()
        if n % 25 == 0:
            log(f"  forward: {n}/{len(core)} core seeds; cand={con.execute('SELECT count(*) FROM cand').fetchone()[0]}",
                "expand")
    log(f"expand fetch done: {con.execute('SELECT count(*) FROM cand').fetchone()[0]} candidates", "expand")


def fetch_s2(con, fwd_cap=1000):
    """Same as fetch() but via Semantic Scholar (used while OpenAlex is unavailable). Candidate ids: 'S2:<paperId>'."""
    con.executescript(CAND_SCHEMA)
    s2 = S2(Http(min_interval=1.1))
    seeds = seed_rows(con)
    need = [r for r in seeds if not r["s2"] and (r["doi"] or r["arxiv"])]
    ids = [f"DOI:{r['doi']}" if r["doi"] and not r["doi"].startswith("10.48550") else f"ARXIV:{r['arxiv']}" for r in need]
    for r, p in zip(need, s2.batch(ids)):
        if p and p.get("paperId"):
            con.execute("UPDATE papers SET s2=? WHERE id=?", (p["paperId"], r["id"]))
    con.commit()
    seeds = seed_rows(con)
    seed_s2 = {r["s2"]: r for r in seeds if r["s2"]}
    log(f"expand fetch (S2): {len(seeds)} seeds, {len(seed_s2)} with S2 id", "expand")
    done = {r[0] for r in con.execute("SELECT k FROM kv WHERE k LIKE 's2done:%'")}

    def add(p, wt, citing, cited, field):
        cid = "S2:" + p["paperId"]
        rec = s2_to_record(p)
        if not rec.get("title"):
            return
        con.execute("INSERT OR IGNORE INTO cand_edges VALUES (?,?)", (citing, cited))
        if p["paperId"] in seed_s2:
            return
        con.execute("INSERT OR IGNORE INTO cand (openalex, rec) VALUES (?,?)", (cid, json.dumps(rec)))
        con.execute(f"UPDATE cand SET {field}={field}+1, w_links=w_links+? WHERE openalex=?", (wt, cid))

    core = {r["s2"] for r in seeds if r["s2"] and is_core(r["origins"])}
    for n, (sid, r) in enumerate(seed_s2.items()):
        wt = link_weight(r["origins"])
        if f"s2done:ref:{sid}" not in done:
            for p in s2.references(sid):
                if p.get("paperId"):
                    add(p, wt, "S2:" + sid, "S2:" + p["paperId"], "n_back")
            con.execute("INSERT OR IGNORE INTO kv VALUES (?, '1')", (f"s2done:ref:{sid}",))
        if sid in core and f"s2done:cit:{sid}" not in done:
            for p in s2.citations(sid, max_items=fwd_cap):
                add(p, wt, "S2:" + p["paperId"], "S2:" + sid, "n_fwd")
            con.execute("INSERT OR IGNORE INTO kv VALUES (?, '1')", (f"s2done:cit:{sid}",))
        con.commit()
        if n % 25 == 0:
            log(f"  S2 expand {n}/{len(seed_s2)}; cand={con.execute('SELECT count(*) FROM cand').fetchone()[0]}", "expand")
    log(f"expand fetch (S2) done: {con.execute('SELECT count(*) FROM cand').fetchone()[0]} candidates", "expand")


def fetch_oc(con, workers=4):
    """Citation graph from OpenCitations (refs + citations by DOI), metadata via Semantic Scholar batch.
    Candidate ids: 'S2:<paperId>' after metadata resolution."""
    import httpx
    from concurrent.futures import ThreadPoolExecutor
    con.executescript(CAND_SCHEMA)
    con.execute("CREATE TABLE IF NOT EXISTS oc_edges (seed INTEGER, doi TEXT, dir TEXT, PRIMARY KEY (seed, doi, dir))")
    seeds = [r for r in seed_rows(con) if r["doi"] and not r["doi"].startswith("10.48550")]
    done = {r[0] for r in con.execute("SELECT k FROM kv WHERE k LIKE 'ocdone:%'")}
    todo = [r for r in seeds if f"ocdone:{r['id']}" not in done]
    log(f"expand fetch (OpenCitations): {len(seeds)} seeds with DOI, {len(todo)} to do", "expand")
    cl = httpx.Client(timeout=60, headers={"User-Agent": CFG.get("refengine.opencitations_user_agent") or UA})

    def get(kind, doi):
        for attempt in range(4):
            try:
                r = cl.get(f"https://api.opencitations.net/index/v2/{kind}/doi:{doi}")
                if r.status_code == 200:
                    return r.json()
                if r.status_code == 404:
                    return []
            except Exception:  # noqa: BLE001
                pass
            time.sleep(3 * (attempt + 1))
        return None

    def one(r):
        out = []
        refs = get("references", r["doi"])
        cits = get("citations", r["doi"]) if is_core(r["origins"]) else []
        if refs is None or cits is None:
            return r, None
        for x in refs:
            for tok in x.get("cited", "").split():
                if tok.startswith("doi:"):
                    out.append((tok[4:].lower(), "back"))
        for x in cits:
            for tok in x.get("citing", "").split():
                if tok.startswith("doi:"):
                    out.append((tok[4:].lower(), "fwd"))
        return r, out

    with ThreadPoolExecutor(workers) as ex:
        for n, (r, out) in enumerate(ex.map(one, todo)):
            if out is None:
                continue
            con.executemany("INSERT OR IGNORE INTO oc_edges VALUES (?,?,?)", [(r["id"], d, k) for d, k in out])
            con.execute("INSERT OR IGNORE INTO kv VALUES (?, '1')", (f"ocdone:{r['id']}",))
            if n % 20 == 0:
                con.commit(); log(f"  OC {n}/{len(todo)}", "expand")
    con.commit()
    # candidate weights
    srows = {r["id"]: r for r in seed_rows(con)}
    seed_dois = {r["doi"] for r in srows.values() if r["doi"]}
    w, nb, nf, big = defaultdict(float), defaultdict(int), defaultdict(int), defaultdict(bool)
    for sid, doi, k in con.execute("SELECT seed, doi, dir FROM oc_edges"):
        if doi in seed_dois or sid not in srows:
            continue
        r = srows[sid]
        w[doi] += link_weight(r["origins"])
        if k == "back":
            nb[doi] += 1
        else:
            nf[doi] += 1
            if (r["cited_by_count"] or 0) > 500:
                big[doi] = True
    # graph pre-filter: linked to >= 2 seeds or to an own paper (weight 3); strongest links first, capped
    keep = sorted((d for d in w if w[d] >= 2), key=lambda d: -w[d])[:MAX_CAND]
    log(f"  OC graph filter: {len(w)} DOIs -> {len(keep)} with link weight >= 2 (cap {MAX_CAND}); "
        f"skipped {len(w) - len(keep)} weakly linked", "expand")
    have = {r[0] for r in con.execute("SELECT k FROM kv WHERE k LIKE 'ocmeta:%'")}
    need = [d for d in keep if f"ocmeta:{d}" not in have]
    log(f"  OC candidates: {len(w)} DOIs, keep {len(keep)}, metadata needed {len(need)}", "expand")
    s2 = S2(Http(min_interval=1.1))
    for i in range(0, len(need), 400):
        chunk = need[i:i + 400]
        for d, p in zip(chunk, s2.batch([f"DOI:{d}" for d in chunk])):
            if p and p.get("paperId") and p.get("title"):
                rec = s2_to_record(p)
                cid = "S2:" + p["paperId"]
                con.execute("INSERT OR IGNORE INTO cand (openalex, rec) VALUES (?,?)", (cid, json.dumps(rec)))
                con.execute("UPDATE cand SET n_back=?, n_fwd=?, w_links=? WHERE openalex=?", (nb[d], nf[d], w[d], cid))
            con.execute("INSERT OR IGNORE INTO kv VALUES (?, '1')", (f"ocmeta:{d}",))
        con.commit()
        log(f"  S2 batch metadata {i + len(chunk)}/{len(need)}", "expand")
    # edges for pool bookkeeping (seed DOI -> candidate)
    log(f"expand fetch (OC) done: {con.execute('SELECT count(*) FROM cand').fetchone()[0]} candidates", "expand")


# --------------------------------------------------------------------------- score
def chapter_paragraphs(path=None):
    from lib import chapter_tex
    tex = (path or chapter_tex()).read_text()
    lines = [l for l in tex.splitlines() if not l.lstrip().startswith("%")]
    text = "\n".join(lines)
    text = re.sub(r"\\begin\{align\}.*?\\end\{align\}", " ", text, flags=re.S)
    paras = [re.sub(r"\\[a-zA-Z]+\*?(\[[^\]]*\])?(\{[^}]*\})?", " ", p) for p in re.split(r"\n\s*\n", text)]
    return [re.sub(r"\s+", " ", p).strip() for p in paras if len(p.split()) > 15]


def embed_cached(con, keys, texts, batch=64):
    from llm import embed
    out = {}
    missing = []
    for k, t in zip(keys, texts):
        row = con.execute("SELECT v FROM emb_cache WHERE k=?", (k,)).fetchone()
        if row:
            out[k] = np.frombuffer(row[0], dtype=np.float32)
        else:
            missing.append((k, t))
    for i in range(0, len(missing), batch):
        chunk = missing[i:i + batch]
        vecs = embed([t[:2000] for _, t in chunk])
        for (k, _), v in zip(chunk, vecs):
            a = np.asarray(v, dtype=np.float32)
            a /= np.linalg.norm(a) + 1e-9
            out[k] = a
            con.execute("INSERT OR REPLACE INTO emb_cache VALUES (?,?)", (k, a.tobytes()))
        if i % (batch * 50) == 0:
            con.commit(); log(f"  embedded {i}/{len(missing)}", "expand")
    con.commit()
    return out


def rank01(x):
    x = np.asarray(x, dtype=float)
    order = x.argsort().argsort()
    return order / max(len(x) - 1, 1)


def all_chapter_paragraphs():
    from lib import CHAPTERS, CHAPTERS_DIR
    out = []
    for f, _ in CHAPTERS.values():
        if CHAPTERS_DIR and (CHAPTERS_DIR / f).exists():
            out += chapter_paragraphs(CHAPTERS_DIR / f)
    return out


def score(con, no_embed=False):
    from sklearn.feature_extraction.text import TfidfVectorizer
    con.executescript(CAND_SCHEMA)
    topics = json.load(open(TOPICS))["topics"]
    paras = all_chapter_paragraphs() if CFG.get("refengine.score_all_chapters") else chapter_paragraphs()
    targets = paras + [t["profile"] for t in topics.values() if t.get("profile")]
    items = []  # (kind, id, text, w_links, type)
    for r in seed_rows(con):
        items.append(("p", r["id"], f"{r['title']}. {r['abstract'] or ''}", None, r["type"]))
    for oaid, rec, wl in con.execute("SELECT openalex, rec, w_links FROM cand WHERE rec IS NOT NULL"):
        rec = json.loads(rec)
        items.append(("c", oaid, f"{rec['title']}. {rec.get('abstract') or ''}", wl, rec.get("type")))
    log(f"score: {len(items)} items, {len(targets)} target texts", "expand")
    texts = [t for _, _, t, _, _ in items]
    tf = TfidfVectorizer(stop_words="english", sublinear_tf=True, min_df=2, ngram_range=(1, 2), max_features=200000)
    X = tf.fit_transform(texts + targets)
    Xi, Xt = X[:len(texts)], X[len(texts):]
    lex = (Xi @ Xt.T).toarray()
    lex = 0.5 * lex.max(1) + 0.5 * np.sort(lex, 1)[:, -3:].mean(1)
    if no_embed:  # no embedding model: the lexical score stands in for the dense one
        log("score: no embeddings (--no-embed); lexical + graph only", "expand")
        dense = lex
    else:
        tvec = embed_cached(con, [f"target:{i}:{hash(t)}" for i, t in enumerate(targets)], targets)
        T = np.stack(list(tvec.values()))
        ev = embed_cached(con, [f"{k}:{i}" for k, i, _, _, _ in items], texts)
        E = np.stack([ev[f"{k}:{i}"] for k, i, _, _, _ in items])
        S = E @ T.T
        dense = 0.5 * S.max(1) + 0.5 * np.sort(S, 1)[:, -3:].mean(1)
    graph = np.array([math.log1p(w) if w is not None else 0.0 for _, _, _, w, _ in items])
    sc = 0.5 * rank01(dense) + 0.25 * rank01(lex) + 0.25 * rank01(graph)
    for (k, i, _, _, typ), s, d, l in zip(items, sc, dense, lex):
        if typ in BAD_TYPES:
            s = -1
        if k == "p":
            con.execute("UPDATE papers SET relevance=? WHERE id=?", (float(s), i))
        else:
            con.execute("UPDATE cand SET score=?, dense=?, lexical=? WHERE openalex=?", (float(s), float(d), float(l), i))
    con.commit()
    log("score done", "expand")


# --------------------------------------------------------------------------- select
def select(con, target):
    # never deselect (papers may already be processed); core seeds always selected
    core = [r["id"] for r in seed_rows(con) if is_core(r["origins"])]
    for i in core:
        con.execute("UPDATE papers SET selected=1 WHERE id=?", (i,))
    n = con.execute("SELECT count(*) FROM papers WHERE selected=1").fetchone()[0]
    log(f"select: {n} core seeds", "expand")
    pool = [("p", r["id"], r["relevance"]) for r in con.execute(
        "SELECT id, relevance FROM papers WHERE selected=0 AND relevance>=0")]
    pool += [("c", r[0], r[1]) for r in con.execute("SELECT openalex, score FROM cand WHERE score>=0")]
    pool.sort(key=lambda x: -(x[2] or 0))
    for kind, ident, s in pool:
        if n >= target:
            break
        if kind == "p":
            con.execute("UPDATE papers SET selected=1 WHERE id=?", (ident,))
        else:
            rec = json.loads(con.execute("SELECT rec FROM cand WHERE openalex=?", (ident,)).fetchone()[0])
            if not rec.get("title"):
                continue
            pid = upsert(con, rec, origin="expansion", tier=1)
            con.execute("UPDATE papers SET selected=1, relevance=? WHERE id=?", (s, pid))
        n += 1
    # edges among pool papers
    oa2id = {r[0]: r[1] for r in con.execute("SELECT openalex, id FROM papers WHERE openalex IS NOT NULL")}
    oa2id.update({"S2:" + r[0]: r[1] for r in con.execute("SELECT s2, id FROM papers WHERE s2 IS NOT NULL")})
    for a, b in con.execute("SELECT citing, cited FROM cand_edges").fetchall():
        if a in oa2id and b in oa2id:
            con.execute("INSERT OR IGNORE INTO edges VALUES (?,?)", (oa2id[a], oa2id[b]))
    con.commit()
    log(f"select done: {con.execute('SELECT count(*) FROM papers WHERE selected=1').fetchone()[0]} selected; "
        f"score cutoff {s:.3f}", "expand")


def select_chapter(con, n_new):
    """Add the n_new papers closest to the CURRENT chapter (REFENGINE_CHAPTER) to the selected pool.
    Score = 0.7 rank(dense similarity to chapter paragraphs + this chapter's topic profiles) + 0.3 rank(graph links).
    Seeds found by this chapter's memory list are always selected. Never deselects."""
    topics = json.load(open(TOPICS))["topics"]
    default_ch = CFG.get("refengine.default_chapter") or 1  # topics without "chapter" belong to the default chapter
    targets = chapter_paragraphs() + [t["profile"] for t in topics.values() if t.get("chapter", default_ch) == CH]
    tvec = embed_cached(con, [f"target:ch{CH}:{i}:{hash(t)}" for i, t in enumerate(targets)], targets)
    T = np.stack(list(tvec.values()))
    items = []
    for r in con.execute("SELECT id, title, abstract, type FROM papers WHERE selected=0"):
        items.append(("p", r["id"], f"{r['title']}. {r['abstract'] or ''}", 1.0, r["type"]))
    have_s2 = {r[0] for r in con.execute("SELECT s2 FROM papers WHERE s2 IS NOT NULL")}
    for oaid, rec, wl in con.execute("SELECT openalex, rec, w_links FROM cand WHERE rec IS NOT NULL"):
        if oaid.startswith("S2:") and oaid[3:] in have_s2:
            continue
        rec = json.loads(rec)
        items.append(("c", oaid, f"{rec['title']}. {rec.get('abstract') or ''}", wl or 0, rec.get("type")))
    ev = embed_cached(con, [f"{k}:{i}" for k, i, _, _, _ in items], [t for _, _, t, _, _ in items])
    S = np.stack([ev[f"{k}:{i}"] for k, i, _, _, _ in items]) @ T.T
    dense = 0.5 * S.max(1) + 0.5 * np.sort(S, 1)[:, -3:].mean(1)
    sc = 0.7 * rank01(dense) + 0.3 * rank01([math.log1p(w) for _, _, _, w, _ in items])
    n = 0
    for pid, in con.execute("SELECT paper_id FROM origins WHERE origin LIKE 'memory:%'").fetchall():
        n += con.execute("UPDATE papers SET selected=1 WHERE id=? AND selected=0", (pid,)).rowcount
    log(f"select_chapter ch{CH}: {n} memory seeds selected; ranking {len(items)} candidates", "expand")
    cut = None
    for j in np.argsort(-sc):
        if n >= n_new:
            break
        kind, ident, _, _, typ = items[j]
        if typ in BAD_TYPES:
            continue
        if kind == "p":
            if not con.execute("UPDATE papers SET selected=1, relevance=coalesce(relevance, ?) WHERE id=? AND selected=0",
                               (float(sc[j]), ident)).rowcount:
                continue
        else:
            rec = json.loads(con.execute("SELECT rec FROM cand WHERE openalex=?", (ident,)).fetchone()[0])
            if not rec.get("title"):
                continue
            pid = upsert(con, rec, origin=f"expansion:ch{CH}", tier=1)
            if not con.execute("UPDATE papers SET selected=1, relevance=coalesce(relevance, ?) WHERE id=? AND selected=0",
                               (float(sc[j]), pid)).rowcount:
                continue
        con.execute("INSERT OR IGNORE INTO origins SELECT id, ? FROM papers WHERE id=(SELECT max(id) FROM papers WHERE selected=1 AND relevance=?)",
                    (f"selected_for:ch{CH}", float(sc[j])))
        n += 1
        cut = float(sc[j])
    con.commit()
    log(f"select_chapter ch{CH}: +{n} papers (score cutoff {cut}); selected total "
        f"{con.execute('SELECT count(*) FROM papers WHERE selected=1').fetchone()[0]}", "expand")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["select_chapter", "fetch", "fetch_s2", "fetch_oc", "score", "select", "all", "all_s2", "all_oc"])
    ap.add_argument("--target", type=int, default=2000)
    ap.add_argument("--no-embed", action="store_true", help="score without the embedding model")
    a = ap.parse_args()
    con = db()
    con.executescript(CAND_SCHEMA)
    if a.step == "select_chapter":
        select_chapter(con, a.target)
        return
    if a.step in ("fetch", "all"):
        fetch(con)
    if a.step in ("fetch_s2", "all_s2"):
        fetch_s2(con)
    if a.step in ("fetch_oc", "all_oc"):
        fetch_oc(con)
    if a.step in ("score", "all", "all_s2", "all_oc"):
        score(con, no_embed=a.no_embed)
    if a.step in ("select", "all", "all_s2", "all_oc"):
        select(con, a.target)


if __name__ == "__main__":
    main()
