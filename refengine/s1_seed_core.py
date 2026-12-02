"""Stage 1a: seed the pool with the author's own publications (paths.own_bib in the config, keys kept), the thesis
bibliography (paths.bib) and all references cited in the own publications.  Re-runnable (everything is cached / deduplicated)."""
import json
import re
import sys

import bibtexparser

from lib import BIB, OWN_BIB, Http, OpenAlex, S2, db, log, norm_arxiv, norm_doi, oa_to_record, s2_to_record, upsert


def load_bib(path):
    with open(path) as f:
        parser = bibtexparser.bparser.BibTexParser(common_strings=True)
        parser.ignore_nonstandard_types = False
        return bibtexparser.load(f, parser).entries


def clean(s):
    return re.sub(r"[{}\\]", "", s or "").strip()


def resolve(oa: OpenAlex, s2: S2, doi=None, arxiv=None, title=None):
    """Return (openalex_work or None, s2_paper or None)."""
    w = None
    if doi:
        w = oa.work(f"doi:{doi}")
    if not w and arxiv:
        w = oa.work(f"doi:10.48550/arxiv.{arxiv}")
    if not w and title:
        res = oa.search(clean(title), n=5)
        from rapidfuzz import fuzz
        from lib import norm_title
        for r in res:
            if fuzz.ratio(norm_title(r.get("title")), norm_title(title)) > 90:
                w = r
                break
    p = None
    if doi:
        p = s2.paper(f"DOI:{doi}")
    if not p and arxiv:
        p = s2.paper(f"ARXIV:{arxiv}")
    return w, p


def add(con, w, p, origin, tier, key=None):
    rec = {}
    if p:
        rec.update({k: v for k, v in s2_to_record(p).items() if v})
    if w:
        r = oa_to_record(w)
        refs = r.pop("referenced_works")
        rec.update({k: v for k, v in r.items() if v or k not in rec})
    else:
        refs = []
    if not rec.get("title"):
        return None, []
    return upsert(con, rec, origin=origin, tier=tier, key=key), refs


def main():
    con, http = db(), Http(min_interval=0.12)
    oa, s2 = OpenAlex(http), S2(http)
    own = load_bib(OWN_BIB) if OWN_BIB and OWN_BIB.exists() else []
    own_ids = {}
    for e in own:
        doi, arx = norm_doi(e.get("doi")), norm_arxiv(e.get("eprint"))
        w, p = resolve(oa, s2, doi, arx, e.get("title"))
        rec_missing = not (w or p)
        if rec_missing:  # fall back to bib data
            pid = upsert(con, dict(doi=doi, arxiv=arx, title=clean(e.get("title")), year=int(e.get("year", 0)) or None,
                                   authors=[a.strip() for a in clean(e.get("author")).split(" and ")]),
                         origin=f"own:{e['ID']}", tier=0, key=e["ID"])
            refs = []
        else:
            pid, refs = add(con, w, p, f"own:{e['ID']}", 0, key=e["ID"])
        con.execute("UPDATE papers SET key=? WHERE id=? AND key<>?", (e["ID"], pid, e["ID"]))
        own_ids[e["ID"]] = (pid, refs, doi, arx)
        log(f"own {e['ID']}: openalex={'y' if w else 'n'} s2={'y' if p else 'n'} oa_refs={len(refs)}", "seed")
    con.commit()

    # references of own papers: OpenAlex referenced_works + S2 references (union, dedup)
    for k, (pid, refs, doi, arx) in own_ids.items():
        n0 = 0
        for w in oa.works_by_ids(refs):
            rid, _ = add(con, w, None, f"ref_of_own:{k}", 0)
            if rid:
                con.execute("INSERT OR IGNORE INTO edges VALUES (?,?)", (pid, rid)); n0 += 1
        ident = f"DOI:{doi}" if doi else (f"ARXIV:{arx}" if arx else None)
        n1 = 0
        if ident:
            for p in s2.references(ident):
                rec = s2_to_record(p)
                if not rec.get("title"):
                    continue
                rid = upsert(con, rec, origin=f"ref_of_own:{k}", tier=0)
                con.execute("INSERT OR IGNORE INTO edges VALUES (?,?)", (pid, rid)); n1 += 1
        con.commit()
        log(f"refs of {k}: openalex {n0}, s2 {n1}", "seed")

    # thesis references.bib
    if BIB is None or not BIB.exists():
        raise SystemExit("thesis bibliography not found: set paths.thesis and paths.bib in the citetools config")
    for e in load_bib(BIB):
        doi, arx = norm_doi(e.get("doi")), norm_arxiv(e.get("eprint") or e.get("arxiv"))
        w, p = resolve(oa, s2, doi, arx, e.get("title"))
        if w or p:
            pid, _ = add(con, w, p, "thesis_bib", 0, key=e["ID"])
        else:
            pid = upsert(con, dict(doi=doi, arxiv=arx, title=clean(e.get("title")),
                                   year=int(re.sub(r"\D", "", e.get("year", "")) or 0) or None,
                                   authors=[a.strip() for a in clean(e.get("author")).split(" and ")]),
                         origin="thesis_bib", tier=0, key=e["ID"])
            log(f"bib {e['ID']}: unresolved", "seed")
        con.execute("INSERT OR IGNORE INTO kv VALUES (?,?)", (f"bibkey:{pid}", e["ID"]))
        is_own = con.execute("SELECT 1 FROM origins WHERE paper_id=? AND origin LIKE 'own:%'", (pid,)).fetchone()
        if not is_own and not con.execute("SELECT 1 FROM papers WHERE key=? AND id<>?", (e["ID"], pid)).fetchone():
            con.execute("UPDATE papers SET key=? WHERE id=?", (e["ID"], pid))  # reuse thesis key
    con.commit()
    n = con.execute("SELECT count(*) FROM papers").fetchone()[0]
    log(f"seed core done: {n} papers", "seed")


if __name__ == "__main__":
    main()
