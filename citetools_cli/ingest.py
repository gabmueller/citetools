"""Add the user's dropped PDFs to the pool (run as a subprocess with CITETOOLS_CONFIG set; reads the config at import).

  python -m citetools_cli.ingest --papers DIR --manifest FILE [--offline]

Each new PDF (by content hash) is identified (pdfid.identify), resolved via OpenAlex (DOI, arXiv id, title), upserted as
a seed (tier 0, origin "dropped", selected) and copied to <refengine data>/pdf/<key>.pdf with pdf_status 'ok', so the
download stage never fetches it again. Unresolvable PDFs get a key from the file name. The manifest (JSON) records
file -> key, how it was identified, and OpenAlex keywords / field for the topic generator. Prints the manifest as JSON.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

from citetools_cli import REFENGINE
from citetools_cli.pdfid import identify, key_from_filename, resolve

sys.path.insert(0, str(REFENGINE))
import lib  # noqa: E402  (refengine library; reads the config named by CITETOOLS_CONFIG)


def sha1(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def extras(http, openalex_id: str) -> dict:
    """OpenAlex keywords, concepts, topics and field of one work (for the topic generator)."""
    p = {"select": "id,keywords,concepts,topics,primary_topic"}
    if lib.OPENALEX_KEY:
        p["api_key"] = lib.OPENALEX_KEY
    elif lib.CONTACT:
        p["mailto"] = lib.CONTACT
    st, js = http.get_json(f"{lib.OpenAlex.base}/works/{openalex_id}", p)
    if st != 200 or not js:
        return {}
    kws = [k.get("display_name") for k in (js.get("keywords") or []) if k.get("display_name")]
    if not kws:  # concepts only as a fallback: broader and often single words
        kws = [c.get("display_name") for c in (js.get("concepts") or []) if c.get("level", 0) >= 2 and c.get("score", 0) >= 0.3]
    field = (((js.get("primary_topic") or {}).get("field") or {}).get("display_name")) or ""
    return {"keywords": list(dict.fromkeys(kws)), "field": field}


def ingest(papers: Path, manifest_path: Path, oa=None, http=None, offline: bool = False) -> dict:
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {"papers": {}}
    entries = manifest.setdefault("papers", {})
    con = lib.db()
    lib.PDF_DIR.mkdir(parents=True, exist_ok=True)
    if not offline and oa is None:
        http = lib.Http(min_interval=0.12)
        oa = lib.OpenAlex(http)
    files = sorted(p for p in papers.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf") if papers.is_dir() else []
    taken = {r[0] for r in con.execute("SELECT key FROM papers")}
    hashes = {f: sha1(f) for f in files}
    for f in files:
        h = hashes[f]
        e = entries.get(h)
        if e and e.get("key") and (e.get("status") == "resolved" or offline):
            if not (lib.PDF_DIR / f"{e['key']}.pdf").exists():
                shutil.copy2(f, lib.PDF_DIR / f"{e['key']}.pdf")
            e["file"] = str(f.relative_to(papers))
            continue
        info = identify(f)
        w, via = (None, None) if offline or info.get("error") else resolve(info, oa)
        rec = None
        if w:
            rec = lib.oa_to_record(w)
            rec.pop("referenced_works", None)
            if info.get("arxiv") and not rec.get("arxiv"):
                rec["arxiv"] = info["arxiv"]
        old_key = (e or {}).get("key")
        if rec:
            pid = lib.upsert(con, rec, origin="dropped", tier=0)
            status = "resolved"
        else:
            row = con.execute("SELECT id FROM papers WHERE key=?", (old_key,)).fetchone() if old_key else None
            if row:
                pid = row[0]
            else:
                key = key_from_filename(f.stem, taken)
                pid = lib.upsert(con, dict(title=info.get("title") or f.stem, doi=info.get("doi"), arxiv=info.get("arxiv"),
                                           authors=[]), origin="dropped", tier=0, key=key)
            status = "unresolved"
        con.execute("INSERT OR IGNORE INTO origins VALUES (?, 'dropped')", (pid,))
        row = con.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
        key = row["key"]
        taken.add(key)
        shutil.copy2(f, lib.PDF_DIR / f"{key}.pdf")
        con.execute("UPDATE papers SET selected=1, pdf_status='ok', pdf_source='dropped' WHERE id=?", (pid,))
        con.commit()
        ex = extras(http, row["openalex"]) if (rec and http is not None and row["openalex"]) else {}
        if old_key and old_key != key:
            (lib.PDF_DIR / f"{old_key}.pdf").unlink(missing_ok=True)
        entries[h] = dict(file=str(f.relative_to(papers)), key=key, status=status, via=via,
                          doi=row["doi"], arxiv=row["arxiv"], openalex=row["openalex"], title=row["title"],
                          year=row["year"], authors=json.loads(row["authors"] or "[]")[:3],
                          abstract=(row["abstract"] or "")[:3000], keywords=ex.get("keywords", []), field=ex.get("field", ""),
                          pdf_title=info.get("title") or "", error=info.get("error"))
        lib.log(f"dropped PDF {f.name} -> {key} ({status}{', via ' + via if via else ''})", "seed")
    present = set(hashes.values())
    for h in list(entries):  # PDFs the user removed again: forget them in the manifest (the pool keeps the paper)
        if h not in present:
            entries.pop(h)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=1, ensure_ascii=False))
    return manifest


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--papers", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--offline", action="store_true")
    a = ap.parse_args(argv)
    m = ingest(Path(a.papers), Path(a.manifest), offline=a.offline)
    print(json.dumps(m, ensure_ascii=False))


if __name__ == "__main__":
    main()
