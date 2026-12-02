"""Render out/ch<N>_citations.csv as a PDF (landscape A4): overview table + one block per sentence.
usage: REFENGINE_CHAPTER=N uv run --with reportlab python s9b_pdf.py [csv] [pdf]
"""
import csv
import sys
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import KeepTogether, LongTable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from lib import CFG, CH, CH_TITLE, OUT, PREFIX, chapter_tex

src = sys.argv[1] if len(sys.argv) > 1 else str(OUT / f"{PREFIX}_citations.csv")
dst = sys.argv[2] if len(sys.argv) > 2 else str(OUT / f"{PREFIX}_citations.pdf")
pdfmetrics.registerFont(TTFont("U", "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"))
P = lambda size=7.5, **kw: ParagraphStyle("p", fontName="U", fontSize=size, leading=size * 1.25, **kw)
body, small, head = P(), P(6.5, textColor=colors.HexColor("#444444")), P(8, textColor=colors.white)
h1, h2 = P(15, spaceAfter=6), P(9.5, spaceBefore=8, spaceAfter=3, textColor=colors.HexColor("#1a3c6e"))
COL = {"supports": "#e6f4ea", "review": "#e8f0fe", "caveat": "#fff8e1", "differs": "#ffe2b8", "check sentence": "#f9c9c9",
       "qualifies": "#fff4d6", "no citation": "#f2f2f2"}
GREEN, RED = "#1b7a3d", "#b3261e"


def para(text, style=body):
    return Paragraph(escape(str(text or "")).replace("\n", " "), style)


rows = list(csv.DictReader(open(src)))
by_line, order = {}, []
for r in rows:
    if r["line"] not in by_line:
        order.append(r["line"])
    by_line.setdefault(r["line"], []).append(r)
n_here = sum(r["in_tex"] == "cited here" for r in rows)
n_check = len({r["line"] for r in rows if r["qual"] == "check sentence"})

story = [Paragraph(f"Citation suggestions for chapter {CH} — {CH_TITLE}", h1),
         para(f"Line numbers are those of the current chapters/{chapter_tex().name}; '(was N)' is the line at the time of the literature "
              "matching. 'Recommended' = references the reviewer would cite at this sentence: ✓ already cited in the sentence, "
              "+ still to add. Verdicts: supports · review (general reference) · qualifies, split into caveat (the sentence "
              "holds; the paper adds a condition or detail), differs (other numbers, another regime or an alternative route; the "
              "sentence is too general) and check sentence (the sentence as written is not covered by the source or is probably "
              f"wrong). {n_check} sentences carry 'check sentence'. {n_here} suggested references are already cited in their "
              "sentence. Quotes are literal from the PDF (page given). PDF files: refengine data/pdf/<key>.pdf.",
              small), Spacer(1, 6), Paragraph("Overview", h2)]

W = landscape(A4)[0] - 24 * mm
base = [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1a3c6e")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#bbbbbb")), ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]
data = [[Paragraph(t, head) for t in ("line", "sentence", "recommended", "in text", "flags")]]
styles = list(base)
for i, line in enumerate(order, start=1):
    rs = by_line[line]
    rec = rs[0]["recommended"]
    if rec:
        here = {r["key"] for r in rs if r["in_tex"] == "cited here"}
        cite = ", ".join(f"<font color='{GREEN}'>✓ {escape(k)}</font>" if k in here else f"+ {escape(k)}" for k in rec.split(", "))
    else:
        cite = "— no citation needed" if not any(r["key"] for r in rs) or rs[0]["verdict"] == "no citation" else "— see details"
    flags = rs[0]["flags"].replace("⚠ ", "")
    data.append([para(rs[0]["line_label"]), para(rs[0]["statement"]), Paragraph(cite, body), para(rs[0]["status_in_text"], small),
                 para(flags)])
    worst = next((q for q in ("check sentence", "differs", "caveat") if any(r["qual"] == q for r in rs)), None)
    if worst:
        styles.append(("BACKGROUND", (4, i), (4, i), colors.HexColor(COL[worst])))
    if rs[0]["status_in_text"].startswith("all cited"):
        styles.append(("BACKGROUND", (3, i), (3, i), colors.HexColor("#e6f4ea")))
cw = [17 * mm, 0, 62 * mm, 30 * mm, 34 * mm]
cw[1] = W - sum(cw)
story.append(LongTable(data, colWidths=cw, repeatRows=1, style=TableStyle(styles)))
story += [PageBreak(), Paragraph("Details", h1)]

cw = [24 * mm, 31 * mm, 76 * mm, 0, 27 * mm]
cw[3] = W - sum(cw)
sec = None
for line in order:
    rs = by_line[line]
    if rs[0]["section"] != sec:
        sec = rs[0]["section"]
        story.append(Paragraph(escape(sec), P(12, spaceBefore=10, spaceAfter=2)))
    extra = f" <font color='#777777'>[{escape(rs[0]['sentence_status'])} since matching]</font>" if rs[0]["sentence_status"] != "unchanged" else ""
    block = [Paragraph(f"<b>Line {escape(rs[0]['line_label'])}</b> — {escape(rs[0]['statement'])}{extra}", h2)]
    if not any(r["key"] for r in rs):
        block.append(para("No citation needed. " + rs[0]["comment"], small))
        story.append(KeepTogether(block))
        continue
    data = [[Paragraph(t, head) for t in ("verdict", "cite key", "comment", "quote (page)", "PDF")]]
    st = list(base)
    for i, r in enumerate([r for r in rs if r["key"]], start=1):
        key = f"<u>{escape(r['key'])}</u><br/>recommended" if r["rec"] == "True" else escape(r["key"])
        if r["in_tex"] == "cited here":
            key += f"<br/><font color='{GREEN}'>✓ cited here</font>"
        elif r["in_tex"]:
            key += "<br/><font color='#777777'>cited elsewhere</font>"
        pdf = f"{r['key']}.pdf ({r['version']})" if r["pdf"].startswith("data/") else "PDF MISSING — quote from abstract"
        quote = r["quote"] + (f" (p. {r['page']})" if r["page"] else "")
        verdict = (f"{r['verdict']}:<br/><b>{escape(r['qual'])}</b>" if r["qual"] else escape(r["verdict"])) + f" ({r['confidence']})"
        data.append([Paragraph(verdict, body), Paragraph(key, body), para(r["comment"]),
                     para("“" + quote + "”" if r["quote"] else ""), para(pdf, small)])
        st.append(("BACKGROUND", (0, i), (0, i), colors.HexColor(COL.get(r["qual"] or r["verdict"], "#ffffff"))))
    block.append(LongTable(data, colWidths=cw, repeatRows=1, style=TableStyle(st)))
    story += block


def footer(canvas, doc):
    canvas.setFont("U", 6.5)
    canvas.setFillColor(colors.grey)
    canvas.drawString(12 * mm, 6 * mm, f"Chapter {CH} citation suggestions — {CFG.get('refengine.pdf_footer')}")
    canvas.drawRightString(landscape(A4)[0] - 12 * mm, 6 * mm, f"page {doc.page}")


SimpleDocTemplate(dst, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm, topMargin=10 * mm,
                  bottomMargin=11 * mm, title=f"Chapter {CH} citation suggestions").build(story, onFirstPage=footer,
                                                                                         onLaterPages=footer)
print("written", dst)
