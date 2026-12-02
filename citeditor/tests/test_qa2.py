"""Regression tests for the problems found in QA round 2 (2026-11-28). All on temp copies."""
import threading

from citeditor.bib import Bib, generate, split_entries
from citeditor.cite import apply, cite_at_end
from citeditor.live import LiveWorker
from citeditor.segment import segment
from citeditor.server import sha

from conftest import THESIS


def text_of(c, name="03.tex"):
    return (c.A.tex_root / name).read_text()


# ---------------------------------------------------------------------------------------------- save
def test_concurrent_saves_of_same_buffer_never_fail(app_client):
    """Two saves of the same buffer at once (Cmd+S was handled twice): both succeed, one file write."""
    c = app_client
    p = c.A.tex_root / "05_conclusion.tex"
    old = p.read_text()
    new = old + "\nA new word.\n"
    res = []

    def go():
        res.append(c.post("/api/save", json={"name": p.name, "text": new, "base_hash": sha(old)}))

    for _ in range(5):
        res.clear()
        ts = [threading.Thread(target=go) for _ in range(2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert sorted(r.status_code for r in res) == [200, 200], [r.text for r in res]
        assert p.read_text() == new
        assert sum(bool(r.json().get("unchanged")) for r in res) == 1
        p.write_text(old)
    assert not list(p.parent.glob(".*citeditor.tmp"))


def test_repeated_save_after_first_finished_is_no_conflict(app_client):
    c = app_client
    p = c.A.tex_root / "05_conclusion.tex"
    old = p.read_text()
    new = old + "\nAnother word.\n"
    assert c.post("/api/save", json={"name": p.name, "text": new, "base_hash": sha(old)}).status_code == 200
    r = c.post("/api/save", json={"name": p.name, "text": new, "base_hash": sha(old)})   # stale base hash
    assert r.status_code == 200 and r.json()["unchanged"]
    # a different buffer on a stale hash is still a conflict
    assert c.post("/api/save", json={"name": p.name, "text": new + "x", "base_hash": sha(old)}).status_code == 409


def test_app_js_saves_once_per_keypress():
    """The document keydown handler skips Cmd/Ctrl+S that CodeMirror already handled; save() is single-flight."""
    from conftest import ROOT
    js = (ROOT / "static" / "app.js").read_text()
    assert "if (ev.defaultPrevented) return;" in js and "let saving = null" in js


# ---------------------------------------------------------------------------------------------- bib
def test_own_publications_are_in_bib(thesis_copy, tmp_path):
    b = Bib(thesis_copy / "references.bib", additions=tmp_path / "add.bib", backups=tmp_path / "bk")
    own = set(split_entries((THESIS / "own_papers.bib").read_text()))
    assert {"OwnA2023", "OwnB2024", "OwnC2025"} <= own <= b.keys()
    e, origin = b.entry("OwnB2024")
    assert origin == "thesis own_papers.bib" and e.rstrip().endswith("}") and "%" not in e.splitlines()[0]
    before = (thesis_copy / "references.bib").read_text()
    assert b.append_to_thesis("OwnB2024") == "already in thesis bib"
    assert b.stage("OwnB2024") == "already in thesis bib" and not (tmp_path / "add.bib").exists()
    assert (thesis_copy / "references.bib").read_text() == before


def test_commented_entries_are_not_entries(tmp_path):
    t = ("% already in thesis bib\n% @article{OwnB2024,\n%   title = {X},\n% }\n\n"
         "@article{Good1,\n  title = {{A {nested} title}},\n  year = {2020}\n}\n\n"
         "@article{Broken,\n  title = {never closed\n\n@misc{Next,\n  title = {N}\n}\n")
    e = split_entries(t)
    assert set(e) == {"Good1", "Next"}
    assert e["Good1"].strip().endswith("}") and "Next" not in e["Good1"]


def test_refengine_commented_own_pubs_are_skipped(thesis_copy, tmp_path):
    b = Bib(thesis_copy / "references.bib", additions=tmp_path / "add.bib")
    for k, (e, _) in b._refengine_entries().items():
        assert not e.lstrip().startswith("%"), k
        assert k in split_entries(e)


def test_api_own_paper_is_in_bib_and_append_refused(app_client):
    c = app_client
    bib = c.thesis / "references.bib"
    before = bib.read_text()
    r = c.get("/api/bib/OwnB2024").json()
    assert r["in_bib"] and r["origin"] == "thesis own_papers.bib" and r["bibtex"].startswith("@")
    assert c.post("/api/bib/append", json={"key": "OwnB2024", "confirm": True}).json()["result"] == "already in thesis bib"
    assert bib.read_text() == before
    d = c.get("/api/data", params={"name": "03.tex"}).json()
    assert "OwnB2024" in d["bib_keys"]
    assert all(s["in_bib"] for s in d["suggestions"] if s["key"] in ("OwnB2024", "OwnC2025"))


def test_generated_bibtex_for_placeholder_has_author_and_journal():
    e = generate("Zeleny2011a", {"authors": "Zelený et al.", "title": "Data tables for strain coefficients", "year": 2011, "doi": "10.1103/RevModPhys.99.000001", "placeholder": 1})
    assert "author = {Zelený and others}" in e
    assert "journal = {Reviews of Modern Physics}" in e
    assert "note = {citeditor: generated entry, check full author list}" in e
    assert set(split_entries(e)) == {"Zeleny2011a"}
    full = generate("X", {"authors": '["A. B", "C. D"]', "title": "T", "venue": "Phys. Rev. A", "year": 2020})
    assert "A. B and C. D" in full and "note" not in full


def test_api_placeholder_bibtex_complete(app_client):
    c = app_client
    for s in c.A.store.q("SELECT id, key, doi FROM suggestions WHERE placeholder=1"):
        e = c.get(f"/api/bib/{s['key']}", params={"sid": s["id"]}).json()["bibtex"]
        assert "author = {" in e, e


# ---------------------------------------------------------------------------------------------- cite
def test_cite_at_end_keeps_abbreviation_period():
    t = "We use Rb, K, etc. Then we cool them."
    u = segment(t)[0]
    assert u.plain == "We use Rb, K, etc."
    assert apply(t, cite_at_end(t, u, ["NEW"])) == "We use Rb, K, etc.~\\cite{NEW} Then we cool them."
    t2 = "We cool them."
    assert apply(t2, cite_at_end(t2, segment(t2)[0], ["NEW"])) == "We cool them~\\cite{NEW}."
    # existing cite after the abbreviation: merge
    t3 = "We use Rb, K, etc.~\\cite{A} Then we cool them."
    assert apply(t3, cite_at_end(t3, segment(t3)[0], ["NEW"])) == "We use Rb, K, etc.~\\cite{A,NEW} Then we cool them."


# ---------------------------------------------------------------------------------------------- live
class _Fake:
    status, error, index = "ready", "", None

    def __init__(self, hook=None):
        self.hook = hook

    def search(self, text, k=8, dense=True):
        if self.hook:
            self.hook()
        return [dict(key=f"Fake{i}", title="A fake paper", year=2020, authors='["A. B"]', venue="J", doi=None,
                     arxiv=None, is_review=False, score=1.0,
                     passages=[dict(kind="sent", text="Fake passage.", page=2, score=1.0)]) for i in range(3)], "hybrid"


NEW = "Strain engineering raises the thermal conductivity of suspended graphene to the kilowatt regime."


def _typed(c):
    disk = text_of(c)
    lines = disk.split("\n")
    lines.insert(44, NEW)
    return disk, "\n".join(lines)


def test_live_suggestions_of_discarded_sentence_are_purged(app_client):
    c = app_client
    A = c.A
    w = LiveWorker(A.store, _Fake(), enabled=True, use_judge=False, settle=0)
    disk, typed = _typed(c)
    r = c.post("/api/segment", json={"name": "03.tex", "text": typed}).json()
    units = segment(typed)
    w.observe("03.tex", units, set())
    key = next(k for k in w.queue if "kilowatt regime" in k[1])
    w.process(key[0], key[1], w.queue.pop(key))
    assert len(A.store.q("SELECT 1 FROM suggestions WHERE source='live'")) == 3
    orph0 = sum(1 for v in r["suggestions"].values() if v["u"] is None)
    # the buffer goes back to the disk text (undo, or the page is reopened without saving)
    r = c.post("/api/segment", json={"name": "03.tex", "text": disk}).json()
    assert not A.store.q("SELECT 1 FROM suggestions WHERE source='live'")
    assert not A.store.live_done("03.tex", key[1])
    assert sum(1 for v in r["suggestions"].values() if v["u"] is None) == orph0


def test_live_suggestions_kept_while_unsaved_and_when_touched(app_client):
    c = app_client
    A = c.A
    w = LiveWorker(A.store, _Fake(), enabled=True, use_judge=False, settle=0)
    disk, typed = _typed(c)
    units = segment(typed)
    w.observe("03.tex", units, set())
    key = next(k for k in w.queue if "kilowatt regime" in k[1])
    w.process(key[0], key[1], w.queue.pop(key))
    # an unsaved buffer that still has the sentence keeps everything
    c.post("/api/segment", json={"name": "03.tex", "text": typed + "\n% more\n"})
    assert len(A.store.q("SELECT 1 FROM suggestions WHERE source='live'")) == 3
    ids = [r["id"] for r in A.store.q("SELECT id FROM suggestions WHERE source='live' ORDER BY id")]
    A.store.set_status(ids[0], "skipped")
    A.store.add_note("03.tex", key[1], "keep this one", ids[1])
    c.post("/api/segment", json={"name": "03.tex", "text": disk})
    assert sorted(r["id"] for r in A.store.q("SELECT id FROM suggestions WHERE source='live'")) == ids[:2]
    # saved with the sentence: nothing is purged
    c.post("/api/save", json={"name": "03.tex", "text": typed, "base_hash": sha(disk)})
    assert len(A.store.q("SELECT 1 FROM suggestions WHERE source='live'")) == 2


def test_live_results_dropped_when_sentence_changes_during_search(app_client):
    c = app_client
    A = c.A
    disk, typed = _typed(c)
    holder = {}

    def undo():   # the user undoes while the search runs
        holder["w"].observe("03.tex", segment(disk), set())

    w = LiveWorker(A.store, _Fake(hook=undo), enabled=True, use_judge=False, settle=0)
    holder["w"] = w
    w.observe("03.tex", segment(typed), set())
    key = next(k for k in w.queue if "kilowatt regime" in k[1])
    w.process(key[0], key[1], w.queue.pop(key))
    assert not A.store.q("SELECT 1 FROM suggestions WHERE source='live'")
    assert not A.store.live_done("03.tex", key[1])
