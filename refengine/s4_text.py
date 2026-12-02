"""Stage 4: PDF -> sentences (with page numbers, section, citation flag, own-result cue flag).

Table `sentences`: id, paper_id, page, idx, section, text, has_cite, cue, cand
  cand = 1 for candidate sentences: abstract / conclusion sentences and result-cue sentences without citation marker.
usage: python s4_text.py [--keys K1,K2] [--workers 6]
"""
import argparse
import re
from concurrent.futures import ProcessPoolExecutor

import fitz

from lib import PDF_DIR, db, log, tdb

SCHEMA = """
CREATE TABLE IF NOT EXISTS sentences (id INTEGER PRIMARY KEY, paper_id INTEGER, page INTEGER, idx INTEGER,
  section TEXT, text TEXT, has_cite INTEGER, cue INTEGER, cand INTEGER);
CREATE INDEX IF NOT EXISTS ix_sent_paper ON sentences(paper_id);
CREATE TABLE IF NOT EXISTS text_done (paper_id INTEGER PRIMARY KEY, n_sent INTEGER, n_pages INTEGER, status TEXT);
"""
REF_HEAD = re.compile(r"^\s*(\d+\.?\s*)?(references|bibliography|references and notes|literature cited)\s*$", re.I)
SEC_HEAD = re.compile(r"^\s*((\d+|[IVX]+)\.?(\d+\.?)*\s+)?(abstract|introduction|background|theory|theoretical model|"
                      r"model|methods?|experimental setup|experiment|setup|results?|results and discussion|discussion|"
                      r"conclusions?|summary|outlook|summary and outlook|conclusion and outlook|acknowledg(e)?ments?|"
                      r"appendix|supplementary|data availability|author contributions|competing interests)\b.{0,40}$",
                      re.I)
ABBR = re.compile(r"\b(et al|Fig|Figs|Eq|Eqs|Ref|Refs|Sec|Secs|Tab|e\.g|i\.e|cf|vs|approx|resp|No|Vol|ca|Dr|Prof)\.$")
CITE = re.compile(r"\[\s*\d+(\s*[-–,]\s*\d+)*\s*\]|\bRefs?\.\s*\d|\(\s*[A-Z][A-Za-z\-]+( et al\.)?,? (19|20)\d\d[a-z]?\s*[;)]"
                  r"|[A-Za-z\)]\s?(\d{1,3}([,–-]\d{1,3})*)$"
                  r"|[a-z]{3,}[.,]?\d{1,3}(?:[,–-]\d{1,3})*(?=[\s.,;:)]|$)")  # superscript refs: atoms12,13
CUE = re.compile(r"\b(we|our|here|this work|this paper|in this article)\b.{0,60}\b(demonstrat|show|observ|measur|find|found|"
                 r"report|achiev|realiz|present|propos|develop|obtain|reach|introduc|derive|establish|confirm|reveal|"
                 r"predict|calculat|simulat|perform|investigat|implement)\w*", re.I)
AFFIL = re.compile(r"Universit|Institut|Laborator|@|Electronic mail|Department|Dated:|arXiv:|Received|Accepted|"
                   r"These authors contributed|Correspondence", re.I)
RESULT_SEC = ("abstract", "conclusion", "summary", "outlook", "results", "discussion")


def page_lines(doc):
    """Horizontal text lines in native block order (skips rotated arXiv sidebar, figures' vertical labels)."""
    for pno, page in enumerate(doc, start=1):
        for b in page.get_text("dict")["blocks"]:
            for l in b.get("lines", []):
                dx, dy = l.get("dir", (1, 0))
                if abs(dy) > 0.1 or dx < 0.9:
                    continue
                t = "".join(sp["text"] for sp in l["spans"]).strip()
                if t:
                    yield pno, t


def split_sentences(chunks):
    """chunks: list of (page, section, text-with-newlines) -> sentences (page, section, text)."""
    out = []
    for page, sec, text in chunks:
        text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)  # de-hyphenate
        text = re.sub(r"\s*\n\s*", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        parts = re.split(r"(?<=[.!?])\s+(?=[A-Z(\[])", text)
        buf = ""
        for p in parts:
            buf = f"{buf} {p}".strip() if buf else p
            if ABBR.search(buf) or len(buf) < 25:
                continue
            out.append((page, sec, buf))
            buf = ""
        if buf:
            out.append((page, sec, buf))
    return out


def extract(path):
    doc = fitz.open(path)
    n_pages = doc.page_count
    sec = "front"
    chunks, cur, cur_page = [], [], 1
    stop = False
    lines = [(p, l) for p, l in page_lines(doc) if p <= 400]
    # references heading: take the LAST occurrence in the second half of the document
    ref_at = None
    for i, (pno, line) in enumerate(lines):
        if REF_HEAD.match(line) and pno >= n_pages * 0.4:
            ref_at = i
    for i, (pno, line) in enumerate(lines):
        if ref_at is not None and i >= ref_at:
            # allow appendices/methods after references (Nature style): resume at a Methods/Appendix heading
            if not stop:
                stop = True
            m = SEC_HEAD.match(line)
            if m and m.group(4).lower().startswith(("method", "appendix", "supplementary")) and i > ref_at + 3:
                stop = False
                ref_at = None
            else:
                continue
        m = SEC_HEAD.match(line) if len(line) < 60 else None
        if m or pno != cur_page:
            if cur:
                chunks.append((cur_page, sec, "\n".join(cur)))
            cur = []
            cur_page = pno
            if m:
                sec = m.group(4).lower()
                continue
        cur.append(line)
    if cur:
        chunks.append((cur_page, sec, "\n".join(cur)))
    doc.close()
    sents = []
    for page, s, text in split_sentences(chunks):
        if len(text) < 30 or len(text) > 1500 or sum(c.isalpha() for c in text) < 0.6 * len(text):
            continue
        has_cite = int(bool(CITE.search(text)))
        cue = int(bool(CUE.search(text)))
        res_sec = any(s.startswith(r) for r in RESULT_SEC)
        front_ok = (page == 1 and s in ("front", "abstract") and not has_cite and len(text.split()) >= 12
                    and not AFFIL.search(text))
        cand = int((cue and not has_cite) or front_ok or
                   (res_sec and s != "results" and not has_cite))
        sents.append((page, s, text, has_cite, cue, cand))
    return sents, n_pages


def work(args):
    pid, key = args
    path = PDF_DIR / f"{key}.pdf"
    try:
        sents, n_pages = extract(path)
        return pid, sents, n_pages, "ok"
    except Exception as e:  # noqa: BLE001
        return pid, [], 0, f"error: {e}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keys")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--redo", action="store_true")
    a = ap.parse_args()
    rows = db().execute("SELECT id, key FROM papers WHERE pdf_status='ok'").fetchall()
    con = tdb()
    con.executescript(SCHEMA)
    if a.keys:
        ks = set(a.keys.split(","))
        rows = [r for r in rows if r["key"] in ks]
    done = {r[0] for r in con.execute("SELECT paper_id FROM text_done")}
    if not a.redo:
        rows = [r for r in rows if r["id"] not in done]
    # papers whose extraction was started twice without finishing (hanging / huge PDF) are skipped
    con.execute("CREATE TABLE IF NOT EXISTS text_try (paper_id INTEGER PRIMARY KEY, n INTEGER)")
    tries = {r[0]: r[1] for r in con.execute("SELECT paper_id, n FROM text_try")}
    for r in [r for r in rows if tries.get(r["id"], 0) >= 2]:
        con.execute("INSERT OR REPLACE INTO text_done VALUES (?,?,?,?)", (r["id"], 0, 0, "timeout"))
        log(f"  text: giving up on {r['key']} (2 unfinished attempts)", "text")
    rows = [r for r in rows if tries.get(r["id"], 0) < 2]
    con.commit()
    log(f"text: {len(rows)} papers", "text")
    from concurrent.futures import as_completed
    with ProcessPoolExecutor(a.workers) as ex:
        futs = {}
        for r in rows:
            futs[ex.submit(work, (r["id"], r["key"]))] = r["id"]
        started = set()
        for n, fut in enumerate(as_completed(futs)):
            pid, sents, n_pages, status = fut.result()
            con.execute("DELETE FROM sentences WHERE paper_id=?", (pid,))
            con.executemany("INSERT INTO sentences (paper_id,page,idx,section,text,has_cite,cue,cand) VALUES (?,?,?,?,?,?,?,?)",
                            [(pid, p, i, s, t, h, c, cd) for i, (p, s, t, h, c, cd) in enumerate(sents)])
            con.execute("INSERT OR REPLACE INTO text_done VALUES (?,?,?,?)", (pid, len(sents), n_pages, status))
            con.execute("DELETE FROM text_try WHERE paper_id=?", (pid,))
            con.commit()
            if n == a.workers * 3:  # whatever is still running from the first batch after a while is suspicious
                for f, fid in list(futs.items())[: a.workers]:
                    if not f.done() and fid not in started:
                        started.add(fid)
                        con.execute("INSERT INTO text_try VALUES (?, 1) ON CONFLICT(paper_id) DO UPDATE SET n=n+1", (fid,))
                con.commit()
            if n % 50 == 0:
                log(f"  text {n}/{len(rows)}", "text")
    con.commit()
    log("text done", "text")


if __name__ == "__main__":
    main()
