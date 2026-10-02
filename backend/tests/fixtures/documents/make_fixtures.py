"""Generate the synthetic PDF fixtures used by tests/parser and tests/acquisition.

    py -m tests.fixtures.documents.make_fixtures      (from backend/)

All content is invented for testing; nothing is copied from a real publication.
The PDFs are committed so ordinary tests never depend on this script, but it is
kept so the fixtures can be regenerated deterministically (fixed creation dates).

    academic_paper.pdf      1 page  — ordinary paper prose (title, abstract, sections, 14.5%)
    report_with_tables.pdf  2 pages — report prose + a ruled table whose statistic ("14.5%")
                                       appears ONLY in the table
    multipage_stats.pdf     3 pages — statistic sentences spread across pages, page footers
    corrupt_truncated.pdf   the first 900 bytes of academic_paper.pdf
"""

from __future__ import annotations

from pathlib import Path

import pymupdf

HERE = Path(__file__).resolve().parent
FONT = "helv"
BODY = 11
HEADING = 15
TITLE = 18


def _para(page: pymupdf.Page, y: float, text: str, size: float = BODY, bold: bool = False) -> float:
    rect = pymupdf.Rect(72, y, 540, 760)
    font = "hebo" if bold else FONT
    used = page.insert_textbox(rect, text, fontsize=size, fontname=font, lineheight=1.35)
    # insert_textbox returns unused height; consumed = rect.height - unused
    consumed = rect.height - used
    return y + consumed + (size * 0.9)


def _table(page: pymupdf.Page, y: float, rows: list[list[str]], col_w: list[float]) -> float:
    x0 = 72
    row_h = 22
    shape = page.new_shape()
    for r, row in enumerate(rows):
        x = x0
        for c, cell in enumerate(row):
            rect = pymupdf.Rect(x, y + r * row_h, x + col_w[c], y + (r + 1) * row_h)
            shape.draw_rect(rect)
            # insert_text at a baseline point always renders (insert_textbox silently drops
            # text that does not fit).
            page.insert_text((x + 5, y + r * row_h + 15), cell, fontsize=BODY - 1, fontname="hebo" if r == 0 else FONT)
            x += col_w[c]
    shape.finish(color=(0, 0, 0), width=0.8)
    shape.commit()
    return y + len(rows) * row_h + 14


def _new_doc(title: str) -> pymupdf.Document:
    doc = pymupdf.open()
    doc.set_metadata({"title": title, "author": "SourceRoot test fixtures", "creationDate": "D:20260101000000Z",
                      "modDate": "D:20260101000000Z", "producer": "PyMuPDF (fixture generator)"})
    return doc


def academic_paper() -> bytes:
    doc = _new_doc("Dietary fibre intake and cardiometabolic risk in a synthetic cohort")
    page = doc.new_page()
    y = 72.0
    y = _para(page, y, "Dietary fibre intake and cardiometabolic risk in a synthetic cohort", TITLE, bold=True)
    y = _para(page, y, "A. Author, B. Author. Department of Invented Studies, Fixture University.", BODY)
    y = _para(page, y, "Abstract", HEADING, bold=True)
    y = _para(page, y,
              "Background: This fixture imitates the prose of an ordinary research article so that the parser "
              "can be tested without downloading a copyrighted paper. Methods: We describe a synthetic cohort of "
              "2,400 adults followed for 6 years. Results: Participants in the highest fibre quartile had a 14.5% "
              "lower risk of the composite outcome (hazard ratio 0.855, 95% CI 0.79 to 0.92) compared with the "
              "lowest quartile. Conclusions: None of these numbers describe real people; they exist to verify "
              "that statistics survive text extraction exactly.")
    y = _para(page, y, "1. Introduction", HEADING, bold=True)
    y = _para(page, y,
              "Observational studies frequently report relative risk reductions as percentages, and SourceRoot "
              "must be able to locate such a figure inside the body of a paper. The introduction of this fixture "
              "deliberately contains no statistic so that tests can distinguish the abstract from later sections. "
              "It also contains a hyphen-\nated word split across lines to exercise line joining.")
    y = _para(page, y, "2. Methods", HEADING, bold=True)
    y = _para(page, y,
              "Follow-up was 6.2 years on average. Outcomes were adjudicated by an invented committee. Analyses "
              "used Cox proportional hazards models with adjustment for age, sex and smoking status. The reported "
              "figure of 14.5% appears again here in the methods to make sure repeated numbers are preserved.")
    data = doc.tobytes(garbage=0, deflate=True)
    doc.close()
    return data


def report_with_tables() -> bytes:
    doc = _new_doc("Regional livestock emissions report (synthetic)")
    page = doc.new_page()
    y = 72.0
    y = _para(page, y, "Regional livestock emissions report (synthetic)", TITLE, bold=True)
    y = _para(page, y, "Executive summary", HEADING, bold=True)
    y = _para(page, y,
              "This synthetic report imitates a grey-literature assessment. Its headline share of emissions "
              "attributed to the sector is given only in Table 1 below, never in the running text, so a parser "
              "that drops tables would lose the statistic entirely. The prose here talks about methods, scope and "
              "regional coverage without repeating the key figure. Coverage spans four invented regions and the "
              "reference year is 2019. Totals are expressed in gigatonnes of carbon dioxide equivalent.")
    y = _para(page, y, "Table 1. Share of anthropogenic emissions by sector and population group (synthetic)", BODY)
    y = _table(page, y, [
        ["Population", "Share of emissions", "Emissions (Gt CO2-eq)"],
        ["Adults", "14.5%", "7.1"],
        ["Children", "3.2%", "1.6"],
        ["All groups", "17.7%", "8.7"],
    ], [150, 150, 168])
    y = _para(page, y,
              "Notes: percentages are shares of a synthetic global total of 49 Gt CO2-eq. Figures are rounded to "
              "one decimal place. The table is drawn with ruling lines so that line-based table detection can "
              "recover its rows and cells as structured data.")
    page2 = doc.new_page()
    y = 72.0
    y = _para(page2, y, "Regional breakdown", HEADING, bold=True)
    y = _para(page2, y,
              "The second page of this report carries a second, smaller table together with ordinary paragraphs. "
              "Regional numbers are again invented. Each region is listed with its cattle population in millions "
              "of head and its share of the sector total, which allows tests to check that tables on later pages "
              "are attributed to the correct page number.")
    y = _para(page2, y, "Table 2. Cattle population by region (synthetic)", BODY)
    y = _table(page2, y, [
        ["Region", "Cattle (million head)", "Share of sector total"],
        ["North", "120", "22%"],
        ["South", "310", "41%"],
        ["East", "95", "18%"],
        ["West", "105", "19%"],
    ], [150, 160, 158])
    y = _para(page2, y,
              "Closing remarks: this document exists to test structured extraction. It contains two ruled tables, "
              "several headings and enough prose per page to clear the scanned-document threshold used by the "
              "parser when deciding whether a PDF has real text.")
    data = doc.tobytes(garbage=0, deflate=True)
    doc.close()
    return data


def multipage_stats() -> bytes:
    doc = _new_doc("Multi-page statistical bulletin (synthetic)")
    pages = [
        ("Multi-page statistical bulletin (synthetic)", "Section 1: Overview",
         "This bulletin spreads its statistics over three pages so that page ordering and per-page attribution "
         "can be verified. On this first page the bulletin states that 62% of surveyed households reported "
         "access to broadband in 2023, an increase of 4.1 percentage points over 2021. The remainder of the page "
         "explains the sampling design: 5,000 households were drawn from an invented register using stratified "
         "random sampling, with response rate 71.3%."),
        (None, "Section 2: Health indicators",
         "The second page reports that the prevalence of the indicator among adults was 14.5% (95% CI 13.9 to "
         "15.1), while among children it was 3.2%. These invented figures are placed in the middle of a long "
         "paragraph deliberately. The page then continues with commentary on regional variation, noting that the "
         "highest prevalence was observed in the invented northern region and the lowest in the west, and that "
         "differences were statistically significant at the 5% level."),
        (None, "Section 3: Methods and limitations",
         "The third page describes limitations. Estimates are weighted to the invented population and rounded "
         "to one decimal place. Confidence intervals use a normal approximation. Because this document is a test "
         "fixture, none of the figures correspond to any real survey. The bulletin ends with a note that 1 in 7 "
         "respondents declined the follow-up interview, which corresponds to roughly 14.3% of the sample."),
    ]
    for index, (title, heading, body) in enumerate(pages, start=1):
        page = doc.new_page()
        y = 72.0
        if title:
            y = _para(page, y, title, TITLE, bold=True)
        y = _para(page, y, heading, HEADING, bold=True)
        y = _para(page, y, body)
        page.insert_text((290, 800), str(index), fontsize=9, fontname=FONT)     # bare page number footer
    data = doc.tobytes(garbage=0, deflate=True)
    doc.close()
    return data


def main() -> None:
    HERE.mkdir(parents=True, exist_ok=True)
    paper = academic_paper()
    (HERE / "academic_paper.pdf").write_bytes(paper)
    (HERE / "report_with_tables.pdf").write_bytes(report_with_tables())
    (HERE / "multipage_stats.pdf").write_bytes(multipage_stats())
    (HERE / "corrupt_truncated.pdf").write_bytes(paper[:900])
    for p in sorted(HERE.glob("*.pdf")):
        print(f"{p.name:28s} {p.stat().st_size:>7d} bytes")


if __name__ == "__main__":
    main()
