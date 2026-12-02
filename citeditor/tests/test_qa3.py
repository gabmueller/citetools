"""Regression tests for the problems found in QA round 3 of the feedback tracker (2026-11-28). All on temp copies."""
from __future__ import annotations

import json

from citeditor import feedback as fbmod
from citeditor.importer import Importer
from citeditor.store import Store
from conftest import FIXTURES, feedback_copy


def by_item(store) -> dict:
    return {f["item_id"]: f for f in store.feedback()}


def run_import(st, thesis_copy, fb):
    return Importer(st, thesis_copy / "chapters", FIXTURES / "ideas_full", log=lambda *a: None, feedback_dir=fb).run()


# ---------------------------------------------------------------------------------------------- stale cleanup
def test_removed_feedback_file_drops_untouched_items(tmp_path, thesis_copy):
    """A feedback file that is deleted altogether: its untouched items go, touched ones (status, response, linked
    comment) stay; an unreadable file is not treated as deleted."""
    st = Store(tmp_path / "db" / "citeditor.sqlite")
    fb = feedback_copy(tmp_path / "feedback")
    run_import(st, thesis_copy, fb)
    g = by_item(st)
    n_alice = sum(f["reviewer"] == "Alice" for f in g.values())
    st.set_feedback_status(g["R3-007"]["id"], "addressed")
    st.set_feedback_response(g["R3-009"]["id"], "Reworded.")
    st.add_comment("03.tex", g["R3-005"]["anchor"], "How?", g["R3-005"]["line_hint"], None, feedback_id=g["R3-005"]["id"])
    (fb / "renee_ch3.json").unlink()
    (fb / "alice_ch2.json").write_text("{not json")
    c = run_import(st, thesis_copy, fb)
    g2 = by_item(st)
    assert {k for k, f in g2.items() if f["reviewer"] == "Renée"} == {"R3-005", "R3-007", "R3-009"}
    assert sum(f["reviewer"] == "Alice" for f in g2.values()) == n_alice      # unreadable: kept as it was
    assert c["feedback:renee_ch3.json:removed_stale"] == 15
    # an empty feedback dir: every untouched item goes
    empty = tmp_path / "empty"
    empty.mkdir()
    run_import(st, thesis_copy, empty)
    assert set(by_item(st)) == {"R3-005", "R3-007", "R3-009"}


# ---------------------------------------------------------------------------------------------- API
def test_missing_body_fields_are_400(app_client):
    c, A = app_client, app_client.A
    fid = by_item(A.store)["R3-002"]["id"]
    for path in (f"/api/feedback/{fid}/status", f"/api/feedback/{fid}/reanchor", "/api/comments", "/api/notes"):
        r = c.post(path, json={})
        assert r.status_code == 400, (path, r.status_code, r.text)
        assert "missing field" in r.json()["detail"]
    assert c.post(f"/api/feedback/{fid}/status", json={"status": "bogus"}).status_code == 400
    assert c.post(f"/api/feedback/{fid}/status", json={"status": "discuss"}).status_code == 200


# ---------------------------------------------------------------------------------------------- CLI
def test_cli_show_without_guess_and_reviewer_without_accent(tmp_path, thesis_copy, capsys):
    st = Store(tmp_path / "db" / "citeditor.sqlite")
    fb = feedback_copy(tmp_path / "feedback")
    d = json.loads((fb / "renee_ch3.json").read_text())
    new = dict(next(it for it in d["items"] if it["id"] == "R3-007"), id="R3-099", category="style", page=20)
    new.pop("addressed_guess", None)
    new.pop("addressed_reason", None)
    d["items"].append(new)
    (fb / "renee_ch3.json").write_text(json.dumps(d, ensure_ascii=False))
    run_import(st, thesis_copy, fb)
    st.con.close()
    args = ["--db", str(tmp_path / "db" / "citeditor.sqlite"), "--tex-root", str(thesis_copy / "chapters")]
    fbmod.main(args + ["show", "R3-099"])
    o = capsys.readouterr().out
    assert "None" not in o and "()" not in o
    assert "- category: style · PDF p. 20\n" in o
    fbmod.main(args + ["show", "R3-007"])
    assert "· guess: " in capsys.readouterr().out
    for name in ("renee", "RENÉE", "Rene"):
        fbmod.main(args + ["list", "--reviewer", name, "--json"])
        js = json.loads(capsys.readouterr().out)
        assert len(js) == len(d["items"]) and {x["reviewer"] for x in js} == {"Renée"}, name
    fbmod.main(args + ["list", "--reviewer", "bob"])
    assert "no feedback items" in capsys.readouterr().out
