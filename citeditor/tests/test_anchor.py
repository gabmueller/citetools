"""Anchoring across edits, using the imported suggestions on a temp copy of chapter 3."""
from citeditor.anchor import resolve, similarity
from citeditor.segment import segment

S1 = "The samples reported in this thesis are grown via a chemical vapour deposition setup"


def unit_of(app, name, text, sid):
    units, m = app.compute(name, text)
    e = m["suggestions"][sid]
    return (units[e["u"]] if e["u"] is not None else None), e


def setup(app_client):
    A = app_client.A
    text = (app_client.thesis / "chapters" / "03.tex").read_text()
    units = segment(text)
    u = next(u for u in units if u.plain.startswith(S1))
    sid = A.store.q("SELECT id FROM suggestions WHERE chapter_file='03.tex' AND anchor=? AND source='review'",
                    (u.norm,))[0]["id"]
    return A, text, u, sid


def test_exact_and_insert_line_above(app_client):
    A, text, u, sid = setup(app_client)
    v, e = unit_of(A, "03.tex", text, sid)
    assert v.norm == u.norm and v.line == u.line
    text2 = "% a new comment line\nA brand new sentence at the very top of the chapter here.\n" + text
    v, e = unit_of(A, "03.tex", text2, sid)
    assert v.norm == u.norm and v.line == u.line + 2
    assert A.store.suggestion(sid)["anchor_line_hint"] == u.line + 2


def test_reword_follows_fuzzily_and_keeps_history(app_client):
    A, text, u, sid = setup(app_client)
    raw = text[u.start:u.end]
    text2 = text.replace(raw, raw.replace("are grown", "are synthesised"))
    v, e = unit_of(A, "03.tex", text2, sid)
    assert v is not None and "are synthesised" in v.plain
    s = A.store.suggestion(sid)
    assert s["anchor"] == v.norm
    assert '"anchor_from"' in s["history_json"] and u.norm in s["history_json"]
    # second pass: now an exact match
    v2, _ = unit_of(A, "03.tex", text2, sid)
    assert v2.norm == v.norm


def test_split_sentence_follows_one_half(app_client):
    A, text, u, sid = setup(app_client)
    raw = text[u.start:u.end]
    k = raw.index(" through plasma")
    text2 = text.replace(raw, raw[:k] + ". It works through plasma" + raw[k + len(" through plasma"):])
    v, e = unit_of(A, "03.tex", text2, sid)
    assert v is not None
    assert v.plain.startswith("The samples reported") or v.plain.startswith("It works through")


def test_delete_sentence_orphans(app_client):
    A, text, u, sid = setup(app_client)
    text2 = text[:u.start] + text[u.end:]
    v, e = unit_of(A, "03.tex", text2, sid)
    assert v is None and e["u"] is None
    # restore the sentence: exact match again
    v, e = unit_of(A, "03.tex", text, sid)
    assert v is not None and v.norm == u.norm


def test_span_fallback_marker(app_client):
    A = app_client.A
    text = (app_client.thesis / "chapters" / "03.tex").read_text()
    sid = A.store.q("SELECT id FROM suggestions WHERE chapter_file='03.tex' AND source='ideas' AND "
                    "span='dilution refrigerators'")[0]["id"]
    units, m = A.compute("03.tex", text)
    e = m["suggestions"][sid]
    assert e["so"] is True and text[e["sr"][0]:e["sr"][1]] == "dilution refrigerators"
    text2 = text.replace("dilution refrigerators", "cryo stages")
    units, m = A.compute("03.tex", text2)
    e = m["suggestions"][sid]
    assert e["u"] is not None and e["so"] is False


def test_similarity_and_tie_break_by_line():
    a = "the quick brown fox jumps over the lazy dog near the river"
    assert similarity(a, a) == 1.0
    assert similarity(a, "the quick brown fox jumps over the lazy cat near the river") > 0.9
    assert similarity(a, "completely different words in this sentence here") < 0.5
    t = "The same sentence appears here.\nOther text.\nThe same sentence appears here.\n"
    us = segment(t)
    m = resolve([("the same sentence appears here", 3)], us)
    assert next(iter(m.values())).unit.line == 3
