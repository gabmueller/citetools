"""Tests for the `citetools` onboarding CLI (citetools_cli). Everything is synthetic and offline: OpenAlex and ollama
are replaced by fakes; refengine code that reads the config at import runs in a subprocess."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

import fitz
import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from citetools_cli import detect, pdfid, topics  # noqa: E402
from citetools_cli.main import main as cli_main, parser  # noqa: E402
from citetools_cli.project import Project, write_config  # noqa: E402

PROSE_A = ("Graphene is a two-dimensional crystal of carbon atoms with an exceptional \\emph{thermal conductivity}. "
           "The thermal conductivity of suspended graphene exceeds that of graphite at room temperature. "
           "Heat in graphene is carried mainly by acoustic phonons, in particular by flexural phonons. "
           "Phonon scattering at edges and substrates reduces the thermal conductivity of supported graphene.\n")
PROSE_B = ("The phonon Boltzmann transport equation describes the thermal conductivity of graphene. "
           "Umklapp scattering limits the thermal conductivity of graphene at high temperature. "
           "In short graphene ribbons phonon transport becomes ballistic and the thermal conductance is quantised. "
           "Substrate coupling suppresses the flexural phonons and the thermal conductivity of graphene.\n")


def write(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text))
    return p


def doc_main_input(root: Path) -> Path:
    write(root / "main.tex", r"""
        \documentclass{report}
        \input{preamble}
        \addbibresource{lit.bib}
        \begin{document}
        \input{chapters/intro}
        \include{chapters/transport}
        % \include{chapters/commented}
        \printbibliography
        \end{document}
        """)
    write(root / "preamble.tex", "\\usepackage{amsmath}\n\\newcommand{\\vect}[1]{\\mathbf{#1}}\n")
    write(root / "chapters" / "intro.tex", "\\chapter{Introduction}\n" + PROSE_A)
    write(root / "chapters" / "transport.tex", "\\chapter[Transport]{Phonon transport in graphene}\n"
          "\\section{Boltzmann transport}\n" + PROSE_B + "\\section{Ballistic transport}\n" + PROSE_B)
    write(root / "chapters" / "commented.tex", "\\chapter{Unused}\n" + PROSE_A)
    write(root / "lit.bib", "@article{A2008,\n title={Superior thermal conductivity},\n year={2008}}\n"
                            "@string{nl = {Nano Lett.}}\n@book{B2010, title={Phonons}, year={2010}}\n")
    return root


# ------------------------------------------------------------------ document + bib detection
def test_detect_main_with_input(tmp_path):
    d = detect.detect(doc_main_input(tmp_path))
    assert d.main == (tmp_path / "main.tex").resolve()
    assert [c.path.name for c in d.chapters] == ["intro.tex", "transport.tex"]   # preamble and commented skipped
    assert [c.title for c in d.chapters] == ["Introduction", "Phonon transport in graphene"]
    assert d.bib.name == "lit.bib" and d.bib_entries == 2 and not d.bib_created
    assert d.chapters_dir == (tmp_path / "chapters").resolve()


def test_detect_loose_chapters_in_folder(tmp_path):
    write(tmp_path / "02_methods.tex", "\\section{Raman thermometry}\n" + PROSE_B)
    write(tmp_path / "01_intro.tex", PROSE_A)
    write(tmp_path / "macros.tex", "\\newcommand{\\x}{y}\n")
    write(tmp_path / "refs.bib", "@misc{K, title={x}}\n")
    d = detect.detect(tmp_path)
    assert d.main is None
    assert [c.path.name for c in d.chapters] == ["01_intro.tex", "02_methods.tex"]
    assert d.chapters[0].title == "Intro"                      # from the file name
    assert d.chapters[1].title == "Raman thermometry"          # from \section
    assert d.bib.name == "refs.bib" and d.bib_entries == 1


def test_detect_chapters_folder_and_created_bib(tmp_path):
    write(tmp_path / "chapters" / "a.tex", "\\chapter{Heat}\n" + PROSE_A)
    write(tmp_path / "chapters" / "b.tex", "\\chapter{Phonons}\n" + PROSE_B)
    d = detect.detect(tmp_path)
    assert [c.title for c in d.chapters] == ["Heat", "Phonons"]
    assert d.bib_created and d.bib == (tmp_path / "references.bib").resolve() and d.bib.read_text() == ""


def test_detect_single_file_and_bibliography_command(tmp_path):
    write(tmp_path / "paper.tex", "\\documentclass{article}\n\\begin{document}\n\\section{Heat}\n" + PROSE_A
          + "\\bibliography{one,two}\n\\end{document}\n")
    write(tmp_path / "two.bib", "@article{X, title={y}}\n@article{Y, title={z}}\n")
    d = detect.detect(tmp_path)
    assert d.main.name == "paper.tex" and [c.path.name for c in d.chapters] == ["paper.tex"]
    assert d.bib.name == "two.bib" and d.bib_entries == 2


def test_detect_doc_and_bib_options(tmp_path):
    other = tmp_path / "elsewhere"
    doc_main_input(other)
    proj = tmp_path / "proj"
    proj.mkdir()
    d = detect.detect(proj, doc=other / "main.tex", bib=other / "custom.bib")
    assert len(d.chapters) == 2 and d.bib.name == "custom.bib" and d.bib_created


def test_detect_nothing(tmp_path):
    d = detect.detect(tmp_path)
    assert not d.chapters and d.warnings and not (tmp_path / "references.bib").exists()


# ------------------------------------------------------------------ config
def test_write_config_roundtrip(tmp_path):
    doc_main_input(tmp_path)
    d = detect.detect(tmp_path)
    p = Project(tmp_path)
    assert write_config(p, d, tmp_path / "papers", field="physics")
    assert (p.content / ".gitignore").read_text().strip().endswith("*")
    cfg = p.load()
    assert cfg.thesis == tmp_path / "."
    assert cfg.thesis_path("bib").resolve() == (tmp_path / "lit.bib").resolve()
    assert {n: (c.file, c.title) for n, c in cfg.chapters.items()} == {
        1: ("intro.tex", "Introduction"), 2: ("transport.tex", "Phonon transport in graphene")}
    assert (cfg.thesis_path("chapters_dir") / cfg.chapters[2].file).exists()
    assert cfg.refengine_data.resolve() == (tmp_path / ".citetools/refengine/data").resolve()
    assert cfg.topics.resolve() == p.topics.resolve()
    assert cfg.get("thesis.field") == "physics" and cfg.get("refengine.score_all_chapters") is True
    assert p.papers_dir(cfg).resolve() == (tmp_path / "papers").resolve()
    assert str(tmp_path) not in p.config.read_text()           # relative paths only
    # never overwritten without force
    p.config.write_text("# mine\n")
    assert not write_config(p, d, tmp_path / "papers")
    assert p.config.read_text() == "# mine\n"


# ------------------------------------------------------------------ PDF identification
def make_pdf(path: Path, title: str, body: list[str] = (), metadata: dict | None = None, sidebar: str = "") -> Path:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 80), title, fontsize=18)
    y = 120
    for line in body:
        page.insert_text((50, y), line, fontsize=9)
        y += 14
    if sidebar:
        page.insert_text((20, 700), sidebar, fontsize=20, rotate=90)
    doc.new_page().insert_text((50, 80), "References: [1] Other paper, doi:10.9999/cited.ref.1", fontsize=9)
    if metadata:
        doc.set_metadata(metadata)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    doc.close()
    return path


def test_identify_doi_on_page(tmp_path):
    f = make_pdf(tmp_path / "x.pdf", "Thermal conductivity of suspended graphene",
                 ["A. Author and B. Author", "Phys. Rev. B 79, 155413 (2009). DOI: 10.1103/PhysRevB.79.155413."])
    i = pdfid.identify(f)
    assert i["doi"] == "10.1103/physrevb.79.155413" and i["meta_doi"] is None
    assert i["title"] == "Thermal conductivity of suspended graphene"
    assert "10.9999/cited.ref.1" not in i["dois"]                # page 2 is not searched for DOIs


def test_identify_doi_in_metadata(tmp_path):
    f = make_pdf(tmp_path / "y.pdf", "Some title of a paper", metadata={"subject": "Nano Lett. doi:10.1021/nl0731872",
                                                                       "title": "Superior thermal conductivity of graphene"})
    i = pdfid.identify(f)
    assert i["meta_doi"] == i["doi"] == "10.1021/nl0731872"
    assert i["title"] == "Superior thermal conductivity of graphene"     # plausible metadata title wins


def test_identify_arxiv(tmp_path):
    f = make_pdf(tmp_path / "preprint.pdf", "Phonon transport in graphene ribbons", ["Abstract. We compute ..."],
                 sidebar="arXiv:1503.02124v1 [cond-mat.mes-hall] 7 Mar 2015")
    i = pdfid.identify(f)
    assert i["arxiv"] == "1503.02124" and i["doi"] is None
    assert i["title"] == "Phonon transport in graphene ribbons"         # the arXiv stamp is not the title
    g = make_pdf(tmp_path / "0812.0518v2.pdf", "Another title for a test")
    assert pdfid.identify(g)["arxiv"] == "0812.0518"                     # from the file name


def test_identify_title_only_and_bad_metadata_title(tmp_path):
    f = make_pdf(tmp_path / "scan.pdf", "Isotope effects on the thermal conductivity of graphene",
                 ["Some body text without identifiers."], metadata={"title": "Microsoft Word - draft3.docx"})
    i = pdfid.identify(f)
    assert i["doi"] is None and i["arxiv"] is None
    assert i["title"] == "Isotope effects on the thermal conductivity of graphene"


class FakeOA:
    """Stands in for refengine's OpenAlex client."""

    def __init__(self, works: dict, search: dict | None = None):
        self.works, self.searches, self.calls = works, search or {}, []

    def work(self, ident):
        self.calls.append(("work", ident))
        return self.works.get(ident)

    def search(self, query, n=5):
        self.calls.append(("search", query))
        return self.searches.get(query.strip(), [])


def test_resolve_paths():
    info = {"dois": ["10.1/abc"], "meta_doi": None, "arxiv": None, "title": "Thermal transport in graphene",
            "text": "Thermal transport in graphene\nA. Author"}
    w = {"title": "Thermal transport in graphene", "id": "W1"}
    assert pdfid.resolve(info, FakeOA({"doi:10.1/abc": w})) == (w, "doi")
    # a page-1 DOI of another (cited) work is rejected; the title search finds the paper
    other = {"title": "Completely different cited work", "id": "W2"}
    oa = FakeOA({"doi:10.1/abc": other}, {"Thermal transport in graphene": [other, w]})
    assert pdfid.resolve(info, oa) == (w, "title")
    # metadata DOIs are trusted
    assert pdfid.resolve(dict(info, meta_doi="10.1/abc"), FakeOA({"doi:10.1/abc": other}))[1] == "doi"
    # arXiv id via the arXiv DOI
    ax = {"dois": [], "arxiv": "1503.02124", "title": "", "text": ""}
    assert pdfid.resolve(ax, FakeOA({"doi:10.48550/arxiv.1503.02124": w})) == (w, "arxiv")
    # nothing found
    assert pdfid.resolve({"dois": [], "arxiv": None, "title": "x", "text": ""}, FakeOA({})) == (None, None)


def test_key_from_filename():
    assert pdfid.key_from_filename("my paper (1)", set()) == "MyPaper1"
    assert pdfid.key_from_filename("2019_Schröder-thermal", set()) == "Paper2019SchroderThermal"
    assert pdfid.key_from_filename("x", {"X"}) == "X2"


# ------------------------------------------------------------------ topics
def chapters_for_topics(tmp_path):
    doc_main_input(tmp_path)
    d = detect.detect(tmp_path)
    return topics.chapters_tex([(n, c.title, c.path) for n, c in enumerate(d.chapters, start=1)])


def test_topics_deterministic(tmp_path):
    ch = chapters_for_topics(tmp_path)
    papers = [{"title": "Superior thermal conductivity of single-layer graphene", "keywords": ["Thermal conductivity",
               "Raman spectroscopy", "Graphene"], "abstract": "We measured the thermal conductivity of graphene."},
              {"title": "Flexural phonons and thermal transport in graphene", "keywords": ["Raman spectroscopy",
               "Phonon"], "abstract": ""}]
    a = topics.derive(ch, papers)
    b = topics.derive(ch, list(papers))
    assert a == b
    assert json.loads(json.dumps(a)) == a                     # serialisable
    assert a["anchor"] == "graphene"
    t = a["topics"]
    assert list(t) == ["ch1_introduction", "ch2_phonon_transport_in_graphene", "your_papers"]
    assert t["ch1_introduction"]["chapter"] == 1 and t["ch2_phonon_transport_in_graphene"]["chapter"] == 2
    assert "thermal conductivity graphene" in t["ch1_introduction"]["queries"]
    assert t["ch2_phonon_transport_in_graphene"]["queries"][0] == "Phonon transport in graphene"   # specific title
    assert "raman spectroscopy graphene" in t["your_papers"]["queries"]     # keyword shared by both papers first
    all_q = [q.lower() for x in t.values() for q in x["queries"]]
    assert len(all_q) == len(set(all_q))                      # no query twice
    for x in t.values():
        assert 1 <= len(x["queries"]) <= 4 and x["profile"]


def test_topics_quick_and_without_papers(tmp_path):
    ch = chapters_for_topics(tmp_path)
    q = topics.derive(ch, [], quick=True)
    assert "your_papers" not in q["topics"]
    assert len(q["topics"]) <= 2 and all(len(x["queries"]) <= 2 for x in q["topics"].values())


def test_topics_single_chapter_uses_sections(tmp_path):
    tex = ("\\section{Raman thermometry}\n" + PROSE_A + "\\section{Ballistic phonons}\n" + PROSE_B
           + "\\section{Conclusion}\n" + PROSE_A)
    t = topics.derive([(1, "Heat", tex)], [])["topics"]
    # the third section repeats the first one: it adds no new queries, so no third topic
    assert list(t) == ["ch1_raman_thermometry", "ch1_ballistic_phonons"] and all(x["chapter"] == 1 for x in t.values())
    assert any(q == "raman thermometry graphene" for x in t.values() for q in x["queries"])


# ------------------------------------------------------------------ CLI
def test_parser():
    a = parser().parse_args(["start", "f", "--quick", "--doc", "d.tex", "--papers", "p", "--bib", "b.bib",
                             "--port", "9000", "--no-browser", "--target", "50", "--claims-minutes", "0"])
    assert (a.cmd, a.folder, a.quick, a.doc, a.papers, a.bib, a.port, a.no_browser, a.target, a.claims_minutes) == (
        "start", "f", True, "d.tex", "p", "b.bib", 9000, True, 50, 0.0)
    a = parser().parse_args(["run", "f"])
    assert not a.quick and a.target is None and a.claims_minutes is None
    assert parser().parse_args(["status", "f", "--json"]).json
    with pytest.raises(SystemExit):
        parser().parse_args(["init"])                      # folder required
    with pytest.raises(SystemExit):
        parser().parse_args(["run", "f", "--doc", "x"])    # detection options only for init/start


def test_cli_missing_folder_and_config(tmp_path, capsys):
    with pytest.raises(SystemExit):
        cli_main(["status", str(tmp_path / "nope")])
    assert cli_main(["run", str(tmp_path)]) == 2
    assert "citetools init" in capsys.readouterr().out
    assert cli_main(["init", str(tmp_path)]) == 2            # no document


def test_cli_init_offline_end_to_end(tmp_path, capsys):
    doc_main_input(tmp_path)
    make_pdf(tmp_path / "papers" / "Some Paper (final).pdf", "Thermal conductivity of suspended graphene",
             ["DOI: 10.1103/PhysRevB.79.155413"])
    make_pdf(tmp_path / "papers" / "sub" / "1503.02124.pdf", "Phonon transport in graphene ribbons")
    assert cli_main(["init", str(tmp_path), "--offline"]) == 0
    out = capsys.readouterr().out
    assert "2 chapter(s)" in out and "lit.bib — 2 entries" in out and "Topics:" in out
    p = Project(tmp_path)
    man = json.loads(p.manifest.read_text())["papers"]
    assert sorted(e["key"] for e in man.values()) == ["Paper150302124", "SomePaperFinal"]
    assert {e["file"] for e in man.values()} == {"Some Paper (final).pdf", "sub/1503.02124.pdf"}
    con = sqlite3.connect(tmp_path / ".citetools/refengine/data/refpool.sqlite")
    rows = con.execute("SELECT p.key, p.tier, p.selected, p.pdf_status, o.origin, p.arxiv FROM papers p "
                       "JOIN origins o ON o.paper_id=p.id ORDER BY p.key").fetchall()
    assert len(rows) == 2 and all(r[1:5] == (0, 1, "ok", "dropped") for r in rows)
    assert {r[5] for r in rows} == {None, "1503.02124"}
    for r in rows:
        assert (tmp_path / ".citetools/refengine/data/pdf" / f"{r[0]}.pdf").exists()
    tp = json.loads(p.topics.read_text())
    assert tp["topics"] and all(t["queries"] for t in tp["topics"].values())
    # second init keeps everything; --force regenerates; status reads it
    assert cli_main(["init", str(tmp_path), "--offline"]) == 0
    assert "keeping it" in capsys.readouterr().out
    assert cli_main(["status", str(tmp_path), "--json"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["dropped_pdfs"] == 2 and st["papers"] == 2 and st["selected"] == 2 and st["topics"] >= 2


INGEST_SCRIPT = r"""
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import citetools_cli.ingest as ing

class OA:
    def work(self, ident):
        if ident == "doi:10.1103/physrevb.79.155413":
            return {"id": "https://openalex.org/W42", "doi": "https://doi.org/10.1103/PhysRevB.79.155413",
                    "title": "Thermal conductivity of suspended graphene", "publication_year": 2009,
                    "authorships": [{"author": {"display_name": "Ada Lovelace"}}], "type": "article",
                    "primary_location": {"source": {"display_name": "Phys. Rev. B"}}, "referenced_works": []}
        return None
    def search(self, q, n=5):
        return []

m = ing.ingest(Path(sys.argv[2]), Path(sys.argv[3]), oa=OA(), http=None)
print(json.dumps(m))
"""


def test_ingest_with_mocked_openalex(tmp_path):
    doc_main_input(tmp_path)
    p = Project(tmp_path)
    write_config(p, detect.detect(tmp_path), tmp_path / "papers")
    make_pdf(tmp_path / "papers" / "a.pdf", "Thermal conductivity of suspended graphene",
             ["DOI: 10.1103/PhysRevB.79.155413"])
    make_pdf(tmp_path / "papers" / "unknown thing.pdf", "A paper nobody can find anywhere at all")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("REFENGINE_", "CITEDITOR_", "THESIS_DIR"))}
    env["CITETOOLS_CONFIG"] = str(p.config)
    r = subprocess.run([sys.executable, "-c", INGEST_SCRIPT, str(REPO), str(tmp_path / "papers"), str(p.manifest)],
                       env=env, capture_output=True, text=True, cwd=REPO)
    assert r.returncode == 0, r.stderr
    man = json.loads(r.stdout.strip().splitlines()[-1])["papers"]
    by_file = {e["file"]: e for e in man.values()}
    assert by_file["a.pdf"]["status"] == "resolved" and by_file["a.pdf"]["key"] == "Lovelace2009"
    assert by_file["a.pdf"]["via"] == "doi" and by_file["a.pdf"]["doi"] == "10.1103/physrevb.79.155413"
    assert by_file["unknown thing.pdf"]["status"] == "unresolved" and by_file["unknown thing.pdf"]["key"] == "UnknownThing"
    data = tmp_path / ".citetools/refengine/data"
    assert (data / "pdf/Lovelace2009.pdf").exists() and (data / "pdf/UnknownThing.pdf").exists()
    con = sqlite3.connect(data / "refpool.sqlite")
    assert con.execute("SELECT tier, selected, pdf_status, pdf_source, openalex FROM papers WHERE key='Lovelace2009'"
                       ).fetchone() == (0, 1, "ok", "dropped", "W42")
    # a second run does not duplicate anything
    r = subprocess.run([sys.executable, "-c", INGEST_SCRIPT, str(REPO), str(tmp_path / "papers"), str(p.manifest)],
                       env=env, capture_output=True, text=True, cwd=REPO)
    assert r.returncode == 0, r.stderr
    assert con.execute("SELECT count(*) FROM papers").fetchone()[0] == 2


def test_ollama_check_and_advice(tmp_path, monkeypatch):
    from citetools_cli import pipeline
    doc_main_input(tmp_path)
    p = Project(tmp_path)
    write_config(p, detect.detect(tmp_path), tmp_path / "papers")
    cfg = p.load()
    monkeypatch.delenv("OLLAMA_URL", raising=False)

    class R:
        def json(self):
            return {"models": [{"name": "qwen3-embedding:0.6b"}, {"name": "qwen3:4b"}]}

    monkeypatch.setattr(pipeline.httpx, "get", lambda *a, **k: R())
    oc = pipeline.ollama_check(cfg)
    assert oc["reachable"] and oc["have"] == {"embed": True, "generate": True, "judge": False}
    assert oc["missing"] == ["jevk5:4b-v0.3"]
    assert any("ollama pull jevk5:4b-v0.3" in line for line in pipeline.ollama_advice(oc))

    def boom(*a, **k):
        raise OSError("connection refused")

    monkeypatch.setattr(pipeline.httpx, "get", boom)
    oc = pipeline.ollama_check(cfg)
    adv = pipeline.ollama_advice(oc)
    assert not oc["reachable"] and len(oc["missing"]) == 3 and sum("ollama pull" in x for x in adv) == 3
    # the editor then starts without live retrieval
    from citetools_cli.main import editor_command
    cmd, env, port = editor_command(p, port=None, browser=False)
    assert "--no-live" in cmd and "--open" not in cmd and env["CITETOOLS_CONFIG"] == str(p.config)
