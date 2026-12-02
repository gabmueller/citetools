from citeditor.cite import apply, cite_after_span, cite_at_cursor, cite_at_end
from citeditor.segment import segment


def run(text, fn, *args):
    u = segment(text)[0]
    return apply(text, fn(text, u, *args))


def test_end_without_cite():
    assert run("Atoms are cold.", cite_at_end, ["K1"]) == "Atoms are cold~\\cite{K1}."


def test_end_multiple_keys_in_order_and_question_mark():
    assert run("Are atoms cold?", cite_at_end, ["B", "A", "B"]) == "Are atoms cold~\\cite{B,A}?"


def test_end_merge_existing_cite():
    assert run("Atoms are cold~\\cite{A}.", cite_at_end, ["B"]) == "Atoms are cold~\\cite{A,B}."
    assert run("Atoms are cold \\cite{A}.", cite_at_end, ["B"]) == "Atoms are cold \\cite{A,B}."


def test_end_already_cited_is_noop():
    t = "Atoms are cold~\\cite{A,B}."
    u = segment(t)[0]
    assert cite_at_end(t, u, ["B"]) is None


def test_end_cite_after_period_is_merged():
    assert run("Atoms are cold.~\\cite{A} Next.", cite_at_end, ["B"]) == "Atoms are cold.~\\cite{A,B} Next."


def test_end_space_before_period_and_no_punctuation():
    assert run("Atoms are cold .", cite_at_end, ["K"]) == "Atoms are cold~\\cite{K}."
    assert run("A heading without period", cite_at_end, ["K"]) == "A heading without period~\\cite{K}"


def test_end_second_sentence_on_line():
    t = "First one here. Second one here."
    u = segment(t)[1]
    assert apply(t, cite_at_end(t, u, ["K"])) == "First one here. Second one here~\\cite{K}."


def test_end_with_inline_math_and_units():
    t = "Energies of $3/2 k_B \\cdot \\qty{10}{\\pico\\kelvin}$."
    assert run(t, cite_at_end, ["X"]) == "Energies of $3/2 k_B \\cdot \\qty{10}{\\pico\\kelvin}$~\\cite{X}."


def test_after_span():
    t = "Tests use heater lines for power, resistive sensors for temperature and stamps for transfer."
    assert run(t, cite_after_span, ["KB"], "heater lines") == \
        "Tests use heater lines~\\cite{KB} for power, resistive sensors for temperature and stamps for transfer."
    assert run(t, cite_after_span, ["SM"], "resistive sensors for temperature") == \
        "Tests use heater lines for power, resistive sensors for temperature~\\cite{SM} and stamps for transfer."


def test_after_span_merges_and_leaves_formatting_group():
    t = "We use \\textit{heater lines}~\\cite{A} and lasers in this work."
    assert run(t, cite_after_span, ["B"], "heater lines") == "We use \\textit{heater lines}~\\cite{A,B} and lasers in this work."
    t2 = "We use \\textit{heater lines} and lasers in this work."
    assert run(t2, cite_after_span, ["B"], "heater lines") == "We use \\textit{heater lines}~\\cite{B} and lasers in this work."


def test_after_span_at_sentence_end_behaves_like_end():
    t = "Atoms are cold in traps."
    assert run(t, cite_after_span, ["B"], "in traps") == "Atoms are cold in traps~\\cite{B}."


def test_after_span_missing_raises():
    t = "Atoms are cold."
    u = segment(t)[0]
    try:
        cite_after_span(t, u, ["B"], "lasers")
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_at_cursor():
    t = "Atoms are cold and hot."
    u = segment(t)[0]
    pos = t.index(" and")
    assert apply(t, cite_at_cursor(t, u, ["C"], pos)) == "Atoms are cold~\\cite{C} and hot."
    t2 = "Atoms~\\cite{A} are cold."
    u2 = segment(t2)[0]
    assert apply(t2, cite_at_cursor(t2, u2, ["C"], t2.index("{A") + 1)) == "Atoms~\\cite{A,C} are cold."
