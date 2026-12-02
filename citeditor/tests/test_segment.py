from citeditor.segment import find_span, norm, segment, unit_at


def plains(t):
    return [u.plain for u in segment(t)]


def test_abbreviations_do_not_split():
    t = ("We use e.g. lasers, i.e. coherent light, as in Fig. 2 and Eq. 3 of Ref. 4 and Sec. 5. "
         "Ferrandi et al. showed this, cf. the review, vs. the other, resp. both. Next sentence starts here.")
    p = plains(t)
    assert len(p) == 3, p   # "Sec. 5." ends the first sentence (number + period + capital)
    assert p[1].startswith("Ferrandi et al. showed this, cf. the review, vs. the other, resp. both.")
    assert p[2] == "Next sentence starts here."


def test_decimals_and_initials():
    p = plains("A value of 0.40 m and 3.5 s was used by A. Einstein in 1905. Then it ended.")
    assert p == ["A value of 0.40 m and 3.5 s was used by A. Einstein in 1905.", "Then it ended."]


def test_cites_removed_and_recorded():
    t = "As shown before~\\cite{A2020,B2021}. Ferrandi et al.~\\cite{K1991} showed it~\\citep[p.~3]{C}. Last one."
    us = segment(t)
    assert [u.plain for u in us] == ["As shown before.", "Ferrandi et al. showed it.", "Last one."]
    assert us[0].cites == ["A2020", "B2021"]
    assert us[1].cites == ["K1991", "C"]
    assert "cite" not in us[1].norm


def test_tilde_cite_does_not_split_after_abbrev():
    us = segment("This follows e.g.~\\cite{X} from theory. Second.")
    assert len(us) == 2 and us[0].cites == ["X"]


def test_comments_skipped():
    t = "First sentence here.\n% A comment. With Sentences.\nSecond sentence 50\\% here. % trailing comment\nThird.\n"
    p = plains(t)
    assert p == ["First sentence here.", "Second sentence 50% here.", "Third."]


def test_math_environments_skipped_inline_kept():
    t = ("The phase reads\n\\begin{equation}\n  \\Delta\\phi = k a T^2. \\label{eq:x}\n\\end{equation}\n"
         "Here $T$ is the time and \\qty{10}{\\pico\\kelvin} the energy.\n\\begin{align*}x=1\\end{align*}\nEnd.")
    us = segment(t)
    assert [u.plain for u in us] == ["The phase reads", "Here T is the time and 10 pK the energy.", "End."]
    assert all("label" not in u.plain and "phi" not in u.plain for u in us)


def test_items_and_captions():
    t = ("Intro text before the list:\n\\begin{itemize}\n  \\item First item about atoms\n"
         "  \\item[b)] Second item about light~\\cite{L}\n\\end{itemize}\n"
         "\\begin{figure}[htp]\n\\centering\n\\includegraphics[width=0.5\\textwidth]{fig.pdf}\n"
         "\\caption{Some caption. With two sentences.\\label{fig:a}}\n\\end{figure}\nAfter the figure.")
    us = segment(t)
    kinds = [(u.kind, u.plain) for u in us]
    assert kinds == [("sentence", "Intro text before the list:"), ("item", "First item about atoms"),
                     ("item", "Second item about light"), ("caption", "Some caption."),
                     ("caption", "With two sentences."), ("sentence", "After the figure.")]
    assert us[2].cites == ["L"]


def test_textcolor_heading_and_line_numbers():
    t = "Line one.\n\n\\textcolor{pink}{\\textbf{\\cite{OwnB2024} Dual species:}} The dynamics are hard. More here.\n"
    us = segment(t)
    assert [(u.kind, u.plain, u.line) for u in us] == [
        ("sentence", "Line one.", 1), ("heading", "Dual species:", 3), ("sentence", "The dynamics are hard.", 3),
        ("sentence", "More here.", 3)]
    assert us[1].cites == ["OwnB2024"]


def test_offsets_round_trip_real_chapters(thesis_copy):
    n = 0
    for p in sorted((thesis_copy / "chapters").glob("*.tex")):
        t = p.read_text()
        us = segment(t)
        assert len(us) > 20
        for u in us:
            assert 0 <= u.start < u.end <= len(t)
            assert len(u.omap) == len(u.plain)
            assert u.start == u.omap[0][0] and u.end == u.omap[-1][1]
            for ch, (a, b) in zip(u.plain, u.omap):
                if b - a == 1 and ch != " ":
                    assert t[a] == ch, (p.name, u.line, ch, t[a])
                    n += 1
            assert "\\cite" not in u.plain and "%" not in u.plain.replace("\\%", "") or "%" in t[u.start:u.end]
            # line numbers point to the raw text
            assert t.count("\n", 0, u.start) + 1 == u.line
    assert n > 2000


def test_real_chapter_units(thesis_copy):
    t = (thesis_copy / "chapters" / "03.tex").read_text()
    us = segment(t)
    # commented lines never show up, equations are skipped
    assert not any("Maybe mention rotation" in u.plain for u in us)
    assert not any("begin{align" in u.plain for u in us)
    u = next(u for u in us if u.plain.startswith("The samples reported in this thesis"))
    assert u.cites == ["Hollis2001", "Brandt2016", "OwnA2023", "OwnB2024", "OwnC2025"]
    assert u.plain.endswith("through plasma etching.")


def test_norm_and_find_span():
    assert norm("The bridge's ~\\cite{x} size, 3.5 µm!") == "the bridge s size 3 5 \u03bcm"  # NFKC: micro sign -> greek mu
    plain = "Flakes in dilution refrigerators (DRs) are cold."
    assert find_span(plain, "dilution refrigerators") == (10, 32)
    assert find_span(plain, "Dilution  Refrigerators") == (10, 32)
    assert find_span(plain, "not there") is None


def test_unit_at():
    t = "One two three.\nFour five six. Seven eight."
    us = segment(t)
    assert unit_at(us, 0).plain == "One two three."
    assert unit_at(us, t.index("Seven") + 2).plain == "Seven eight."
