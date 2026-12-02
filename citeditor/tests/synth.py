"""Synthetic refengine data for the citeditor tests: a tiny paper pool, text index, PDF and refengine outputs.

Everything here is invented (keys, authors, titles, DOIs under the unassigned prefix 10.0000). `build(dst, thesis)`
writes dst/data (refpool.sqlite, text.sqlite, pdf/) and dst/out (ch{N}_citations.csv, review/, shortlist/, *.bib),
derived from the fixture chapters so that statements match the sentences of the synthetic thesis.

As a script it builds a complete standalone workspace (used by the VS Code extension tests in vscode/test/):

    uv run python citeditor/tests/synth.py workspace DST

DST/ gets a copy of the synthetic thesis (chapters/, main.tex, *.bib), refengine/data + refengine/out, an empty db/
and DST/citetools.toml pointing at all of it (relative paths).
"""
from __future__ import annotations

import csv
import json
import shutil
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # citeditor/ (also when run as a script)
from citeditor.segment import segment     # noqa: E402  (pure module: no config, no store)

FIXTURE_THESIS = Path(__file__).resolve().parent / "fixtures" / "thesis"

CHAPTERS = {1: "01_introduction.tex", 2: "02.tex", 3: "03.tex", 5: "05_conclusion.tex"}
REVIEWED = (1, 2, 3)                      # chapters with a review round and an engine shortlist

# key, authors, title, year, venue, doi, is_review, has_pdf
PAPERS = [
    ("Hollis2001", ["Arno Hollis", "Lotte Vey"], "Suspended crystal bridges for thermal measurements", 2001,
     "Synthetic Journal of Heat", "10.0000/synth.2001.1", 0, 1),
    ("Okafor2002", ["Nneka Okafor"], "Heat flow in suspended membranes at low temperature", 2002,
     "Synthetic Physics A", "10.0000/synth.2002.1", 0, 1),
    ("Imbert2005", ["Claire Imbert", "Ken Sato"], "Electrical heater lines on suspended flakes", 2005,
     "Synthetic Review of Instruments", "10.0000/synth.2005.1", 0, 0),
    ("Ivers2007", ["Hal Ivers", "Mira Quent"], "Thermal transport in layered crystals: a review", 2007,
     "Synthetic Reviews of Physics", "10.0000/synth.2007.1", 1, 0),
    ("Gorski2009", ["Jan Górski"], "Size effects in membrane heat transport", 2009, "Synthetic Physics A",
     "10.0000/synth.2009.1", 0, 0),
    ("Paloma2011", ["Ines Paloma"], "Dilution refrigerators for membrane samples", 2011, "Synthetic Instruments Book",
     "10.0000/synth.2011.1", 0, 0),
    ("Zeleny2011", ["Viktor Zelený", "Ana Ruiz"], "Matter-strain couplings in layered crystals", 2011,
     "Synthetic Physics D", "10.0000/synth.zel.2", 0, 0),
    ("Kettering2012", ["Paul Kettering"], "Strain and acoustic branches of suspended membranes", 2012,
     "Synthetic Physics B", "10.0000/synth.2012.1", 0, 0),
    ("Castellan2013", ["Ida Castellan", "Pavel Moreau"], "Phonon confinement in thin layered crystals", 2013,
     "Synthetic Journal of Heat", "10.0000/synth.2013.1", 0, 0),
    ("Jaromir2014", ["Jaromir Novak"], "Interlayer coupling and flexural modes", 2014, "Synthetic Physics B",
     "10.0000/synth.2014.1", 0, 0),
    ("Lindqvist2015", ["Saga Lindqvist"], "Magnetic cryostats for membrane samples", 2015,
     "Synthetic Review of Instruments", "10.0000/synth.2015.1", 0, 0),
    ("Brandt2016", ["Mila Brandt", "Dayo Okoro"], "Vapour deposition of large single-crystal films", 2016,
     "Synthetic Materials Letters", "10.0000/synth.2016.1", 0, 0),
    ("Dunmore2017", ["Ruth Dunmore"], "Grain boundaries and phonon scattering in grown films", 2017,
     "Synthetic Materials Letters", "10.0000/synth.2017.1", 0, 0),
    ("Quarles2018", ["Ben Quarles", "Ada Lin"], "Polymer residues as parallel heat channels", 2018,
     "Synthetic Journal of Heat", "10.0000/synth.2018.1", 0, 0),
    ("Halvorsen2019", ["Tor Halvorsen", "Rhea Banerji"], "Room-temperature conductivity of suspended monolayers",
     2019, "Synthetic Journal of Heat", "10.0000/synth.2019.1", 0, 0),
    ("Lomax2019", ["Iris Lomax"], "Raman calibration of strain in membranes", 2019, "Synthetic Optics Letters",
     "10.0000/synth.2019.2", 0, 1),
    ("Abara2020", ["Chidi Abara"], "Intrinsic disorder of grown two-dimensional films", 2020,
     "Synthetic Physics B", "10.0000/synth.2020.1", 0, 0),
    ("Feyza2021", ["Feyza Demir"], "Piezo frames for dynamic strain", 2021, "Synthetic Review of Instruments",
     "10.0000/synth.2021.1", 0, 0),
    ("Hansdottir2022", ["Edda Hansdottir"], "Thermal transport in heterostructures", 2022, "Synthetic Physics B",
     "10.0000/synth.2022.1", 0, 0),
    ("DeValmont2024", ["Lena d'Aubrac de Valmont", "Odile Des Prés", "Bruno Marchetti"],
     "Phonon transport at arbitrary orientations and strain rates", 2024, "Synthetic Communications",
     "10.0000/synth.2024.1", 0, 0),
    ("OwnA2023", ["Test Author", "Una Coworker"], "A cryostat model for automated tuning", 2023,
     "Synthetic Review of Instruments", "10.0000/synth.own.1", 0, 0),
    ("OwnB2024", ["Test Author", "Duo Coworker"], "Strain-dependent conductance of bilayer membranes", 2024,
     "Synthetic Journal of Heat", "10.0000/synth.own.2", 0, 0),
    ("OwnC2025", ["Test Author"], "Bayesian optimisation of a thermal measurement sequence", 2025,
     "Synthetic Machine Learning", "10.0000/synth.own.3", 0, 0),
]
# papers used as filler for generated review / engine rows (never the ones tests look up by key)
FILLER = ["Quarles2018", "Abara2020", "Castellan2013", "Dunmore2017", "Feyza2021", "Gorski2009", "Hansdottir2022",
          "Imbert2005", "Jaromir2014", "Kettering2012", "Lomax2019", "Halvorsen2019", "Okafor2002"]

POOL_SCHEMA = """
CREATE TABLE papers (
  id INTEGER PRIMARY KEY, key TEXT UNIQUE, doi TEXT, arxiv TEXT, openalex TEXT, s2 TEXT,
  title TEXT, norm_title TEXT, year INTEGER, authors TEXT, venue TEXT, volume TEXT, pages TEXT,
  type TEXT, is_review INTEGER DEFAULT 0, abstract TEXT, cited_by_count INTEGER, n_refs INTEGER, oa_pdf_url TEXT,
  tier INTEGER, relevance REAL, selected INTEGER DEFAULT 0, pdf_status TEXT, pdf_source TEXT,
  refs_done INTEGER DEFAULT 0, cites_done INTEGER DEFAULT 0, added TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE origins (paper_id INTEGER, origin TEXT, PRIMARY KEY (paper_id, origin));
CREATE TABLE edges (citing INTEGER, cited INTEGER, PRIMARY KEY (citing, cited));
CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT);
"""
TEXT_SCHEMA = """
CREATE TABLE sentences (id INTEGER PRIMARY KEY, paper_id INTEGER, idx INTEGER, page INTEGER, section TEXT, text TEXT,
  has_cite INTEGER, cand INTEGER, cue INTEGER);
CREATE TABLE claims_done (paper_id INTEGER PRIMARY KEY, paper_kind TEXT, n_claims INTEGER, status TEXT, model TEXT,
  seconds REAL);
CREATE TABLE units (id INTEGER PRIMARY KEY, kind TEXT, paper_id INTEGER, text TEXT, page INTEGER, ref_id INTEGER);
CREATE VIRTUAL TABLE units_fts USING fts5(text, tokenize='porter unicode61');
CREATE TABLE vec (unit_id INTEGER PRIMARY KEY, v BLOB);
"""


def passages(title: str) -> list[str]:
    t = title.rstrip(".")
    return [f"We report {t.lower()} measured on suspended graphene bridges.",
            f"The thermal conductivity of the suspended graphene samples was obtained with a heater and a sensor line.",
            f"Our results on {t.lower()} agree with a simple phonon model.",
            "The samples were cooled in dilution refrigerators before each conductance measurement."]


def tiny_pdf(path: Path, text: str, pages: list[str] | None = None):
    """A PDF with `text` as heading on page 1 and pages[i] as body text of page i+1 (the passages' pages)."""
    import pymupdf as fitz
    d = fitz.open()
    for i, body in enumerate(pages or [""]):
        pg = d.new_page()
        if i == 0:
            pg.insert_text((72, 72), text)
        if body:
            pg.insert_textbox(fitz.Rect(72, 100, 523, 400), body, fontsize=11)
    d.save(path)
    d.close()


def build_pool(data: Path):
    data.mkdir(parents=True, exist_ok=True)
    (data / "pdf").mkdir(exist_ok=True)
    (data / "cache" / "bibtex").mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(data / "refpool.sqlite")
    con.executescript(POOL_SCHEMA)
    t = sqlite3.connect(data / "text.sqlite")
    t.executescript(TEXT_SCHEMA)
    uid = sid = 0
    for i, (key, authors, title, year, venue, doi, rev, pdf) in enumerate(PAPERS, start=1):
        con.execute("INSERT INTO papers (id, key, doi, title, norm_title, year, authors, venue, type, is_review, "
                    "abstract, selected, pdf_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,1,?)",
                    (i, key, doi, title, title.lower(), year, json.dumps(authors, ensure_ascii=False), venue,
                     "review" if rev else "article", rev, f"Abstract of {title.lower()}.", "ok" if pdf else "manual"))
        t.execute("INSERT INTO claims_done VALUES (?,?,?,?,?,?)",
                  (i, "review" if rev else "original_experiment", 3, "ok", "synthetic", 0.0))
        for j, txt in enumerate(passages(title)):
            uid += 1
            sid += 1
            t.execute("INSERT INTO sentences VALUES (?,?,?,?,?,?,0,1,1)", (sid, i, j, j + 1, "results", txt))
            t.execute("INSERT INTO units VALUES (?,?,?,?,?,?)", (uid, "sent", i, txt, j + 1, sid))
            t.execute("INSERT INTO units_fts (rowid, text) VALUES (?,?)", (uid, txt))
        if pdf:
            tiny_pdf(data / "pdf" / f"{key}.pdf", f"{title} - synthetic test PDF", passages(title))
    con.commit()
    t.commit()
    con.close()
    t.close()


def statements(tex: str) -> list[dict]:
    """Statements like refengine s7_match: one per sentence unit, line.01/.02 when a line has several."""
    us = [u for u in segment(tex) if u.kind in ("sentence", "item") and len(u.plain.split()) >= 4]
    per_line: dict[int, int] = {}
    for u in us:
        per_line[u.line] = per_line.get(u.line, 0) + 1
    seen: dict[int, int] = {}
    out, prev = [], ""
    for u in us:
        seen[u.line] = seen.get(u.line, 0) + 1
        line = u.line if per_line[u.line] == 1 else round(u.line + seen[u.line] / 100, 2)
        out.append(dict(line=line, text=u.plain, context=prev, existing_cites=list(u.cites)))
        prev = u.plain
    return out


def build_out(out: Path, thesis: Path):
    (out / "review").mkdir(parents=True, exist_ok=True)
    (out / "shortlist").mkdir(parents=True, exist_ok=True)
    pool = {p[0]: p for p in PAPERS}
    cols = ["line", "line_now", "statement", "verdict", "qual", "key", "confidence", "comment", "quote", "page", "check",
            "challenged", "rec", "version", "flags"]
    for n in REVIEWED:
        sts = statements((thesis / "chapters" / CHAPTERS[n]).read_text())
        rows, short, review = [], [], []
        for i, s in enumerate(sts):
            fill = [FILLER[(i * 3 + k + n) % len(FILLER)] for k in range(7)]
            fill = [k for k in dict.fromkeys(fill) if k not in s["existing_cites"]]

            def row(key, verdict="supports", rec=True, qual=""):
                p = pool.get(key)
                return dict(line=s["line"], line_now=s["line"], statement=s["text"], verdict=verdict, qual=qual, key=key,
                            confidence="medium", comment=f"Synthetic review comment for {key}.",
                            quote=passages(p[2])[0] if p else "", page=1, check="exact", challenged="",
                            rec=str(rec), version="published", flags="")
            if i % 6 == 5:
                rows.append(dict(row(""), key="", verdict="", comment="no citation needed"))
            else:
                rows += [row(k) for k in s["existing_cites"] if k in pool]
                rows.append(row(fill[0], rec=False))
                rows.append(row(fill[1], verdict="review" if i % 2 else "supports", rec=False))
                rows += [row(k, rec=False) for k in fill[2:4]]
            if "Halvorsen2019" in s["existing_cites"]:
                rows.append(row("Halvorsen2019", verdict="qualifies", rec=False, qual="differs"))
            note = "Typo: phonon Hall~ should read phonon Hall effect." if "phonon Hall" in s["text"] else \
                f"Synthetic note {i}."
            review.append(dict(line=s["line"], needs_citation=i % 6 != 5, note=note, suggestions=[]))
            cands = []
            for k in fill[4:7]:
                p = pool[k]
                cands.append(dict(key=k, title=p[2], year=p[3], venue=p[4], doi=p[5], arxiv=None, is_review=bool(p[6]),
                                  paper_kind="original_experiment", has_pdf=bool(p[7]), p_support=0.7, p_contradict=0.1,
                                  p_review_fit=None, passages=[dict(unit_kind="sent", text=passages(p[2])[1],
                                                                    quote=passages(p[2])[1], page=2, p_support=0.7)]))
            short.append(dict(s, candidates=cands, n_retrieved=len(cands)))
        with open(out / f"ch{n}_citations.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(rows)
        (out / "shortlist" / f"ch{n}.json").write_text(json.dumps(short, indent=1, ensure_ascii=False))
        (out / "review" / f"ch{n}final_g01.json").write_text(json.dumps({"statements": review}, indent=1))
    # publisher-style entries (refengine s9c_bib.py / s9_report.py outputs); own papers come commented out
    (out / "thesis_bib_additions.bib").write_text(
        "% synthetic s9c_bib output\n\n@article{Quarles2018,\n  author = {Quarles, Ben and Lin, Ada},\n"
        "  title = {Polymer residues as parallel heat channels},\n  journal = {Synthetic Journal of Heat},\n"
        "  year = {2018},\n  doi = {10.0000/synth.2018.1}\n}\n")
    (out / "ch3_candidates.bib").write_text(
        "% already in thesis bib\n% @article{OwnB2024,\n%   title = {Strain-dependent conductance of bilayer membranes},\n"
        "% }\n\n@article{Kettering2012,\n  author = {Kettering, Paul},\n"
        "  title = {Strain and acoustic branches of suspended membranes},\n  journaltitle = {Synthetic Physics B},\n"
        "  year = {2012}\n}\n")


def build(dst: Path, thesis: Path) -> tuple[Path, Path]:
    data, out = dst / "refengine_data", dst / "refengine_out"
    build_pool(data)
    build_out(out, thesis)
    return data, out


CHAPTER_TITLES = {1: "Introduction", 2: "Measurement Methods", 3: "Layered Crystal Preparation",
                  5: "Conclusion and Outlook"}


def config_toml(thesis: str, refengine_data: str, refengine_out: str, citeditor_data: str) -> str:
    """citetools.toml for the synthetic thesis (paths as given: absolute, or relative to the config file)."""
    chapters = "\n".join(f'{n} = {{ file = "{f}", title = "{CHAPTER_TITLES[n]}" }}' for n, f in CHAPTERS.items())
    return f"""# synthetic citetools config (citeditor/tests/synth.py)
[paths]
thesis = "{thesis}"
own_bib = "own_papers.bib"
refengine_data = "{refengine_data}"
refengine_out = "{refengine_out}"
citeditor_data = "{citeditor_data}"
env_files = []

[thesis]
field = "physics"

[chapters]
{chapters}

[citeditor]
engine_chapters = [1, 2, 3]
"""


# a 02.tex sentence the review says needs no citation; in the workspace its engine candidates are dropped, so its
# only suggestion is one idea
SINGLE_CH2 = "The calibration is repeated after every cooldown to catch drifts of the sensor."
# reference ideas for 02.tex, only in the standalone workspace (the VS Code tests need span suggestions, a sentence
# with two spans, spans with two cards and a sentence whose only suggestion is already cited); (sentence start, span, key, verdict)
WORKSPACE_IDEAS_CH2 = [
    ("A heater line on one side of the bridge injects a known power into the sample.", "heater line", "Imbert2005",
     "supports"),
    ("A heater line on one side of the bridge injects a known power into the sample.", "known power", "Kettering2012",
     "background"),
    ("A sensor line on the other side records the temperature rise with a resistive thermometer.", "temperature rise",
     "Okafor2002", "supports"),
    ("A sensor line on the other side records the temperature rise with a resistive thermometer.", "temperature rise",
     "Gorski2009", "background"),
    ("The second harmonic of the sensor voltage gives the temperature oscillation of the line.", "second harmonic",
     "Hollis2001", "supports"),
    ("Noise in the thermometer limits the smallest detectable temperature difference.", "Noise in the thermometer",
     "Paloma2011", "background"),
    ("Noise in the thermometer limits the smallest detectable temperature difference.", "Noise in the thermometer",
     "Zeleny2011", "supports"),
    ("The fit uses at least four bridge lengths per sample~\\cite{Feyza2021}.", None, "Feyza2021", "supports"),
    (SINGLE_CH2, None, "Lindqvist2015", "background"),
]


def ideas_ch2() -> dict:
    pool = {p[0]: p for p in PAPERS}
    items = []
    for sent, span, key, verdict in WORKSPACE_IDEAS_CH2:
        p = pool[key]
        items.append(dict(sentence_tex=sent, span=span, role="synthetic idea", refs=[dict(
            key=key, title=p[2], authors=", ".join(p[1]), year=p[3], doi=p[5], in_pool=True, verdict=verdict,
            confidence="medium", reasoning=f"Synthetic idea for {key}.", quote=passages(p[2])[1], page=2,
            quote_check="exact", source="memory")]))
    return {"chapter": 2, "file": "02.tex", "generated": "2026-01-01", "method": "synth.py workspace", "items": items}


def workspace(dst: Path) -> Path:
    """dst/{chapters/, main.tex, *.bib, refengine/data, refengine/out, db/ideas/ch2.json, citetools.toml}; returns the
    config."""
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copytree(FIXTURE_THESIS / "chapters", dst / "chapters")
    for f in [FIXTURE_THESIS / "main.tex", *FIXTURE_THESIS.glob("*.bib")]:
        shutil.copy2(f, dst / f.name)
    build_pool(dst / "refengine" / "data")
    build_out(dst / "refengine" / "out", dst)
    sl = dst / "refengine" / "out" / "shortlist" / "ch2.json"
    sl.write_text(json.dumps([dict(st, candidates=[]) if st["text"] == SINGLE_CH2 else st
                              for st in json.loads(sl.read_text())], indent=1, ensure_ascii=False))
    (dst / "db" / "ideas").mkdir(parents=True, exist_ok=True)
    (dst / "db" / "ideas" / "ch2.json").write_text(json.dumps(ideas_ch2(), indent=1))
    cfg = dst / "citetools.toml"
    cfg.write_text(config_toml(".", "refengine/data", "refengine/out", "db"))
    return cfg


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "workspace":
        sys.exit("usage: synth.py workspace DST")
    print(workspace(Path(sys.argv[2])))
