"""Cite merging must not change what an existing citation says (review finding: keys were added to
\\citep[p.~3]{A}, \\nocite{A} and \\textcite{A})."""
from citeditor.cite import apply, cite_after_span, cite_at_cursor, cite_at_end
from citeditor.segment import segment


def run(text, fn, *args):
    u = segment(text)[0]
    return apply(text, fn(text, u, *args))


def test_end_does_not_merge_into_cite_with_postnote():
    assert run("Flakes cool in vacuum~\\citep[p.~3]{A}.", cite_at_end, ["K"]) == \
        "Flakes cool in vacuum~\\citep[p.~3]{A}~\\cite{K}."


def test_end_does_not_merge_into_nocite():
    assert run("Flakes cool in vacuum~\\nocite{A}.", cite_at_end, ["K"]) == \
        "Flakes cool in vacuum~\\nocite{A}~\\cite{K}."


def test_cursor_inside_textcite_puts_a_new_cite_after_it():
    t = "As \\textcite{A} showed, flakes cool."
    u = segment(t)[0]
    assert apply(t, cite_at_cursor(t, u, ["K"], t.index("{A") + 1)) == "As \\textcite{A}~\\cite{K} showed, flakes cool."


def test_plain_parenthetical_cites_still_merge():
    assert run("Flakes cool~\\citep{A}.", cite_at_end, ["K"]) == "Flakes cool~\\citep{A,K}."
    assert run("Flakes cool~\\parencite{A}.", cite_at_end, ["K"]) == "Flakes cool~\\parencite{A,K}."
    assert run("Flakes cool~\\cite{A}.", cite_at_end, ["K"]) == "Flakes cool~\\cite{A,K}."


def test_key_already_in_a_non_mergeable_cite_is_noop():
    t = "Flakes cool in vacuum~\\citep[p.~3]{K}."
    assert cite_at_end(t, segment(t)[0], ["K"]) is None

