"""Stage 9: final table from the Claude review (out/review/*.json) + shortlist (out/shortlist/ch<N>.json).

Outputs (in out/, prefix ch<N> = REFENGINE_CHAPTER):
  ch<N>_citations.md    - one table per section; PDF links are relative (click in VS Code), page anchors
  ch<N>_citations.html  - same, filterable/sortable single table
  ch<N>_citations.csv   - flat table
  ch<N>_candidates.bib  - BibTeX for all suggested keys (keys already in thesis references.bib are marked)
"""
import csv
import glob
import html
import json
import re

from lib import CFG, CH, CH_TITLE, OUT, PDF_DIR, PREFIX, bib_keys_text, chapter_tex, db

VERDICT_ORDER = {"supports": 0, "review": 1, "qualifies": 2, "contradicts": 3}


def load(rnd):
    short = {s["line"]: s for s in json.load(open(OUT / "shortlist" / f"{PREFIX}.json"))}
    rev = {}
    from check_review import check
    files = sorted(glob.glob(str(OUT / "review" / f"{rnd}_*.json")))
    if rnd == "full":  # follow-up round: delivered 'final' reviews, overridden per sentence by 'full' re-reviews
        files = sorted(glob.glob(str(OUT / "review" / "final_*.json"))) + files
    for f in files:
        check(f, fix=True)  # annotates quote_check, corrects pages
        for s in json.load(open(f)).get("statements", []):
            rev[s["line"]] = s
    return short, rev


def bib_entry(p, authors):
    def esc(x):
        return (x or "").replace("&", r"\&").replace("%", r"\%")
    a = " and ".join(authors[:30]) + (" and others" if len(authors) > 30 else "")
    f = [f"  author = {{{esc(a)}}}", f"  title = {{{{{esc(p['title'])}}}}}", f"  year = {{{p['year'] or ''}}}"]
    if p["venue"]:
        f.append(f"  journaltitle = {{{esc(p['venue'])}}}")
    if p["volume"]:
        f.append(f"  volume = {{{p['volume']}}}")
    if p["pages"]:
        f.append(f"  pages = {{{p['pages']}}}")
    if p["doi"] and not p["doi"].startswith("10.48550"):
        f.append(f"  doi = {{{p['doi']}}}")
    if p["arxiv"]:
        f.append(f"  eprint = {{{p['arxiv']}}},\n  eprinttype = {{arxiv}}")
    typ = "article" if p["venue"] and "arxiv" not in (p["venue"] or "").lower() else "online"
    return f"@{typ}{{{p['key']},\n" + ",\n".join(f) + "\n}\n"


def main():
    import shutil
    import sys
    rnd = sys.argv[1] if len(sys.argv) > 1 else "final"
    con = db()
    papers = {r["key"]: r for r in con.execute("SELECT * FROM papers")}
    thesis_keys = set(re.findall(r"@\w+\{([^,]+),", bib_keys_text()))  # thesis bib + own-papers bib
    short, rev = load(rnd)
    # ---- compare with the CURRENT tex file: where is each sentence now, and which keys does it already cite?
    from rapidfuzz import fuzz, process
    from s7_match import statements
    cur = statements()
    cur_texts = [c["text"] for c in cur]
    tex_live = "\n".join(l for l in chapter_tex().read_text().splitlines() if not l.lstrip().startswith("%"))
    cited_all = {k.strip() for grp in re.findall(r"\\cite[a-zA-Z]*\{([^}]*)\}", tex_live) for k in grp.split(",")}
    texmap = {}
    for line, s0 in short.items():
        m = process.extractOne(s0["text"], cur_texts, scorer=fuzz.ratio)
        if m and m[1] >= 80:
            c = cur[m[2]]
            texmap[line] = dict(now=c["line"], status="unchanged" if m[1] >= 99 else "edited", cites=set(c["existing_cites"]))
        else:
            texmap[line] = dict(now=None, status="not found", cites=set())
    rows, dropped = [], []
    needs, notes = {}, {}
    for line in sorted(short):
        s, r = short[line], rev.get(line)
        if not r:
            continue
        sugg = sorted(r.get("suggestions", []), key=lambda x: VERDICT_ORDER.get(x.get("verdict"), 9))
        s["text"] = re.sub(r"\{pink\}\{\s*([^}]*)\}\s*", r"[\1] ", s["text"])
        needs[line] = bool(r.get("needs_citation", True))
        notes[line] = r.get("note", "")
        if not sugg:
            rows.append(dict(line=line, section=s["section"], statement=s["text"], verdict="no citation",
                             key="", cite="", comment=r.get("note", ""), quote="", page="", pdf="", link="",
                             doi="", confidence="", in_bib="", line_now=texmap[line]["now"],
                             sentence_status=texmap[line]["status"], qual="", in_tex="", vd="no citation"))
        for g in sugg:
            p = papers.get(g["key"])
            if not p or g.get("quote_check") in ("missing", "unknown_key"):
                dropped.append((line, g.get("key"), g.get("quote_check")))
                continue
            page = g.get("page") or ""
            pdf_ok = (PDF_DIR / f"{g['key']}.pdf").exists()
            tm = texmap[line]
            if pdf_ok and g.get("quote_check") in ("exact", "partial"):  # stale marker from the time the PDF was missing
                g["comment"] = re.sub(r"^\s*PDF missing\s*[—–-]+\s*verify after download:\s*", "", g.get("comment", ""))
                g["comment"] = g["comment"][:1].upper() + g["comment"][1:]
            rows.append(dict(
                line_now=tm["now"], sentence_status=tm["status"], qual=g.get("qual", ""),
                in_tex="cited here" if g["key"] in tm["cites"] else ("cited elsewhere" if g["key"] in cited_all else ""),
                vd=g.get("verdict", "") + (f": {g['qual']}" if g.get("qual") else ""),
                line=line, section=s["section"], statement=s["text"], verdict=g.get("verdict", ""), key=g["key"],
                cite=f"\\cite{{{g['key']}}}", comment=g.get("comment", ""), quote=g.get("quote", ""), page=page,
                pdf=f"data/pdf/{g['key']}.pdf" if pdf_ok else "PDF MISSING (quote from abstract; see missing_pdfs.csv)"
                if g.get("quote_check") == "abstract" else "PDF MISSING, UNVERIFIED (see missing_pdfs.csv)",
                check=g.get("quote_check", ""), challenged=g.get("challenged", ""),
                link=f"https://doi.org/{p['doi']}" if p["doi"] else (f"https://arxiv.org/abs/{p['arxiv']}" if p["arxiv"] else ""),
                doi=p["doi"] or "", confidence=g.get("confidence", ""),
                in_bib="yes" if g["key"] in thesis_keys else "no", rec=bool(g.get("cite")),
                version=("published" if (p["pdf_source"] or "").startswith(("published", "zotero", "own", "thesis", "manual"))
                         else "arXiv" if p["pdf_source"] == "arxiv" else (p["pdf_source"] or "-")),
                ref=f"{json.loads(p['authors'] or '[]')[:1][0] if json.loads(p['authors'] or '[]') else ''} et al., "
                    f"{p['venue'] or ''} {p['volume'] or ''} {p['pages'] or ''} ({p['year']})"))
    # missing-PDF list: papers needed by the table first (with the lines that need them), then by relevance
    need = {}
    for r in rows:
        if r["key"] and not r["pdf"].startswith("data/"):
            need.setdefault(r["key"], []).append(str(r["line"]))
    miss = con.execute("SELECT key,title,year,venue,doi,arxiv FROM papers WHERE selected=1 AND coalesce(pdf_status,'')<>'ok' "
                       "ORDER BY relevance DESC").fetchall()
    miss.sort(key=lambda m: m["key"] not in need)
    legacy = CFG.get("refengine.unprefixed_missing_pdfs_chapter")  # that chapter writes out/missing_pdfs.csv
    with open(OUT / ("missing_pdfs.csv" if CH == legacy else f"{PREFIX}_missing_pdfs.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["save_as (in data/manual_inbox/)", f"needed_for_{PREFIX}_lines", "title", "year", "venue", "doi_link", "arxiv"])
        for m in miss:
            w.writerow([f"{m['key']}.pdf", " ".join(sorted(set(need.get(m["key"], [])), key=float)), m["title"], m["year"],
                        m["venue"], f"https://doi.org/{m['doi']}" if m["doi"] else "", m["arxiv"] or ""])
    OUT.mkdir(parents=True, exist_ok=True)
    def lab(r):  # line label: current line in the tex file (old line of the matching run in brackets if it moved)
        if r["line_now"] is None:
            return f"{r['line']} (old; sentence not found in current file)"
        return f"{r['line_now']}" + (f" (was {r['line']})" if r["line_now"] != r["line"] else "")

    rows.sort(key=lambda r: (r["line_now"] if r["line_now"] is not None else 1e6 + float(r["line"])))
    for r in rows:
        r["line_label"] = lab(r)
    cols = ["line", "line_now", "line_label", "sentence_status", "section", "statement", "verdict", "qual", "key", "cite",
            "in_tex", "confidence", "comment", "quote", "page", "pdf", "link", "in_bib", "check", "challenged", "rec", "version",
            "recommended", "status_in_text", "flags"]
    # markdown (VS Code: links relative to out/)
    n_here = sum(r["in_tex"] == "cited here" for r in rows)
    md = [f"# Citation suggestions for chapter {CH} — {CH_TITLE}", "",
          f"Line numbers are those of the **current** `chapters/{chapter_tex().name}` (compared on {__import__('time').strftime('%Y-%m-%d')}); "
          "`(was N)` gives the line at the time of the literature matching.", "",
          "Verdicts: **supports** · **review** (general reference) · **qualifies**, split into "
          "**caveat** (your sentence holds; the paper adds a condition or detail), "
          "**differs** (the paper reports other numbers, another regime or an alternative route; the sentence is not wrong but too general) and "
          "**check sentence** (the sentence as written is not covered by the source or is probably wrong — read before citing).", "",
          f"**Already in the text:** `cited here` = the key is already in a `\\cite` of this sentence ({n_here} rows); "
          "`cited elsewhere` = the key is cited in another sentence of this chapter. "
          "Click the PDF links in VS Code (Markdown preview or Ctrl+click).", ""]
    # ---- overview: one row per statement
    cell = lambda x: str(x).replace("|", "\\|").replace("\n", " ")
    md += ["## Overview — one row per sentence", "",
           "`recommended` = references the reviewer would cite here; ✓ = already cited in this sentence, + = still to add.", "",
           "| line | sentence | recommended | status in text | flags |", "|---|---|---|---|---|"]
    by_line = {}
    for r in rows:
        by_line.setdefault(r["line"], []).append(r)
    for line in by_line:  # rows are already in current-file order
        rs = by_line[line]
        recs = [r for r in rs if r.get("rec") and r["key"]]
        if not recs:
            recs = [r for r in rs if r["verdict"] in ("supports", "review") and r.get("confidence") == "high"][:2]
        keys = list(dict.fromkeys(r["key"] for r in recs))
        here = texmap[line]["cites"]
        cite = (", ".join(f"{'✓' if k in here else '+'} `{k}`" for k in keys) if keys else
                ("— (no citation needed)" if not needs.get(line, True) else "— (no suitable reference found; see details)"))
        todo = [k for k in keys if k not in here]
        extra = sorted(k for k in here if k not in {r["key"] for r in rs})
        if not keys:
            status = ""
        elif not todo:
            status = "all cited"
        elif len(todo) == len(keys):
            status = "none cited yet"
        else:
            status = f"{len(keys) - len(todo)} of {len(keys)} cited"
        if extra:
            status += f"; also cites {', '.join(extra)} (not reviewed)"
        flags = []
        for q, sym in (("check sentence", "⚠ check sentence"), ("differs", "differs"), ("caveat", "caveat")):
            nq = sum(r["qual"] == q for r in rs)
            if nq:
                flags.append(f"{sym} ×{nq}" if nq > 1 else sym)
        if any(not r["pdf"].startswith("data/") for r in recs):
            flags.append("PDF missing")
        if texmap[line]["status"] != "unchanged":
            flags.append("sentence " + texmap[line]["status"])
        st = rs[0]["statement"]
        md.append(f"| {rs[0]['line_label']} | {cell(st[:160] + ('…' if len(st) > 160 else ''))} | {cite} | {status} | {' · '.join(flags)} |")
        for r in rs:
            r["status_in_text"], r["flags"], r["recommended"] = status, " · ".join(flags), ", ".join(keys)
    md += ["", "# Details", ""]
    sec = None
    last_line = None
    for r in rows:
        if r["section"] != sec:
            sec = r["section"]
            md += ["", f"## {sec}", "", "| line | statement | verdict | cite | comment | quote (page) | PDF |",
                   "|---|---|---|---|---|---|---|"]
        st = r["statement"] if r["line"] != last_line else "〃"
        last_line = r["line"]
        pdf = (f"[{r['key']}.pdf](../{r['pdf']}#page={r['page'] or 1})" if r["pdf"].startswith("data/") else r["pdf"])
        md.append(f"| {r['line_label']} | {cell(st)} | {r['vd']} {('(' + r['confidence'] + ')') if r['confidence'] else ''} | "
                  f"{'**' if r.get('rec') else ''}`{r['cite']}`{'**' if r.get('rec') else ''}{(' · ' + r['in_tex']) if r['in_tex'] else ''} | {cell(r['comment'])} | "
                  f"{cell(r['quote'])} {('(p. ' + str(r['page']) + ')') if r['page'] else ''} | {pdf} ({r.get('version', '')}) |")
    (OUT / f"{PREFIX}_citations.md").write_text("\n".join(md) + "\n")
    with open(OUT / f"{PREFIX}_citations.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader(); w.writerows(rows)


    # html
    trs = []
    for r in rows:
        pdf = (f"<a href='../{r['pdf']}#page={r['page'] or 1}'>{html.escape(r['key'])}.pdf</a>"
               if r["pdf"].startswith("data/") else html.escape(r["pdf"]))
        link = f"<a href='{r['link']}'>publication</a>" if r["link"] else ""
        trs.append("<tr class='v-" + html.escape((r["qual"] or r["verdict"]).replace(" ", "_")) + "'>" + "".join(
            f"<td>{x}</td>" for x in [html.escape(r["line_label"]), html.escape(r["section"]), html.escape(r["statement"]),
                                      html.escape(r["vd"]), f"<code>{html.escape(r['cite'])}</code>" + (f"<br><b>{r['in_tex']}</b>" if r["in_tex"] else ""),
                                      html.escape(r["confidence"]), html.escape(r["comment"]),
                                      html.escape(r["quote"]) + (f" <i>(p.{r['page']})</i>" if r["page"] else ""),
                                      pdf + "<br><small>" + html.escape(r["pdf"]) + "</small>", link, r["in_bib"]]) + "</tr>")
    page = f"""<!doctype html><meta charset=utf-8><title>Chapter {CH} citations</title>
<style>body{{font:14px system-ui;margin:16px}}table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ccc;
padding:4px;vertical-align:top}}th{{background:#eee;cursor:pointer;position:sticky;top:0}}.v-contradicts{{background:#fde8e8}}
.v-qualifies,.v-caveat{{background:#fff8e1}}.v-differs{{background:#ffe9c7}}.v-check_sentence{{background:#fde2e2}}.v-review{{background:#eef4ff}}.v-no_citation{{color:#888}}</style>
<input id=q placeholder="filter..." oninput="for(const r of document.querySelectorAll('tbody tr'))r.style.display=r.innerText.toLowerCase().includes(this.value.toLowerCase())?'':'none'">
<table><thead><tr>{''.join(f'<th>{c}</th>' for c in ['line','section','statement','verdict','cite','conf.','comment','quote','PDF','link','in bib'])}</tr></thead>
<tbody>{''.join(trs)}</tbody></table>
<script>document.querySelectorAll('th').forEach((th,i)=>th.onclick=()=>{{const tb=document.querySelector('tbody');
[...tb.rows].sort((a,b)=>a.cells[i].innerText.localeCompare(b.cells[i].innerText,undefined,{{numeric:true}})).forEach(r=>tb.appendChild(r))}})</script>"""
    (OUT / f"{PREFIX}_citations.html").write_text(page)

    keys = sorted({r["key"] for r in rows if r["key"]})
    entries = []
    for k in keys:
        p = papers[k]
        e = bib_entry(p, json.loads(p["authors"] or "[]"))
        if k in thesis_keys:
            e = "% already in thesis bib\n% " + e.replace("\n", "\n% ")
        entries.append(e)
    (OUT / f"{PREFIX}_candidates.bib").write_text("\n".join(entries))
    (OUT / rnd).mkdir(exist_ok=True)
    for fn in (f"{PREFIX}_citations.md", f"{PREFIX}_citations.html", f"{PREFIX}_citations.csv", f"{PREFIX}_candidates.bib"):
        shutil.copy(OUT / fn, OUT / rnd / fn)
        if fn.endswith((".md", ".html")):  # one directory deeper: fix relative PDF links
            q = OUT / rnd / fn
            q.write_text(q.read_text().replace("../data/pdf/", "../../data/pdf/"))
    (OUT / f"dropped_{rnd}.json").write_text(json.dumps(dropped, indent=1))
    print(f"dropped {len(dropped)} suggestions with unverifiable quotes -> out/dropped_{rnd}.json")
    print(f"report [{rnd}]: {len(rows)} rows, {len(keys)} keys, {len(rev)}/{len(short)} statements reviewed")


if __name__ == "__main__":
    main()
