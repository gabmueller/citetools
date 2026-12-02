"""Stage 5: per paper, a local model (qwen3 via ollama) condenses the candidate sentences into the paper's OWN
claims (5-20). The model only returns sentence ids; the literal quote is taken mechanically from the PDF text,
so quotes cannot be hallucinated.  Papers are processed in order of relevance.

Table `claims`: id, paper_id, claim, kind, sentence_ids (json), quote, page
Table `claims_done`: paper_id, paper_kind, n_claims, status
usage: python s5_claims.py [--limit N] [--max-minutes M] [--model qwen3:4b] [--keys ...]
"""
import argparse
import json
import time

from lib import FIELD, db, log, tdb
from llm import GEN_MODEL, generate

SCHEMA = """
CREATE TABLE IF NOT EXISTS claims (id INTEGER PRIMARY KEY, paper_id INTEGER, claim TEXT, kind TEXT,
  sentence_ids TEXT, quote TEXT, page INTEGER);
CREATE INDEX IF NOT EXISTS ix_claims_paper ON claims(paper_id);
CREATE TABLE IF NOT EXISTS claims_done (paper_id INTEGER PRIMARY KEY, paper_kind TEXT, n_claims INTEGER, status TEXT,
  model TEXT, seconds REAL);
"""
FMT = {
    "type": "object",
    "properties": {
        "paper_kind": {"type": "string", "enum": ["original_experiment", "original_theory", "review", "proposal_or_roadmap",
                                                  "technical_or_instrument", "software", "thesis_or_book", "other"]},
        "claims": {"type": "array", "items": {"type": "object", "properties": {
            "claim": {"type": "string"},
            "kind": {"type": "string", "enum": ["result", "method", "theory", "proposal", "review_statement"]},
            "sentence_ids": {"type": "array", "items": {"type": "integer"}}},
            "required": ["claim", "kind", "sentence_ids"]}},
    },
    "required": ["paper_kind", "claims"],
}
PROMPT = """You extract the scientific contributions of a {field} paper.

Paper: "{title}" ({year}), {venue}.
Abstract: {abstract}

Numbered sentences from the paper (citation-free sentences from abstract, results, conclusions and "we show/measure/..." statements):
{sents}

Task: list the paper's OWN claims, i.e. results, measurements, methods, derivations or proposals that are contributions of THIS paper (5 to 20 claims, fewer if the paper has fewer). Do NOT list background facts the paper only cites from others. For a review article, list its main summarising statements (kind "review_statement").
For each claim write one precise, self-contained sentence including the key numbers and conditions, and give the ids of the sentences above that state it (1-3 ids, must be ids from the list).
Write plain text with unicode symbols (no LaTeX, no backslashes). Also classify the paper kind."""


def select_sentences(t, pid, cap=70):
    rows = t.execute("SELECT id, idx, page, section, text, cand, cue, has_cite FROM sentences WHERE paper_id=? ORDER BY idx",
                     (pid,)).fetchall()
    cand = [r for r in rows if r["cand"]]
    if len(cand) < 20:  # add citation-free sentences from result-like sections
        extra = [r for r in rows if not r["cand"] and not r["has_cite"] and r["section"] in (
            "results", "discussion", "conclusion", "conclusions", "summary", "outlook", "abstract")]
        cand += extra[: max(0, 30 - len(cand))]
        cand.sort(key=lambda r: r["idx"])
    if len(cand) > cap:  # keep cue sentences first, then front/conclusion
        pri = sorted(cand, key=lambda r: (-(r["cue"]), r["idx"]))[:cap]
        cand = sorted(pri, key=lambda r: r["idx"])
    return cand


def process(con, t, paper, model):
    pid = paper["id"]
    sents = select_sentences(t, pid)
    if not sents:
        return "no_text", None, []
    local = {i + 1: s for i, s in enumerate(sents)}
    stext = "\n".join(f"[{i}] {s['text'][:600]}" for i, s in local.items())
    prompt = PROMPT.format(field=FIELD, title=paper["title"], year=paper["year"], venue=paper["venue"] or "",
                           abstract=(paper["abstract"] or "")[:2500], sents=stext)
    for attempt in range(2):
        raw = generate(prompt, model=model, fmt=FMT, num_ctx=16384, num_predict=3000)
        try:
            js = json.loads(raw)
            break
        except json.JSONDecodeError:
            js = None
    if not js:
        return "bad_json", None, []
    out = []
    for c in js.get("claims", [])[:25]:
        ids = [i for i in c.get("sentence_ids", []) if i in local][:3]
        if not ids or not c.get("claim"):
            continue
        quote = " ".join(local[i]["text"] for i in ids)
        out.append((pid, c["claim"].strip(), c.get("kind", "result"), json.dumps([local[i]["id"] for i in ids]),
                    quote, local[ids[0]]["page"]))
    return "ok", js.get("paper_kind"), out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=100000)
    ap.add_argument("--max-minutes", type=float, default=1e9)
    ap.add_argument("--model", default=GEN_MODEL)
    ap.add_argument("--keys")
    a = ap.parse_args()
    con, t = db(), tdb()
    t.executescript(SCHEMA)
    done = {r[0] for r in t.execute("SELECT paper_id FROM claims_done")}
    texted = {r[0] for r in t.execute("SELECT paper_id FROM text_done WHERE status='ok'")}
    papers = con.execute("SELECT * FROM papers WHERE pdf_status='ok' ORDER BY (key GLOB 'P[0-9]') DESC, relevance DESC").fetchall()
    if a.keys:
        ks = set(a.keys.split(","))
        papers = [p for p in papers if p["key"] in ks]
        done -= {p["id"] for p in papers}
    todo = [p for p in papers if p["id"] in texted and p["id"] not in done][: a.limit]
    log(f"claims: {len(todo)} papers to do ({len(done)} done)", "claims")
    t0 = time.time()
    for n, p in enumerate(todo):
        if (time.time() - t0) / 60 > a.max_minutes:
            log(f"claims: time budget reached after {n} papers", "claims")
            break
        ts = time.time()
        status, kind, rows = process(con, t, p, a.model)
        t.execute("DELETE FROM claims WHERE paper_id=?", (p["id"],))
        t.executemany("INSERT INTO claims (paper_id,claim,kind,sentence_ids,quote,page) VALUES (?,?,?,?,?,?)", rows)
        t.execute("INSERT OR REPLACE INTO claims_done VALUES (?,?,?,?,?,?)",
                  (p["id"], kind, len(rows), status, a.model, time.time() - ts))
        t.commit()
        if n % 10 == 0:
            log(f"  claims {n}/{len(todo)} {p['key']}: {len(rows)} claims, {time.time() - ts:.1f}s", "claims")
    remaining = len([1 for p in papers if p["id"] in texted]) - t.execute("SELECT count(*) FROM claims_done").fetchone()[0]
    log(f"claims run finished; remaining with text: {remaining}", "claims")


if __name__ == "__main__":
    main()
