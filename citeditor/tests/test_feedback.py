"""Supervisor feedback: import + anchoring (also after edits), state persistence and restore, API, export, CLI."""
from __future__ import annotations

import json
import sqlite3

from citeditor import comments as comments_cli
from citeditor import feedback as fbmod
from citeditor.importer import Importer
from citeditor.segment import find_span
from citeditor.store import Store
from conftest import FIXTURES, feedback_copy

S07 = "The samples reported in this thesis are grown"
S05 = "As we will discuss subsequently, the flake width"


def by_item(store) -> dict:
    return {f["item_id"]: f for f in store.feedback()}


def fresh(tmp_path, thesis_copy, label="fresh"):
    st = Store(tmp_path / label / "citeditor.sqlite")
    fb = feedback_copy(tmp_path / label / "feedback")
    imp = Importer(st, thesis_copy / "chapters", FIXTURES / "ideas_full", log=lambda *a: None, feedback_dir=fb)
    return st, fb, imp


# ---------------------------------------------------------------------------------------------- import + anchoring
def test_import_anchors_items_and_is_idempotent(tmp_path, thesis_copy):
    st, fb, imp = fresh(tmp_path, thesis_copy)
    c = imp.run()
    real = json.loads((fb / "renee_ch3.json").read_text())
    n_real = len(real["items"])
    assert c["03.tex:feedback:inserted"] == n_real and c["02.tex:feedback:inserted"] == 3
    items = by_item(st)
    assert {f["reviewer"] for f in items.values()} == {"Renée", "Alice"}
    # chapter-level = no sentence; everything else anchored to a current sentence of the copy
    general = {k for k, f in items.items() if f["general"]}
    assert general == {it["id"] for it in real["items"] if not it.get("sentence_tex")} | {"A2-001"}
    loc = {f["item_id"]: f for f in fbmod.locate(st, thesis_copy / "chapters", st.feedback())}
    lost = {k for k, f in loc.items() if f["orphaned"]}
    assert lost == {"A2-003"}, lost
    assert loc["R3-007"]["sentence"].startswith(S07)
    assert loc["A2-002"]["current_line"] == 8
    # the marked span is found in the anchored sentence
    assert find_span(loc["R3-003"]["sentence"], items["R3-003"]["span"])
    assert find_span(loc["A2-002"]["sentence"], items["A2-002"]["span"])
    # idempotent
    st.con.close()
    st2 = Store(tmp_path / "fresh" / "citeditor.sqlite")
    c2 = Importer(st2, thesis_copy / "chapters", FIXTURES / "ideas_full", log=lambda *a: None, feedback_dir=fb).run()
    assert not any(k.endswith("feedback:inserted") for k in c2)
    assert len(st2.feedback()) == n_real + 3
    assert st2.meta_get("feedback_dir") == str(fb)


def test_reimport_keeps_user_state_and_refreshes_content(tmp_path, thesis_copy):
    st, fb, imp = fresh(tmp_path, thesis_copy)
    imp.run()
    f7 = by_item(st)["R3-007"]
    st.set_feedback_status(f7["id"], "addressed")
    st.set_feedback_response(f7["id"], "Rephrased: the setup grows the samples.")
    # the reviewer file changes: a comment is corrected, one untouched item and one touched item disappear
    d = json.loads((fb / "renee_ch3.json").read_text())
    for it in d["items"]:
        if it["id"] == "R3-007":
            it["comment"] = "You don't grow the samples (corrected)"
    d["items"] = [it for it in d["items"] if it["id"] not in ("R3-008",)]
    (fb / "renee_ch3.json").write_text(json.dumps(d))
    Importer(st, thesis_copy / "chapters", FIXTURES / "ideas_full", log=lambda *a: None, feedback_dir=fb).run()
    g = by_item(st)
    assert g["R3-007"]["status"] == "addressed" and g["R3-007"]["response"].startswith("Rephrased")
    assert g["R3-007"]["comment"].endswith("(corrected)")
    assert "R3-008" not in g                    # untouched and gone from the file: dropped
    assert json.loads(g["R3-007"]["history_json"])[-1]["status"] == ["open", "addressed"]
    # a touched item that disappears from the file is kept
    st.set_feedback_status(g["R3-005"]["id"], "discuss")
    d["items"] = [it for it in d["items"] if it["id"] != "R3-005"]
    (fb / "renee_ch3.json").write_text(json.dumps(d))
    Importer(st, thesis_copy / "chapters", FIXTURES / "ideas_full", log=lambda *a: None, feedback_dir=fb).run()
    assert by_item(st)["R3-005"]["status"] == "discuss"


def test_feedback_follows_edits(app_client):
    c, A = app_client, app_client.A
    text = (c.thesis / "chapters" / "03.tex").read_text()
    f7 = by_item(A.store)["R3-007"]
    f3 = by_item(A.store)["R3-003"]
    # 1. insert a paragraph above: same sentence, other line
    t1 = "A brand new opening sentence for testing purposes here.\n\n" + text
    seg = c.post("/api/segment", json={"name": "03.tex", "text": t1}).json()
    u = seg["units"][seg["feedback"][str(f7["id"])]["u"]]
    assert u["plain"].startswith(S07) and u["line"] == f7["line_hint"] + 2
    e3 = seg["feedback"][str(f3["id"])]
    assert e3["so"] and seg["units"][e3["u"]]["plain"][e3["sp"][0]:e3["sp"][1]] == "a test of the phonon Hall"
    gen = by_item(A.store)["R3-001"]
    assert seg["feedback"][str(gen["id"])] == {"u": None, "general": True}
    # 2. reword the sentence: fuzzy re-anchor, persisted with history; the linked comment follows
    cid = c.post(f"/api/feedback/{f7['id']}/ask", json={"text": "How to rephrase?"}).json()["id"]
    t2 = t1.replace("The samples reported in this thesis are grown", "The flakes reported in this thesis are grown", 1)
    seg = c.post("/api/segment", json={"name": "03.tex", "text": t2}).json()
    u = seg["units"][seg["feedback"][str(f7["id"])]["u"]]
    assert u["plain"].startswith("The flakes reported")
    g7 = A.store.feedback_item(f7["id"])
    assert g7["anchor"] == u["norm"] and "anchor_from" in g7["history_json"]
    assert A.store.comment(cid)["anchor"] == u["norm"]
    # 3. delete the sentence: orphaned
    t3 = "\n".join(ln for ln in t2.splitlines() if not ln.startswith("The flakes reported in this thesis"))
    seg = c.post("/api/segment", json={"name": "03.tex", "text": t3}).json()
    assert seg["feedback"][str(f7["id"])]["u"] is None
    # 4. undo (original text back): exact original anchor again
    seg = c.post("/api/segment", json={"name": "03.tex", "text": text}).json()
    u = seg["units"][seg["feedback"][str(f7["id"])]["u"]]
    assert u["plain"].startswith(S07)
    assert A.store.feedback_item(f7["id"])["anchor"] == u["norm"]


def test_orphan_attach(app_client):
    c, A = app_client, app_client.A
    f = by_item(A.store)["A2-003"]
    text = (c.thesis / "chapters" / "02.tex").read_text()
    seg = c.post("/api/segment", json={"name": "02.tex", "text": text}).json()
    assert seg["feedback"][str(f["id"])]["u"] is None
    u = seg["units"][5]
    assert c.post(f"/api/feedback/{f['id']}/reanchor", json={"anchor": u["norm"], "line": u["line"]}).json()["ok"]
    seg = c.post("/api/segment", json={"name": "02.tex", "text": text}).json()
    assert seg["feedback"][str(f["id"])]["u"] == 5


# ---------------------------------------------------------------------------------------------- state + restore
def test_state_export_and_restore(tmp_path, thesis_copy):
    st, fb, imp = fresh(tmp_path, thesis_copy)
    imp.run()
    f = by_item(st)["R3-010"]
    st.set_feedback_status(f["id"], "discuss")
    st.set_feedback_status(f["id"], "addressed")
    st.set_feedback_response(f["id"], "Added a sentence on fabrication tolerances.")
    cid = st.add_comment(f["chapter_file"], f["anchor"], "Is that enough?", f["line_hint"], f["span"],
                         feedback_id=f["id"])
    st.reply_comment(cid, "Yes, add one more on currents.")
    state = json.loads(st.export_path.read_text())
    ent = next(x for x in state["feedback"] if x["fid"] == f["fid"])
    assert ent["status"] == "addressed" and ent["response"].startswith("Added")
    assert next(x for x in state["comments"] if x["id"] == cid)["feedback_ref"] == f["fid"]
    # delete the sqlite, keep user_state.json: the next import restores everything
    st.con.close()
    for p in (tmp_path / "fresh").glob("citeditor.sqlite*"):
        p.unlink()
    st2 = Store(tmp_path / "fresh" / "citeditor.sqlite")
    c = Importer(st2, thesis_copy / "chapters", FIXTURES / "ideas_full", log=lambda *a: None, feedback_dir=fb).run()
    assert c["restored_feedback"] >= 1
    g = by_item(st2)["R3-010"]
    assert g["status"] == "addressed" and g["response"].startswith("Added")
    assert [h["status"] for h in json.loads(g["history_json"]) if "status" in h] == [["open", "discuss"],
                                                                                    ["discuss", "addressed"]]
    cm = next(x for x in st2.comments() if x["text"] == "Is that enough?")
    assert cm["feedback_id"] == g["id"] and cm["reply"].startswith("Yes")
    assert by_item(st2)["R3-011"]["status"] == "open"


def test_old_database_is_migrated(tmp_path):
    p = tmp_path / "old" / "citeditor.sqlite"
    p.parent.mkdir()
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE comments (id INTEGER PRIMARY KEY, chapter_file TEXT, anchor TEXT, line_hint REAL, "
                "span TEXT, suggestion_id INTEGER, text TEXT, status TEXT DEFAULT 'open', created TEXT, reply TEXT, "
                "reply_by TEXT, replied TEXT)")
    con.execute("INSERT INTO comments (chapter_file, anchor, text) VALUES ('03.tex', 'a b c', 'old one')")
    con.commit()
    con.close()
    st = Store(p)
    assert st.comments()[0]["feedback_id"] is None and st.comments()[0]["text"] == "old one"
    st.add_comment("03.tex", "x", "new", feedback_id=None)
    assert st.feedback() == []
    st.con.close()


# ---------------------------------------------------------------------------------------------- API
def test_api_feedback(app_client):
    c, A = app_client, app_client.A
    r = c.get("/api/feedback").json()
    assert r["reviewers"] == ["Alice", "Renée"]
    assert r["counts"]["total"] == len(r["items"]) and r["counts"]["open"] == len(r["items"])
    assert {"general", "typo", "wording"} <= set(r["categories"])
    d = c.get("/api/data", params={"name": "03.tex"}).json()
    f5 = next(f for f in d["feedback"] if f["item_id"] == "R3-005")
    assert f5["has_image"] and f5["comment"].startswith("Not sure with this statement")
    assert "source_path" not in f5 and isinstance(f5["thread"], list)
    fid = f5["id"]
    # status + history
    r = c.post(f"/api/feedback/{fid}/status", json={"status": "discuss"}).json()
    assert r["item"]["status"] == "discuss" and r["item"]["history"][-1]["status"] == ["open", "discuss"]
    assert c.post(f"/api/feedback/{fid}/status", json={"status": "done"}).status_code == 400
    assert c.post("/api/feedback/99999/status", json={"status": "open"}).status_code == 404
    # response note
    assert c.put(f"/api/feedback/{fid}/response", json={"text": "Will add cooling numbers."}).json()["ok"]
    assert A.store.feedback_item(fid)["response"] == "Will add cooling numbers."
    st = json.loads((A.store.path.parent / "user_state.json").read_text())
    assert any(x["fid"].endswith(":R3-005") and x["status"] == "discuss" for x in st["feedback"])
    # image and PDF routes
    img = c.get(f"/api/feedback/{fid}/image")
    assert img.status_code == 200 and img.content[:4] == b"\x89PNG"
    pdf = c.get(f"/api/feedback/{fid}/pdf")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    a2 = by_item(A.store)["A2-002"]
    assert c.get(f"/api/feedback/{a2['id']}/image").status_code == 404
    assert c.get(f"/api/feedback/{a2['id']}/pdf").status_code == 404
    # filter by chapter
    assert {f["chapter_file"] for f in c.get("/api/feedback", params={"name": "02.tex"}).json()["items"]} == {"02.tex"}


def test_ask_claude_comment_cli_and_inbox(app_client, capsys):
    c, A = app_client, app_client.A
    f5 = by_item(A.store)["R3-005"]
    gen = by_item(A.store)["R3-001"]
    cid = c.post(f"/api/feedback/{f5['id']}/ask", json={"text": "Which paper is Ilse's?"}).json()["id"]
    cg = c.post(f"/api/feedback/{gen['id']}/ask", json={}).json()["id"]
    cm = A.store.comment(cid)
    assert cm["feedback_id"] == f5["id"] and cm["anchor"] == f5["anchor"] and cm["span"] == f5["span"]
    assert "how could I address this" in A.store.comment(cg)["text"]
    db = str(A.store.path)
    comments_cli.main(["--db", db, "--tex-root", str(c.thesis / "chapters"), "list", "--open"])
    out = capsys.readouterr().out
    assert "Supervisor feedback R3-005 from Renée" in out and "Cooling stages for example" in out
    assert "Which paper is Ilse's?" in out and S05 in out
    assert "chapter-level" in out and "ORPHANED" not in out.split(f"## Comment #{cg}")[1].split("\n")[0]
    comments_cli.main(["--db", db, "--tex-root", str(c.thesis / "chapters"), "list", "--json"])
    js = json.loads(capsys.readouterr().out)
    j = next(x for x in js if x["id"] == cid)
    assert j["feedback"]["item_id"] == "R3-005" and j["feedback"]["reviewer"] == "Renée"
    inbox = (A.store.path.parent / "comments_inbox.md").read_text()
    assert "Supervisor feedback R3-005" in inbox
    comments_cli.main(["--db", db, "reply", str(cid), "Probably Brandt et al. 2016 (source comparison)."])
    d = c.get("/api/data", params={"name": "03.tex"}).json()
    rep = next(x for x in d["comments"] if x["id"] == cid)
    assert rep["status"] == "answered" and rep["reply"].startswith("Probably") and rep["feedback_id"] == f5["id"]
    ov = next(x for x in c.get("/api/feedback").json()["items"] if x["id"] == f5["id"])
    assert ov["comments"] == {"n": 1, "open": 0, "answered": 1}


# ---------------------------------------------------------------------------------------------- export + CLI
def test_export_md_and_cli(app_client, capsys):
    c, A = app_client, app_client.A
    items = by_item(A.store)
    c.post(f"/api/feedback/{items['R3-007']['id']}/status", json={"status": "addressed"})
    c.put(f"/api/feedback/{items['R3-007']['id']}/response", json={"text": "Now: 'The setup grows the samples.'"})
    c.post(f"/api/feedback/{items['R3-008']['id']}/status", json={"status": "wont_fix"})
    c.post(f"/api/feedback/{items['R3-001']['id']}/status", json={"status": "discuss"})
    r = c.post("/api/feedback/export").json()
    path = A.store.path.parent / "feedback_status.md"
    assert r["path"] == str(path) and path.read_text() == r["text"]
    md = r["text"]
    assert "## Renée: Chapter 3 (03.tex)" in md and "## Alice: Chapter 2 (02.tex)" in md
    assert md.index("## Alice") < md.index("## Renée")          # chapter order
    tim = md[md.index("## Renée"):]
    heads = [ln for ln in tim.splitlines() if ln.startswith("### ")]
    assert heads[0] == "### Chapter-level"
    assert heads[1:] == ["### Layered Crystal Preparation", "### Vapour deposition as sample source",
                         "### Strain engineering protocols", "### Contribution: transport control and optimization"]
    assert "- **R3-007** (p. 20, wording, line 18): **addressed**" in tim
    assert "  - Response: Now: 'The setup grows the samples.'" in tim
    assert "**R3-008** (p. 20, wording, line 22): **won't fix**" in tim
    assert "**R3-001** (p. 19, general): **to discuss**" in tim
    assert "### Not found in the current text" in md[md.index("## Alice"):md.index("## Renée")]
    assert tim.index("R3-007") < tim.index("R3-008") < tim.index("R3-018")
    # CLI
    db = str(A.store.path)
    out = A.store.path.parent / "cli_export.md"
    fbmod.main(["--db", db, "--tex-root", str(c.thesis / "chapters"), "export", "--out", str(out)])
    assert "**addressed**" in out.read_text()
    fbmod.main(["--db", db, "--tex-root", str(c.thesis / "chapters"), "list", "--status", "addressed"])
    o = capsys.readouterr().out
    assert "Feedback R3-007" in o and "R3-008" not in o
    fbmod.main(["--db", db, "--tex-root", str(c.thesis / "chapters"), "status", "R3-009", "discuss"])
    fbmod.main(["--db", db, "--tex-root", str(c.thesis / "chapters"), "respond", "A2-002", "Specified."])
    assert by_item(A.store)["R3-009"]["status"] == "discuss" and by_item(A.store)["A2-002"]["response"] == "Specified."
    capsys.readouterr()
    fbmod.main(["--db", db, "--tex-root", str(c.thesis / "chapters"), "list", "--reviewer", "alice", "--json"])
    js = json.loads(capsys.readouterr().out)
    assert {x["item_id"] for x in js} == {"A2-001", "A2-002", "A2-003"}


def test_reimport_route_uses_stored_feedback_dir(app_client):
    c, A = app_client, app_client.A
    f = by_item(A.store)["R3-012"]
    c.post(f"/api/feedback/{f['id']}/status", json={"status": "addressed"})
    n = len(A.store.feedback())
    c.post("/api/import").json()
    # the fixture feedback dir (stored at import) is used again: same items, the second reviewer is still there
    assert len(A.store.feedback()) == n and by_item(A.store)["A2-001"]
    assert by_item(A.store)["R3-012"]["status"] == "addressed"
