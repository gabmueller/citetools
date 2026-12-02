"""Build BibTeX entries for every reference listed in the chapter tables and (optionally) append the new ones to
the thesis bibliography.

- keys: all keys in out/ch<N>_citations.csv for the given chapters
- skipped: keys (or DOIs) already in the thesis bib (paths.bib) or the own-papers bib (paths.own_bib)
- source: publisher record via DOI content negotiation (doi.org, application/x-bibtex), cached in data/cache/bibtex/;
  arXiv-only papers: @misc with eprint (authors/title from the arXiv API); fallback: pool metadata (marked in a comment)
usage: uv run python s9c_bib.py 2 3            -> out/thesis_bib_additions.bib (+ report)
       uv run python s9c_bib.py --keys=K1,K2 --label=ch1 [--append] -> out/thesis_bib_additions_ch1.bib
       uv run python s9c_bib.py 2 3 --append   -> additionally append to the thesis bib (paths.bib)
"""
import csv
import html
import json
import re
import sys
import time
import xml.etree.ElementTree as ET

import bibtexparser
import httpx
from bibtexparser.bparser import BibTexParser
from bibtexparser.bwriter import BibTexWriter

from lib import BIB, CFG, DATA, OUT, UA, bib_keys_text, db, norm_doi

CACHE = DATA / "cache" / "bibtex"
# Per-paper corrections (user data: JSON file paths.bib_fixes, default <data>/bib_fixes.json, see
# examples/bib_fixes.example.json; and/or a [bib_fixes] table with the same sections in the config):
#   title_fix  {doi: title}            titles whose formulas are garbled in the publisher export
#   theses     {key: [school, year]}   PhD theses whose repository record comes back as @article / with a wrong school
#   pages_fix  {key: pages}
#   manual     {key: {ENTRYTYPE, author, title, ...}}  records that are not journal articles with a DOI
#   field_fix  {key: {field: value}}   fields overridden after all other steps (e.g. year/edition of a book)
_fx = CFG.path(CFG.get("paths.bib_fixes")) or DATA / "bib_fixes.json"
FIXES = json.loads(_fx.read_text()) if _fx.exists() else {}
for _sec, _v in (CFG.get("bib_fixes") or {}).items():
    FIXES.setdefault(_sec, {}).update(_v)
TITLE_FIX = FIXES.get("title_fix", {})
THESES = {k: tuple(v) for k, v in FIXES.get("theses", {}).items()}
PAGES_FIX = FIXES.get("pages_fix", {})
MANUAL = FIXES.get("manual", {})
FIELD_FIX = FIXES.get("field_fix", {})
ORDER = ["author", "title", "journal", "booktitle", "editor", "series", "school", "volume", "number", "issue", "pages", "edition",
         "year", "month", "publisher", "address", "isbn", "issn", "eprint", "archiveprefix", "primaryclass", "doi", "url", "note"]


def clean_text(s: str) -> str:
    s = html.unescape(s or "")
    s = re.sub(r"<mml:math[^>]*>.*?</mml:math>", lambda m: re.sub(r"<[^>]+>", "", m.group(0)), s, flags=re.S)
    s = re.sub(r"</?(i|b|sub|sup|scp|em|strong|span|inline-formula|tex-math)[^>]*>", "", s)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", s).strip()


def fetch_crossref(client, doi):
    f = CACHE / (re.sub(r"[^a-z0-9]+", "_", doi.lower()) + ".bib")
    if f.exists():
        return f.read_text() or None
    for attempt in range(3):
        try:
            r = client.get(f"https://doi.org/{doi}", headers={"Accept": "application/x-bibtex; charset=utf-8"})
            if r.status_code == 200 and r.text.lstrip().startswith("@"):
                f.write_text(r.text)
                return r.text
            if r.status_code in (404, 406):
                break
        except httpx.HTTPError:
            pass
        time.sleep(2 * (attempt + 1))
    f.write_text("")
    return None


def fetch_arxiv(client, ax):
    f = CACHE / ("arxiv_" + re.sub(r"[^a-z0-9.]+", "_", ax.lower()) + ".json")
    if f.exists():
        return json.loads(f.read_text() or "null")
    out = None
    try:
        r = client.get("https://export.arxiv.org/api/query", params={"id_list": ax})
        ns = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
        e = ET.fromstring(r.text).find("a:entry", ns)
        if e is not None and e.findtext("a:title", "", ns):
            pc = e.find("x:primary_category", ns)
            out = dict(title=" ".join(e.findtext("a:title", "", ns).split()),
                       authors=[a.findtext("a:name", "", ns) for a in e.findall("a:author", ns)],
                       year=e.findtext("a:published", "", ns)[:4], primary=pc.get("term") if pc is not None else "")
    except Exception:  # noqa: BLE001
        pass
    f.write_text(json.dumps(out))
    time.sleep(3)
    return out


def last_first(name: str) -> str:
    name = name.strip()
    if "," in name or " " not in name:
        return name
    parts = name.split()
    i = len(parts) - 1
    while i > 0 and parts[i - 1].lower() in {"van", "von", "de", "der", "den", "di", "da", "le", "la", "du", "dos", "del"}:
        i -= 1
    return f"{' '.join(parts[i:])}, {' '.join(parts[:i])}"


def main():
    chapters = [a for a in sys.argv[1:] if a.isdigit()]
    append = "--append" in sys.argv
    # --keys=K1,K2 (with --label=chN): build entries for these pool keys instead of a chapter table
    key_arg = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--keys=")), None)
    label = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--label=")), None)
    CACHE.mkdir(parents=True, exist_ok=True)
    con = db()
    keys, used_in = [], {}
    if key_arg:
        keys = [k for k in key_arg.split(",") if k]
        used_in = {k: {label or "manual"} for k in keys}
        chapters = [label or "manual"]
    for ch in ([] if key_arg else chapters):
        for r in csv.DictReader(open(OUT / f"ch{ch}_citations.csv")):
            if r["key"]:
                used_in.setdefault(r["key"], set()).add(ch)
                if r["key"] not in keys:
                    keys.append(r["key"])
    bibtxt = BIB.read_text()
    have_keys = set(re.findall(r"@\w+\{([^,\s]+),", bib_keys_text()))  # thesis bib + own-papers bib
    have_dois = {norm_doi(d) for d in re.findall(r"doi\s*=\s*[{\"]([^}\"]+)", bibtxt, flags=re.I)}
    client = httpx.Client(timeout=40, follow_redirects=True, headers={"User-Agent": UA})
    writer = BibTexWriter()
    writer.indent = "  "
    writer.display_order = ORDER
    entries, report = [], []
    for key in sorted(keys):
        if key in have_keys:
            continue
        p = con.execute("SELECT * FROM papers WHERE key=?", (key,)).fetchone()
        doi = norm_doi(p["doi"]) if p["doi"] else None
        if doi and doi in have_dois:
            report.append(f"{key}: DOI already in references.bib under another key -> skipped, check manually")
            continue
        entry, src = None, None
        if key in MANUAL:
            entry, src = dict(MANUAL[key], ID=key), "doi.org; title page of the PDF (thesis)"
        elif doi and not doi.startswith("10.48550"):
            raw = fetch_crossref(client, doi)
            if raw:
                try:
                    raw = re.sub(r"\bmonth\s*=\s*([A-Za-z]+)", r"month={\1}", raw)
                    parser = BibTexParser(common_strings=True)
                    parser.ignore_nonstandard_types = False
                    e = bibtexparser.loads(raw, parser).entries[0]
                    e = {k.lower(): v for k, v in e.items()}
                    e["ID"], e["ENTRYTYPE"] = key, e.get("entrytype", e.get("ENTRYTYPE", "article")).lower()
                    e.pop("entrytype", None), e.pop("id", None), e.pop("abstract", None)
                    for fld in ("title", "journal", "booktitle", "publisher"):
                        if fld in e:
                            e[fld] = clean_text(e[fld])
                    if "pages" in e:
                        e["pages"] = re.sub(r"\s*[–—]\s*", "--", e["pages"])
                    if "url" in e:
                        e["url"] = e["url"].replace("http://dx.doi.org/", "https://doi.org/")
                    e["doi"] = e.get("doi", doi)
                    for fld in ("month", "keywords", "copyright", "language"):
                        e.pop(fld, None)
                    if key in THESES:
                        e["ENTRYTYPE"], e["school"], e["year"] = "phdthesis", THESES[key][0], THESES[key][1]
                        e.pop("publisher", None), e.pop("journal", None)
                    if e["ENTRYTYPE"] == "article":
                        e.pop("publisher", None)  # not a biblatex field for articles
                    if key in PAGES_FIX:
                        e["pages"] = PAGES_FIX[key]
                    if doi in TITLE_FIX:
                        e["title"] = TITLE_FIX[doi]
                    if not e.get("pages") and p["pages"]:
                        e["pages"] = str(p["pages"])
                    if p["arxiv"]:
                        e["eprint"], e["archiveprefix"] = p["arxiv"], "arXiv"
                    e.update(FIELD_FIX.get(key, {}))
                    if not e.get("author") and not e.get("editor"):
                        raise ValueError("no author")
                    entry, src = e, "doi.org"
                except Exception:  # noqa: BLE001
                    entry = None
        if entry is None and p["arxiv"]:
            ax = fetch_arxiv(client, p["arxiv"])
            if ax:
                entry = dict(ID=key, ENTRYTYPE="misc", author=" and ".join(last_first(a) for a in ax["authors"]),
                             title=clean_text(ax["title"]), year=str(p["year"] or ax["year"]), eprint=p["arxiv"],
                             archiveprefix="arXiv", primaryclass=ax["primary"],
                             doi=f"10.48550/arXiv.{p['arxiv']}", url=f"https://arxiv.org/abs/{p['arxiv']}")
                src = "arXiv API"
        if entry is None:  # fallback: pool metadata
            authors = [a for a in json.loads(p["authors"] or "[]") if a and a.lower() != "anonymous"]
            entry = dict(ID=key, ENTRYTYPE="article" if p["venue"] else "misc",
                         author=" and ".join(last_first(a) for a in authors), title=clean_text(p["title"]),
                         year=str(p["year"] or ""))
            for fld, col in (("journal", "venue"), ("volume", "volume"), ("pages", "pages")):
                if p[col]:
                    entry[fld] = clean_text(str(p[col]))
            if doi:
                entry["doi"], entry["url"] = doi, f"https://doi.org/{doi}"
            src = "POOL METADATA (check by hand)"
        entry = {k: v for k, v in entry.items() if v not in (None, "")}
        entries.append(entry)
        report.append(f"{key}: {src}; chapters {','.join(sorted(used_in[key]))}" + ("" if entry.get("author") or entry.get("editor") else "  !! NO AUTHOR"))
    dbib = bibtexparser.bibdatabase.BibDatabase()
    dbib.entries = entries
    writer.order_entries_by = ("ID",)
    body = writer.write(dbib)
    head = ("% ============================================================\n"
            f"%  Added {time.strftime('%Y-%m-%d')}: references proposed for chapters {' and '.join(chapters)} by the reference engine\n"
            "%  (refengine). Records from doi.org (publisher metadata) or the arXiv API;\n"
            "%  keys equal the PDF file names in refengine data/pdf/<key>.pdf.\n"
            "% ============================================================\n\n")
    suffix = f"_{label}" if key_arg and label else ""
    (OUT / f"thesis_bib_additions{suffix}.bib").write_text(head + body)
    (OUT / f"thesis_bib_additions{suffix}_report.txt").write_text("\n".join(report) + "\n")
    print(f"{len(keys)} keys in tables; {len([k for k in keys if k in have_keys])} already in thesis bib files; "
          f"{len(entries)} new entries -> out/thesis_bib_additions{('_' + label) if key_arg and label else ''}.bib")
    for line in report:
        if "doi.org;" not in line:
            print("  ", line)
    if append:
        ref = BIB
        ref.write_text(ref.read_text().rstrip("\n") + "\n\n" + head + body)
        print("appended to", ref)


if __name__ == "__main__":
    main()
