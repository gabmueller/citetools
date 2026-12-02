import json
import shutil

from citeditor.importer import Importer, placeholder_key
from citeditor.store import Store

from conftest import FIXTURES


def counts(store):
    return {(r["chapter_file"], r["source"]): r["n"] for r in
            store.q("SELECT chapter_file, source, count(*) n FROM suggestions GROUP BY 1, 2")}


def test_refengine_outputs_imported_and_idempotent(tmp_path, thesis_copy):
    st = Store(tmp_path / "db.sqlite")
    imp = Importer(st, thesis_copy / "chapters", FIXTURES / "ideas_full", log=lambda *a: None)
    imp.run()
    c1 = counts(st)
    for f in ("01_introduction.tex", "02.tex", "03.tex"):
        assert c1[(f, "review")] > 20, c1
        assert c1[(f, "engine")] > 20, c1
        assert st.q("SELECT count(*) FROM sentence_notes WHERE chapter_file=?", (f,))[0][0] > 15
    assert c1[("03.tex", "ideas")] == 4
    # verdict vocabulary kept, qualifies rows imported as remarks
    verdicts = {r[0] for r in st.q("SELECT DISTINCT verdict FROM suggestions WHERE source='review'")}
    assert {"supports", "review", "qualifies"} <= verdicts
    # user state survives a re-import
    sid = st.q("SELECT id FROM suggestions WHERE source='review' LIMIT 1")[0]["id"]
    st.set_status(sid, "skipped")
    s = st.suggestion(sid)
    st.add_note(s["chapter_file"], s["anchor"], "my remark", sid)
    cid = st.add_comment(s["chapter_file"], s["anchor"], "why?", 3, None, sid)
    imp2 = Importer(st, thesis_copy / "chapters", FIXTURES / "ideas_full", log=lambda *a: None)
    c = imp2.run()
    assert not any("inserted" in k for k in c), c
    assert counts(st) == c1
    assert st.suggestion(sid)["status"] == "skipped"
    assert st.notes()[0]["suggestion_id"] == sid
    assert st.comment(cid)["text"] == "why?"


def test_restore_from_user_state_after_db_loss(tmp_path, thesis_copy):
    db = tmp_path / "d" / "citeditor.sqlite"
    st = Store(db)
    Importer(st, thesis_copy / "chapters", FIXTURES / "ideas_full", log=lambda *a: None).run()
    sid = st.q("SELECT id FROM suggestions WHERE source='ideas' AND span IS NOT NULL")[0]["id"]
    s = st.suggestion(sid)
    st.set_status(sid, "rejected")
    st.add_note(s["chapter_file"], s["anchor"], "note on card", sid)
    st.add_note(s["chapter_file"], s["anchor"], "note on sentence")
    st.add_comment(s["chapter_file"], s["anchor"], "question", 44, "dilution refrigerators", sid)
    st.reply_comment(1, "answer")
    state = json.loads((db.parent / "user_state.json").read_text())
    assert state["suggestions"][0]["status"] == "rejected"
    st.con.close()
    for p in db.parent.glob("citeditor.sqlite*"):
        p.unlink()
    st2 = Store(db)
    assert st2.fresh
    c = Importer(st2, thesis_copy / "chapters", FIXTURES / "ideas_full", log=lambda *a: None).run()
    assert c["restored_suggestions"] == 1 and c["restored_notes"] == 2 and c["restored_comments"] == 1
    s2 = st2.find_suggestion(s["chapter_file"], s["anchor"], s["span"], s["key"])
    assert s2["status"] == "rejected"
    notes = st2.notes()
    assert {n["text"] for n in notes} == {"note on card", "note on sentence"}
    assert [n for n in notes if n["text"] == "note on card"][0]["suggestion_id"] == s2["id"]
    cm = st2.comments()[0]
    assert cm["reply"] == "answer" and cm["status"] == "answered" and cm["suggestion_id"] == s2["id"]


def test_ideas_anchoring_spans_and_placeholders(tmp_path, thesis_copy):
    st = Store(tmp_path / "db.sqlite")
    imp = Importer(st, thesis_copy / "chapters", FIXTURES / "ideas_full", log=lambda *a: None)
    imp.import_ideas(3, "03.tex")
    rows = {r["key"]: dict(r) for r in st.q("SELECT * FROM suggestions WHERE source='ideas'")}
    assert rows["Ivers2007"]["span"] == "dilution refrigerators"
    assert rows["Ivers2007"]["anchor"].startswith("pristine flakes are cooled down to the")
    assert rows["Paloma2011"]["anchor"].startswith("flakes with compatible strain state")
    ph = rows["Grunwald1999"]
    assert ph["placeholder"] == 1 and ph["doi"] == "10.0000/fixture"
    assert rows["Orphan2016"]["anchor"].startswith("this sentence does not exist")  # unmatched -> orphan later


def test_missing_and_partial_ideas(tmp_path, thesis_copy):
    st = Store(tmp_path / "db.sqlite")
    logs = []
    imp = Importer(st, thesis_copy / "chapters", tmp_path / "no_such_dir", log=logs.append)
    imp.import_ideas(3, "03.tex")
    assert st.q("SELECT count(*) FROM suggestions")[0][0] == 0
    d = Importer.load_ideas(FIXTURES / "ideas_partial" / "ch3.json")
    assert d["partial"] and len(d["items"]) == 1
    imp = Importer(st, thesis_copy / "chapters", FIXTURES / "ideas_partial", log=logs.append)
    imp.import_ideas(3, "03.tex")
    assert [r["key"] for r in st.q("SELECT key FROM suggestions")] == ["Ivers2007"]
    assert any("partial" in x for x in logs)
    # a file that is not even started
    (tmp_path / "empty").mkdir()
    (tmp_path / "empty" / "ch3.json").write_text('{"chapter": 3, "ite')
    assert Importer.load_ideas(tmp_path / "empty" / "ch3.json")["items"] == []


def test_placeholder_key():
    assert placeholder_key({"authors": "Grünwald, A. and B. Other", "year": 1999}) == "Grunwald1999"
    assert placeholder_key({"authors": "Ferrandi et al.", "year": 1991}) == "Ferrandi1991"
    assert placeholder_key({}) == "Anon"


def test_import_does_not_touch_tex(tmp_path, thesis_copy):
    before = {p.name: p.read_bytes() for p in (thesis_copy / "chapters").glob("*.tex")}
    st = Store(tmp_path / "db.sqlite")
    Importer(st, thesis_copy / "chapters", FIXTURES / "ideas_full", log=lambda *a: None).run(only=[1])
    after = {p.name: p.read_bytes() for p in (thesis_copy / "chapters").glob("*.tex")}
    assert before == after
    shutil.rmtree(tmp_path / "thesis", ignore_errors=True)
