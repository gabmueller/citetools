"""Regression tests for the problems found in QA round 1 (2026-11-28). All on temp copies."""
import csv
import json
import shutil
import time
from collections import Counter

from citeditor.cite import apply, cite_after_span
from citeditor.importer import OUT, Importer
from citeditor.live import LiveWorker
from citeditor.segment import norm, segment
from citeditor.store import Store

from conftest import FIXTURES, THESIS


def plains(t):
    return [u.plain for u in segment(t)]


# ---------------------------------------------------------------------------------------------- segmenter
def test_sentence_ends_after_one_letter_symbols_and_units():
    assert plains("The atoms fall for \\qty{1}{\\second}. Then they are detected.") == \
        ["The atoms fall for 1 s.", "Then they are detected."]
    assert len(plains("They are cooled to 5 K. Then they are detected.")) == 2
    assert len(plains("They are cooled to $5$~K. Then x.")) == 2
    assert len(plains("A mass of 1e-9 g. Then they are detected.")) == 2
    assert len(plains("We need vitamin C. Then x.")) == 2
    assert plains("through the Planck constant $h$. This definition of a base unit.") == \
        ["through the Planck constant h.", "This definition of a base unit."]
    assert len(plains("an acceleration $\\mathbf{a}$. This displacement often.")) == 2
    assert len(plains("the constant $H$. This is it.")) == 2
    # initials stay together
    assert len(plains("It was used by A. Einstein in 1905. Then it ended.")) == 2
    assert plains("M.M., G.M.\\ and J.S.\\ analyzed. D.B.R. Then x.")[0] == "M.M., G.M. and J.S. analyzed."


def test_real_chapters_split_after_symbol():
    t1 = (THESIS / "chapters" / "01_introduction.tex").read_text()
    u = next(u for u in segment(t1) if "through the Boltzmann constant" in u.plain)
    assert u.plain.endswith("k.") and "This definition of the kelvin" not in u.plain
    t2 = (THESIS / "chapters" / "02.tex").read_text()
    assert not [u for u in segment(t2) if "This displacement often" in u.plain and not
                u.plain.startswith("This displacement often")]


def test_plain_dash_bullets_are_own_units():
    t = "Intro line here.\n\n- Orbital mission\n- digital twin stuff\n    - nested bullet. Two parts\n- last one\n\nAfter.\n"
    us = segment(t)
    assert [(u.kind, u.plain) for u in us] == [
        ("sentence", "Intro line here."), ("item", "Orbital mission"), ("item", "digital twin stuff"),
        ("item", "nested bullet."), ("item", "Two parts"), ("item", "last one"), ("sentence", "After.")]
    assert t[us[1].start:us[1].end] == "Orbital mission"
    t5 = (THESIS / "chapters" / "05_conclusion.tex").read_text()
    u5 = segment(t5)
    gm = next(u for u in u5 if "orbital thermometry" in u.plain)
    assert gm.plain == "also mention the orbital thermometry mission" and gm.kind == "item"
    assert not [u for u in u5 if u.plain.startswith("- ")]


# ---------------------------------------------------------------------------------------------- anchoring
S14 = "The conductance improves with the sqaureroot"
S15 = "As we will discuss subsequently"


def _ids_by_unit(A, name, text):
    units, m = A.compute(name, text)
    out = Counter()
    for sid, e in m["suggestions"].items():
        if e["u"] is not None:
            out[units[e["u"]].plain[:30]] += 1
    return units, m, out


def test_merge_two_sentences_then_undo_keeps_them_apart(app_client):
    A = app_client.A
    text = (app_client.thesis / "chapters" / "03.tex").read_text()
    units = segment(text)
    u14 = next(u for u in units if u.plain.startswith(S14))
    u15 = next(u for u in units if u.plain.startswith(S15))
    A.store.add_note("03.tex", u15.norm, "my sentence note on 15")
    A.store.add_comment("03.tex", u15.norm, "question on 15", u15.line)
    _, _, before = _ids_by_unit(A, "03.tex", text)
    n14, n15 = before[u14.plain[:30]], before[u15.plain[:30]]
    assert n14 and n15
    total = A.store.q("SELECT count(*) FROM suggestions")[0][0]
    # join them: '.\n' -> ', and ' and lowercase 'As'
    i = text.index(S15)
    merged = text[:i].rstrip()[:-1] + ", and as" + text[i + 2:]
    um, m, after = _ids_by_unit(A, "03.tex", merged)
    mu = next(u for u in um if u.plain.startswith(S14))
    assert "as we will discuss subsequently" in mu.norm
    assert after[mu.plain[:30]] == n14 + n15          # shown together while merged
    _ids_by_unit(A, "03.tex", merged)                  # a second debounce pass while merged
    # undo
    _, m2, back = _ids_by_unit(A, "03.tex", text)
    assert back[u14.plain[:30]] == n14 and back[u15.plain[:30]] == n15
    assert A.store.q("SELECT count(*) FROM suggestions")[0][0] == total
    assert A.store.q("SELECT anchor FROM notes WHERE text='my sentence note on 15'")[0][0] == u15.norm
    assert A.store.q("SELECT anchor FROM comments WHERE text='question on 15'")[0][0] == u15.norm


def test_reword_persisted_then_undo_restores_original_anchor(app_client):
    A = app_client.A
    text = (app_client.thesis / "chapters" / "03.tex").read_text()
    u = next(u for u in segment(text) if u.plain.startswith(S14))
    sids = [r[0] for r in A.store.q("SELECT id FROM suggestions WHERE anchor=?", (u.norm,))]
    t2 = text.replace("improves with the sqaureroot", "gets better with the square root", 1)
    A.compute("03.tex", t2)
    assert A.store.suggestion(sids[0])["anchor"] != u.norm      # the reword was persisted
    # split the reworded sentence in two, then go back to the original text: exact original anchor again
    t3 = t2.replace(" such that a large number", ". Such a large number", 1)
    A.compute("03.tex", t3)
    A.compute("03.tex", text)
    assert {A.store.suggestion(s)["anchor"] for s in sids} == {u.norm}


# ---------------------------------------------------------------------------------------------- importer
def _fresh_import(tmp_path, thesis_copy, ideas_dir=None):
    st = Store(tmp_path / "fresh" / "citeditor.sqlite")
    c = Importer(st, thesis_copy / "chapters", ideas_dir or FIXTURES / "ideas_full", log=lambda *a: None).run()
    return st, c


def test_csv_rows_with_same_statement_and_key_are_all_imported(tmp_path, thesis_copy):
    st, c = _fresh_import(tmp_path, thesis_copy)
    assert not [k for k, v in c.items() if k.endswith(":review:updated") and v], c
    for n, f in ((1, "01_introduction.tex"), (2, "02.tex"), (3, "03.tex")):
        rows = [r for r in csv.DictReader((OUT / f"ch{n}_citations.csv").open()) if (r.get("key") or "").strip()]
        got = st.q("SELECT count(*) FROM suggestions WHERE chapter_file=? AND source='review'", (f,))[0][0]
        dup = c.get(f"{f}:review:duplicate", 0)
        assert got + dup == len(rows), (f, got, dup, len(rows))
    # the ch1 Halvorsen2019 statement keeps both its supporting row and its 'qualifies' caveat
    vs = Counter(r[0] for r in st.q("SELECT verdict FROM suggestions WHERE chapter_file='01_introduction.tex' AND "
                                    "key='Halvorsen2019' AND source='review'"))
    assert vs["qualifies"] >= 1 and sum(v for k, v in vs.items() if k != "qualifies") >= 1, vs
    # idempotent
    c2 = Importer(st, thesis_copy / "chapters", FIXTURES / "ideas_full", log=lambda *a: None).run()
    assert not [k for k in c2 if k.endswith(":inserted")], c2


def test_placeholder_never_takes_a_pool_key(tmp_path, thesis_copy):
    ideas = tmp_path / "ideas"
    ideas.mkdir()
    t = (thesis_copy / "chapters" / "01_introduction.tex").read_text()
    sent = next(u for u in segment(t) if len(u.plain.split()) > 12)
    raw = t[sent.start:sent.end]
    item = {"sentence_tex": raw, "line_hint": sent.line, "span": None, "role": "test", "refs": [
        {"key": None, "title": "Data tables for strain coefficients", "authors": "V. Zelený et al.",
         "year": 2011, "doi": "10.0000/synth.zel.1", "in_pool": False, "verdict": "background",
         "reasoning": "r", "quote": "", "quote_check": "none", "source": "memory"},
        {"key": None, "title": "Matter-strain couplings in layered crystals", "authors": "Zeleny",
         "year": 2011, "doi": "10.0000/synth.zel.2", "verdict": "background", "reasoning": "r2"}]}
    (ideas / "ch1.json").write_text(json.dumps({"chapter": 1, "file": "01_introduction.tex", "items": [item]}))
    st, _ = _fresh_import(tmp_path, thesis_copy, ideas)
    rows = {r["title"]: dict(r) for r in st.q("SELECT * FROM suggestions WHERE source='ideas' AND "
                                               "chapter_file='01_introduction.tex'")}
    dt = rows["Data tables for strain coefficients"]
    assert dt["placeholder"] == 1 and dt["key"] != "Zeleny2011" and dt["key"].startswith("Zeleny2011")
    mg = rows["Matter-strain couplings in layered crystals"]
    assert mg["key"] == "Zeleny2011" and mg["placeholder"] == 0 and mg["in_pool"] == 1   # found by DOI
    # the server never serves the other paper's record for a placeholder
    from citeditor.bib import Bib
    b = Bib(thesis_copy / "references.bib", additions=tmp_path / "add.bib")
    e, origin = b.entry("Zeleny2011", dt)
    assert "Data tables" in e and "not in pool" in origin


def test_reimport_after_edit_does_not_duplicate_sentence_note(app_client):
    c = app_client
    p = c.thesis / "chapters" / "03.tex"
    t = p.read_text()
    u = next(u for u in segment(t) if u.plain.startswith("Our main application in mind"))
    n0 = c.A.store.q("SELECT count(*) FROM sentence_notes WHERE anchor=?", (u.norm,))[0][0]
    assert n0 == 1
    t2 = t.replace("Our main application in mind", "Our primary application in mind", 1).replace(
        "phonon Hall~", "phonon Hall effect~", 1)
    c.post("/api/segment", json={"name": "03.tex", "text": t2})
    h = c.get("/api/file", params={"name": "03.tex"}).json()["hash"]
    assert c.post("/api/save", json={"name": "03.tex", "text": t2, "base_hash": h}).json()["ok"]
    nu = next(x for x in segment(t2) if x.plain.startswith("Our primary application"))
    for _ in range(2):
        c.post("/api/import", json={})
        assert c.A.store.q("SELECT count(*) FROM sentence_notes WHERE anchor=?", (nu.norm,))[0][0] == 1
    assert c.A.store.q("SELECT count(*) FROM sentence_notes WHERE note LIKE 'Typo: phonon Hall%'")[0][0] <= 1


def test_reimport_moves_stale_import_anchor(tmp_path, thesis_copy):
    """Rows anchored to a unit that no longer exists on disk (e.g. a formerly merged bullet block) follow the
    importer's fresh match on the next run."""
    st, _ = _fresh_import(tmp_path, thesis_copy)
    sid, a = st.q("SELECT id, anchor FROM suggestions WHERE source='review' AND chapter_file='03.tex' LIMIT 1")[0]
    st.x("UPDATE suggestions SET anchor='some merged block that is gone' WHERE id=?", (sid,))
    c = Importer(st, thesis_copy / "chapters", FIXTURES / "ideas_full", log=lambda *a: None).run()
    assert st.suggestion(sid)["anchor"] == a and c["03.tex:reanchored"] >= 1


# ---------------------------------------------------------------------------------------------- cite
def test_cite_after_span_leaves_inline_math():
    for t, sp, want in [
        ("The phase $\\phi$ scales with time. Next.", "The phase phi", "The phase $\\phi$~\\cite{NEW} scales"),
        ("It goes as $T^2$ with the time. Next.", "goes as T^2", "as $T^2$~\\cite{NEW} with"),
        ("Some \\(x+y\\) here and more. X.", "Some x+y", "Some \\(x+y\\)~\\cite{NEW} here"),
        ("We use \\textit{dilution refrigerators} and more. Next.", "dilution refrigerators",
         "\\textit{dilution refrigerators}~\\cite{NEW} and")]:
        u = segment(t)[0]
        assert want in apply(t, cite_after_span(t, u, ["NEW"], sp)), t


# ---------------------------------------------------------------------------------------------- live queue
class _FakeStore:
    def live_done(self, *a):
        return False


class _FakeSearcher:
    status, error, index = "ready", "", None


def test_live_queue_puts_edited_sentence_before_backlog():
    w = LiveWorker(_FakeStore(), _FakeSearcher(), enabled=True, settle=0.0)
    big = " ".join(f"Sentence number {i} has quite a few words in it." for i in range(20))
    w.observe("02.tex", segment(big), set())
    w.observe("06_publications.tex", segment(big.replace("Sentence", "Author")), set())
    assert len(w.queue) == 40
    time.sleep(0.01)
    new = big + " A freshly typed sentence with enough words to be queued."
    w.observe("02.tex", segment(new), set())
    with w.cv:
        k, v = w.pick(time.time() + 1)
    assert k[0] == "02.tex" and v["plain"].startswith("A freshly typed sentence")
    # then the backlog of the open file, top to bottom
    del w.queue[k]
    with w.cv:
        k, v = w.pick(time.time() + 1)
    assert k[0] == "02.tex" and v["plain"].startswith("Sentence number 0")


# ---------------------------------------------------------------------------------------------- API
def test_add_suggestion_for_existing_engine_candidate(app_client):
    c = app_client
    s = c.A.store.q("SELECT * FROM suggestions WHERE source='engine' AND chapter_file='03.tex' LIMIT 1")[0]
    c.A.store.set_status(s["id"], "skipped")
    r = c.post("/api/suggestions", json={"name": "03.tex", "anchor": s["anchor"], "query": "q",
                                         "result": {"key": s["key"], "title": s["title"]}}).json()
    assert r["duplicate"] and r["id"] == s["id"] and r["source"] == "engine" and r["status"] == "open"


def test_placeholder_has_no_pdf(app_client):
    c = app_client
    s = c.A.store.q("SELECT id, key FROM suggestions WHERE chapter_file='03.tex' LIMIT 1")[0]
    c.A.store.x("UPDATE suggestions SET placeholder=1 WHERE id=?", (s["id"],))
    d = c.get("/api/data", params={"name": "03.tex"}).json()
    assert next(x for x in d["suggestions"] if x["id"] == s["id"])["has_pdf"] is False
