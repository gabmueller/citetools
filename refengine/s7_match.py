"""Stage 7: match the statements of the current chapter (REFENGINE_CHAPTER) against the index and pre-judge them locally.

1. segment the chapter .tex file into statements (sentence + line number, previous sentence as context)
2. hybrid retrieval: dense (qwen3-embedding, query instruction) + BM25 (FTS5), reciprocal rank fusion, aggregated
   per paper (best units per paper)
3. JevK5 (local decision model): P(supports), P(contradicts) per (statement, best passage of paper);
   for review articles additionally P(suitable general reference)
4. shortlist -> out/shortlist/ch<N>.json (consumed by the Claude review stage and s9_report.py)
usage: python s7_match.py [--top-papers 20] [--only-lines 23,24] [--no-embed] [--no-judge]
  --no-embed: BM25 + literal retrieval only (no embedding model); --no-judge: no JevK5, the shortlist is the top
  retrieved papers with p_support = null
"""
import argparse
import json
import re
from collections import defaultdict

import numpy as np

from lib import FIELD, OUT, PREFIX, chapter_tex, db, log, tdb
import hashlib

from llm import embed
from llm import jevk5_decide as _jev

_T = None


def jevk5_decide(ev, crit, opts):
    """JevK5 with persistent cache (text.sqlite: judge_cache) so matching can resume after a time box."""
    k = hashlib.sha1(json.dumps([ev, crit, opts], sort_keys=True).encode()).hexdigest()
    row = _T.execute("SELECT v FROM judge_cache WHERE k=?", (k,)).fetchone()
    if row:
        return json.loads(row[0])
    v = _jev(ev, crit, opts)
    _T.execute("INSERT OR REPLACE INTO judge_cache VALUES (?,?)", (k, json.dumps(v)))
    _T.commit()
    return v

QUERY_INSTR = (f"Instruct: Given a statement from a {FIELD} PhD thesis, retrieve passages from scientific papers that "
               "support or contradict it\nQuery: ")
STOP = set("""a an the of in on at to for from by with and or as is are was were be been being this that these those it its
we our us their they them which who whom whose than then thus such can could may might will would shall should do does
did done not no nor also only both each other into over under about between through during before after above below
up down out off again further once here there when where why how all any few more most some own same so too very just
however therefore while whereas besides via per e g i""".split())


# --------------------------------------------------------------------------- chapter segmentation
def clean_tex(s: str) -> str:
    s = re.sub(r"\\textcolor\{[^}]*\}\{\\textbf\{([^}]*)\}\}", r"[\1]", s)
    s = re.sub(r"\\(cref|ref|label|eqref)\{[^}]*\}", "[ref]", s)
    s = re.sub(r"~?\\cite\{([^}]*)\}", lambda m: f" [cite:{m.group(1)}]", s)
    s = re.sub(r"\\(qty|SI)\{([^}]*)\}\{([^}]*)\}", r"\2 \3", s)
    s = re.sub(r"\\si\{([^}]*)\}", r"\1", s)
    s = re.sub(r"\\(textit|textbf|emph|mathrm|text)\{([^}]*)\}", r"\2", s)
    s = s.replace("\\micro", "µ").replace("\\milli", "m").replace("\\pico", "p").replace("\\kelvin", "K")
    s = s.replace("\\meter", "m").replace("\\nano", "n").replace("\\tesla", "T").replace("\\per", "/").replace("\\square", "sq ")
    s = s.replace("\\metre", "m").replace("\\second", "s").replace("\\\\", " ").replace("\\noindent", "")
    s = re.sub(r"\\[a-zA-Z]+", lambda m: m.group(0)[1:] if m.group(0) in ("\\hbar", "\\omega", "\\lambda", "\\sigma",
                                                                         "\\phi", "\\Gamma", "\\delta") else " ", s)
    return re.sub(r"\s+", " ", s).strip()


def statements():
    lines = chapter_tex().read_text().splitlines()
    out, section, in_math = [], "Chapter intro", False
    prev = ""
    # single-file documents: only the body between \begin{document} and \end{document}
    body = [i for i, l in enumerate(lines) if l.strip().startswith("\\begin{document}")]
    start = body[0] + 1 if body else 0
    for no, raw in enumerate(lines, start=1):
        l = raw.strip()
        if no <= start:
            continue
        if l.startswith("\\end{document}"):
            break
        if not l or l.startswith("%"):
            continue
        if l.startswith("\\begin{align") or l.startswith("\\begin{equation"):
            in_math = True
        if in_math:
            if l.startswith("\\end{align") or l.startswith("\\end{equation"):
                in_math = False
            continue
        m = re.match(r"\\(chapter|section|subsection)\{(.*)\}", l)
        if m:
            section = m.group(2); continue
        if l.startswith("\\label") or l.startswith("\\end{") or l.startswith("\\begin{"):
            continue
        full = clean_tex(l)
        # several sentences on one tex line -> one statement each, numbered line.01, line.02, ...
        parts, buf = [], ""
        for piece in re.split(r"(?<=[.!?])\s+(?=[A-Z\[])", full):
            buf = f"{buf} {piece}".strip() if buf else piece
            if re.search(r"\b(e\.g|i\.e|cf|Fig|Eq|Ref|Sec|et al|vs|resp)\.$", buf) or len(buf.split()) < 6:
                continue
            parts.append(buf)
            buf = ""
        if buf:
            if parts and len(buf.split()) < 6:
                parts[-1] += " " + buf
            else:
                parts.append(buf)
        for k, text in enumerate(parts, start=1):
            if len(text.split()) < 6:
                continue
            cites = re.findall(r"\[cite:([^\]]*)\]", text)
            plain = re.sub(r"\s*\[cite:[^\]]*\]", "", text)
            out.append(dict(line=no if len(parts) == 1 else round(no + k / 100, 2), section=section, text=plain,
                            context=prev, existing_cites=[c.strip() for cs in cites for c in cs.split(",")]))
            prev = plain
    return out


# --------------------------------------------------------------------------- retrieval
class Index:
    def __init__(self, t, vectors=True):
        rows = t.execute("SELECT u.id, u.paper_id, v.v FROM units u JOIN vec v ON v.unit_id=u.id").fetchall() if vectors else []
        self.ids = np.array([r[0] for r in rows])
        self.pids = np.array([r[1] for r in rows])
        self.M = np.stack([np.frombuffer(r[2], dtype=np.float16) for r in rows]).astype(np.float32) if rows else None
        self.t = t
        log(f"match: index with {len(self.ids)} vectors", "match")

    def dense(self, q, k=100):
        if q is None or self.M is None:
            return []
        s = self.M @ q
        top = np.argpartition(-s, min(k, len(s) - 1))[:k]
        top = top[np.argsort(-s[top])]
        return [(int(self.ids[i]), float(s[i])) for i in top]

    def bm25(self, text, k=100):
        words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9\-]{2,}", text.lower()) if w not in STOP]
        if not words:
            return []
        q = " OR ".join(f'"{w}"' for w in dict.fromkeys(words))
        try:
            rows = self.t.execute("SELECT rowid, bm25(units_fts) FROM units_fts WHERE units_fts MATCH ? "
                                  "ORDER BY bm25(units_fts) LIMIT ?", (q, k)).fetchall()
        except Exception:  # noqa: BLE001
            return []
        return [(r[0], -r[1]) for r in rows]


def build_sentence_fts(t):
    """Literal index over ALL sentences of all PDFs (data/sentfts.sqlite), rebuilt when the sentence count changed."""
    import sqlite3
    from lib import DATA
    f = sqlite3.connect(DATA / "sentfts.sqlite", timeout=120)
    f.execute("CREATE VIRTUAL TABLE IF NOT EXISTS sf USING fts5(text, paper_id UNINDEXED, page UNINDEXED, "
              "has_cite UNINDEXED, tokenize='porter unicode61')")
    f.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
    n = t.execute("SELECT count(*) FROM sentences").fetchone()[0]
    old = f.execute("SELECT v FROM meta WHERE k='n'").fetchone()
    if not old or int(old[0]) != n:
        f.execute("DELETE FROM sf")
        cur = t.execute("SELECT id, text, paper_id, page, has_cite FROM sentences")
        while True:
            rows = cur.fetchmany(20000)
            if not rows:
                break
            f.executemany("INSERT INTO sf (rowid, text, paper_id, page, has_cite) VALUES (?,?,?,?,?)", [tuple(r) for r in rows])
        f.execute("INSERT OR REPLACE INTO meta VALUES ('n', ?)", (str(n),))
        f.commit()
        log(f"match: sentence full-text index rebuilt ({n} sentences)", "match")
    return f


def fts_query(text):
    """OR-query of content words and numbers (numbers as phrases, e.g. "0.40" -> tokens 0 40)."""
    toks = []
    for w in re.findall(r"\d+(?:[.,]\d+)?|[A-Za-z][A-Za-z0-9\-]{2,}|\b(?:[a-zµ][A-Z]|\d[A-Z]|[A-Z]{2})\b", text):
        if w.lower() in STOP:
            continue
        if w[0].isdigit() and len(w) < 2:
            continue
        toks.append(w.lower())
    toks = list(dict.fromkeys(toks))
    return " OR ".join(f'"{w}"' for w in toks) if toks else None


def rrf(*lists, k=60):
    sc = defaultdict(float)
    for L in lists:
        for rank, (uid, _) in enumerate(L):
            sc[uid] += 1.0 / (k + rank)
    return sc


CRIT_SUP = ("Does the passage from a published paper provide evidence that supports the thesis statement, so that the "
            "paper could be cited for this statement?")
CRIT_CON = ("Does the passage from a published paper contradict or substantially qualify the thesis statement "
            "(different numbers, opposite conclusion, or a limitation the statement ignores)?")
CRIT_REV = ("The paper is a review/overview article. Is it a suitable general reference for the topic of the thesis "
            "statement?")
YN = [("yes", "yes"), ("no", "no")]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top-papers", type=int, default=20)
    ap.add_argument("--only-lines")
    ap.add_argument("--no-embed", action="store_true", help="no dense retrieval (BM25 + literal only)")
    ap.add_argument("--no-judge", action="store_true", help="no JevK5 judgments")
    a = ap.parse_args()
    judge = not a.no_judge
    global _T
    con, t = db(), tdb()
    import sqlite3
    from lib import DATA
    _T = sqlite3.connect(DATA / "judge.sqlite", timeout=120)  # own file: no lock contention with claims/index
    _T.execute("CREATE TABLE IF NOT EXISTS judge_cache (k TEXT PRIMARY KEY, v TEXT)")
    papers = {r["id"]: r for r in con.execute("SELECT * FROM papers")}
    kinds = {r[0]: r[1] for r in t.execute("SELECT paper_id, paper_kind FROM claims_done")}
    idx = Index(t, vectors=not a.no_embed)
    sf = build_sentence_fts(t)
    sts = statements()
    if a.only_lines:
        keep = {float(x) for x in a.only_lines.split(",")}
        sts = [s for s in sts if s["line"] in keep]
    log(f"match: {len(sts)} statements", "match")
    qv = ([None] * len(sts) if a.no_embed or idx.M is None or not sts else
          embed([QUERY_INSTR + (s["context"][-300:] + " " if s["context"] else "") + s["text"] for s in sts]))
    results = []
    for s, q in zip(sts, qv):
        if q is not None:
            q = np.asarray(q, dtype=np.float32); q /= np.linalg.norm(q) + 1e-9
        fq = fts_query(s["text"])
        lit = []  # literal hits over ALL sentences: ids are negative sentence ids to keep them apart from unit ids
        if fq:
            try:
                lit = [(-r[0], -r[1]) for r in sf.execute(
                    "SELECT rowid, bm25(sf) FROM sf WHERE sf MATCH ? ORDER BY bm25(sf) LIMIT 100", (fq,))]
            except Exception:  # noqa: BLE001
                lit = []
        fused = rrf(idx.dense(q), idx.bm25(s["text"]), lit)
        uids = [u for u in fused if u > 0]
        units = {r[0]: r for r in t.execute(
            f"SELECT id, kind, paper_id, text, page, ref_id FROM units WHERE id IN ({','.join(map(str, uids))})")} if uids else {}
        sids = [-u for u in fused if u < 0]
        for r in (t.execute(f"SELECT id, paper_id, text, page FROM sentences WHERE id IN ({','.join(map(str, sids))})")
                  if sids else []):
            units[-r[0]] = (-r[0], "sent_any", r[1], r[2], r[3], r[0])
        per_paper = defaultdict(list)
        seen_txt = set()
        for uid, sc in sorted(fused.items(), key=lambda x: -x[1]):
            if uid in units and (units[uid][2], units[uid][3][:80]) not in seen_txt:
                seen_txt.add((units[uid][2], units[uid][3][:80]))
                per_paper[units[uid][2]].append((sc, units[uid]))
        ranked = sorted(per_paper.items(), key=lambda kv: -(kv[1][0][0] + 0.3 * (kv[1][1][0] if len(kv[1]) > 1 else 0)))
        cands = []
        ranked = ranked[: a.top_papers]
        # papers the author already cites in this sentence are always candidates (to verify the citation)
        key2id = {p["key"]: i for i, p in papers.items()}
        for k in s["existing_cites"]:
            pid_k = key2id.get(k)
            if pid_k and pid_k not in [r[0] for r in ranked]:
                ranked.append((pid_k, per_paper.get(pid_k, [])))
        for pid, us in ranked:
            p = papers[pid]
            best = us[:2]
            if fq:  # best literal sentences inside this paper (any sentence, also without "we show" cue)
                try:
                    have = {u[3][:80] for _, u in best}
                    for r in sf.execute("SELECT rowid, text, page FROM sf WHERE sf MATCH ? AND paper_id=? "
                                        "ORDER BY bm25(sf) LIMIT 3", (fq, pid)):
                        if r[1][:80] not in have and len(best) < 4:
                            best.append((0.0, (-r[0], "sent_any", pid, r[1], r[2], r[0])))
                            have.add(r[1][:80])
                except Exception:  # noqa: BLE001
                    pass
            ps, pc = 0.0, 0.0
            passages = []
            for bi, (sc, u) in enumerate(best):
                quote = u[3]
                if u[1] == "claim":  # literal quote for claims
                    quote = t.execute("SELECT quote FROM claims WHERE id=?", (u[5],)).fetchone()[0]
                ev = {"thesis_statement": s["text"], "paper": f"{p['title']} ({p['year']})",
                      "passage": (u[3] + (" | quote: " + quote if u[1] == "claim" else ""))[:1200]}
                p_s = jevk5_decide(ev, CRIT_SUP, YN)["yes"] if judge else None
                p_c = (jevk5_decide(ev, CRIT_CON, YN)["yes"] if bi < 2 else 0.0) if judge else None
                ps, pc = max(ps, p_s or 0.0), max(pc, p_c or 0.0)
                passages.append(dict(unit_kind=u[1], text=u[3], quote=quote, page=u[4],
                                     p_support=None if p_s is None else round(p_s, 3),
                                     p_contradict=None if p_c is None else round(p_c, 3), fused=round(sc, 4)))
            is_rev = bool(p["is_review"]) or kinds.get(pid) == "review"
            p_rev = None
            if is_rev and judge:
                p_rev = jevk5_decide({"thesis_statement": s["text"], "review": f"{p['title']} ({p['year']})",
                                      "abstract": (p["abstract"] or "")[:800]}, CRIT_REV, YN)["yes"]
            cands.append(dict(has_pdf=p["pdf_status"] == "ok", cited_by_author=p["key"] in s["existing_cites"],
                              key=p["key"], title=p["title"], year=p["year"], venue=p["venue"], doi=p["doi"],
                              arxiv=p["arxiv"], is_review=is_rev, paper_kind=kinds.get(pid),
                              p_support=round(ps, 3) if judge else None, p_contradict=round(pc, 3) if judge else None,
                              p_review_fit=None if p_rev is None else round(p_rev, 3), passages=passages))
        if judge:
            short = [c for c in cands if c["p_support"] >= 0.4 or c["p_contradict"] >= 0.4
                     or (c["p_review_fit"] or 0) >= 0.5 or c["cited_by_author"]]
            short += [c for c in cands[:3] if c not in short]
        else:  # without the judge: the best retrieved papers (retrieval order) + the author's own citations
            short = cands[:5] + [c for c in cands[5:] if c["cited_by_author"]]
        results.append(dict(s, candidates=short, n_retrieved=len(cands)))
        log(f"  line {s['line']}: {len(short)} shortlisted "
            f"({sum((c['p_support'] or 0) >= 0.6 for c in short)} sup, "
            f"{sum((c['p_contradict'] or 0) >= 0.6 for c in short)} con)", "match")
    (OUT / "shortlist").mkdir(parents=True, exist_ok=True)
    json.dump(results, open(OUT / "shortlist" / f"{PREFIX}.json", "w"), indent=1, ensure_ascii=False)
    log(f"match done: {len(results)} statements -> out/shortlist/{PREFIX}.json", "match")


if __name__ == "__main__":
    main()
