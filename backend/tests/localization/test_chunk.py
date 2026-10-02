"""pipeline/chunk.py: structure-aware passages, not blind character windows."""

from __future__ import annotations

from sourceroot.numbers import extract_numeric_facts
from sourceroot.parsing import parse_bytes
from sourceroot.parsing.models import ParsedDocument
from sourceroot.pipeline.chunk import (
    HEADER_FOOTER_REPEATS,
    MAX_PASSAGE_CHARS,
    MIN_MERGE_CHARS,
    chunk,
)

from tests.localization.conftest import parsed_doc


def test_paragraph_becomes_a_passage_with_section_and_page():
    doc = parsed_doc([
        ("heading", "Greenhouse gas emissions"),
        ("paragraph", "Livestock supply chains account for 14.5 percent of anthropogenic emissions."),
    ])
    passages = chunk(doc).passages
    paras = [p for p in passages if p.passage_type == "paragraph"]
    assert len(paras) == 1
    p = paras[0]
    assert p.text.startswith("Livestock supply chains")
    assert p.section == "Greenhouse gas emissions"
    assert p.context == "Greenhouse gas emissions"
    assert "Greenhouse gas emissions" not in p.text          # heading is context, not the quote
    assert p.page == 1
    assert p.block_refs == [1]


def test_heading_alone_is_not_a_passage_unless_it_carries_a_number():
    doc = parsed_doc([
        ("heading", "Introduction"),
        ("paragraph", "This paper reviews the literature."),
        ("heading", "Livestock account for 14.5% of emissions"),
    ])
    types = [p.passage_type for p in chunk(doc).passages]
    assert "heading_context" in types
    heading = next(p for p in chunk(doc).passages if p.passage_type == "heading_context")
    assert "14.5%" in heading.text
    assert not any(p.text == "Introduction" for p in chunk(doc).passages)


def test_caption_is_its_own_passage():
    doc = parsed_doc([
        ("heading", "Results"),
        ("caption", "Figure 1. Livestock share of anthropogenic greenhouse gas emissions, 14.5%."),
        ("paragraph", "See Figure 1 for the sector total."),
    ])
    caps = [p for p in chunk(doc).passages if p.passage_type == "caption"]
    assert len(caps) == 1
    assert caps[0].caption.startswith("Figure 1.")
    assert any(f.number.value == 14.5 for f in caps[0].numeric_facts)


def test_list_items_keep_list_item_type():
    doc = parsed_doc([
        ("heading", "Sources"),
        ("list_item", "Enteric fermentation accounts for 39% of sector emissions in every production system studied."),
        ("list_item", "Manure management accounts for 10% of sector emissions in every production system studied."),
    ])
    items = [p for p in chunk(doc).passages if p.passage_type == "list_item"]
    assert len(items) == 2
    assert all(p.section == "Sources" for p in items)


def test_abstract_section_is_tagged():
    doc = parsed_doc([
        ("heading", "Abstract"),
        ("paragraph", "Participants in the highest fibre quartile had a 14.5% lower risk of the composite outcome."),
    ])
    p = chunk(doc).passages[0]
    assert p.passage_type == "abstract"


def test_table_rows_are_first_class_passages_with_header_context():
    doc = parsed_doc(tables=[{
        "caption": "Table 1. Share of anthropogenic emissions by sector",
        "section": "Results",
        "rows": [
            ["Population", "Share of emissions", "Total"],
            ["Adults", "14.5%", "7.1"],
            ["Children", "3.2%", "1.6"],
        ],
    }])
    rows = [p for p in chunk(doc).passages if p.passage_type == "table_row"]
    assert len(rows) == 2
    adults = rows[0]
    assert adults.row_index == 0
    assert adults.table_index == 0
    assert adults.column_headers == ["Population", "Share of emissions", "Total"]
    assert adults.row_cells == ["Adults", "14.5%", "7.1"]
    assert adults.text == "Population: Adults | Share of emissions: 14.5% | Total: 7.1"
    assert adults.caption.startswith("Table 1.")
    assert adults.section == "Results"
    assert any(f.number.value == 14.5 and f.number.kind == "percent" for f in adults.numeric_facts)
    # numbers.py must still see 14.5% in the constructed text
    assert any(f.number.value == 14.5 for f in extract_numeric_facts(adults.text))


def test_headerless_table_still_emits_row_passages():
    doc = parsed_doc(tables=[{"rows": [["Livestock", "14.5%"], ["Poultry", "9%"]]}])
    rows = [p for p in chunk(doc).passages if p.passage_type == "table_row"]
    assert [p.text for p in rows] == ["Livestock | 14.5%", "Poultry | 9%"]
    assert rows[0].column_headers is None


def test_empty_and_single_cell_rows_are_skipped():
    doc = parsed_doc(tables=[{"rows": [["", ""], ["only"], ["a", "b"]]}])
    # "a | b" is two non-numeric cells → treated as data (no header row)
    texts = [p.text for p in chunk(doc).passages if p.passage_type == "table_row"]
    assert texts == ["a | b"]


def test_short_adjacent_paragraphs_in_the_same_section_are_merged():
    doc = parsed_doc([
        ("heading", "Methods"),
        ("paragraph", "Follow-up was six years."),
        ("paragraph", "Outcomes were adjudicated."),
    ])
    paras = [p for p in chunk(doc).passages if p.passage_type == "paragraph"]
    assert len(paras) == 1
    assert "Follow-up" in paras[0].text and "adjudicated" in paras[0].text
    assert chunk(doc).trace.blocks_merged >= 1


def test_short_paragraphs_in_different_sections_are_not_merged():
    doc = parsed_doc([
        ("heading", "Methods"),
        ("paragraph", "Follow-up was six years."),
        ("heading", "Results"),
        ("paragraph", "Risk was reduced."),
    ])
    paras = [p for p in chunk(doc).passages if p.passage_type == "paragraph"]
    assert len(paras) == 2


def test_long_paragraph_splits_at_sentence_boundaries_without_overlap():
    sentences = [f"Sentence number {i} adds enough filler words to grow the paragraph. " for i in range(40)]
    text = "".join(sentences).strip()
    assert len(text) > MAX_PASSAGE_CHARS
    doc = parsed_doc([("paragraph", text)])
    result = chunk(doc)
    pieces = [p.text for p in result.passages]
    assert len(pieces) > 1
    assert result.trace.blocks_split == 1
    # no overlapping windows: each sentence appears in exactly one piece
    for s in sentences:
        assert sum(s.strip() in p for p in pieces) == 1


def test_repeated_short_headers_are_dropped_once():
    header = "FAO livestock report 2013 confidential draft — not for circulation"
    assert len(header) >= MIN_MERGE_CHARS
    blocks = [("paragraph", header)] * HEADER_FOOTER_REPEATS
    blocks.append(("paragraph", "Livestock accounts for 14.5% of greenhouse gas emissions."))
    doc = parsed_doc(blocks)
    result = chunk(doc)
    assert result.trace.duplicates_dropped >= HEADER_FOOTER_REPEATS - 1
    assert sum("14.5%" in p.text for p in result.passages) == 1


def test_same_statistic_in_two_real_locations_is_kept_twice():
    long_a = "Livestock accounts for 14.5% of greenhouse gas emissions in the baseline assessment. " * 3
    long_b = "Independent inventories also find livestock at 14.5% of greenhouse gas emissions worldwide. " * 3
    assert len(long_a) >= 100 and len(long_b) >= 100
    doc = parsed_doc([("paragraph", long_a), ("paragraph", long_b)])
    assert len(chunk(doc).passages) == 2


def test_numeric_facts_are_indexed_with_the_existing_engine():
    doc = parsed_doc([("paragraph", "About 70% of teenagers, or 1 in 5 of the subsample, had HR 0.30.")])
    facts = chunk(doc).passages[0].numeric_facts
    kinds = {f.number.kind for f in facts}
    assert "percent" in kinds
    assert any(f.number.kind in {"fraction", "ratio"} for f in facts)


def test_empty_document_yields_zero_passages():
    result = chunk(ParsedDocument(document_type="pdf", parser="synthetic", blocks=[], tables=[]))
    assert result.passages == []
    assert result.trace.passage_count == 0


def test_report_pdf_table_only_statistic_survives_as_a_table_row(report_pdf):
    parsed = parse_bytes("pdf", report_pdf)
    assert isinstance(parsed, ParsedDocument)
    rows = [p for p in chunk(parsed).passages if p.passage_type == "table_row"]
    adults = next(p for p in rows if p.row_cells and "Adults" in p.row_cells)
    assert "14.5%" in adults.text
    assert any(f.number.value == 14.5 and f.number.kind == "percent" for f in adults.numeric_facts)
    # the statistic is NOT in prose
    prose = " ".join(p.text for p in chunk(parsed).passages if p.passage_type != "table_row")
    assert "14.5" not in prose


def test_academic_and_multipage_pdfs_preserve_page_and_section(academic_pdf, multipage_pdf):
    academic = parse_bytes("pdf", academic_pdf)
    assert isinstance(academic, ParsedDocument)
    abs_passages = [p for p in chunk(academic).passages if p.passage_type == "abstract"]
    assert abs_passages and "14.5%" in abs_passages[0].text
    assert abs_passages[0].section == "Abstract"

    multi = parse_bytes("pdf", multipage_pdf)
    assert isinstance(multi, ParsedDocument)
    page2 = [p for p in chunk(multi).passages if p.page == 2 and "14.5%" in p.text]
    assert page2
    assert "Health indicators" in (page2[0].section or "")


def test_chunk_is_deterministic():
    doc = parsed_doc([
        ("heading", "Results"),
        ("paragraph", "Livestock accounts for 14.5% of greenhouse gas emissions."),
    ], tables=[{"rows": [["A", "B"], ["x", "1%"]]}])
    a = chunk(doc).model_dump(exclude={"trace": {"duration_ms"}})
    b = chunk(doc).model_dump(exclude={"trace": {"duration_ms"}})
    assert a == b


def test_as_contract_round_trips_location_kind():
    from uuid import uuid4

    doc = parsed_doc(tables=[{"rows": [["H"], ["Adults", "14.5%"]]}])
    # force a two-column data row
    doc = parsed_doc(tables=[{"rows": [["Group", "Share"], ["Adults", "14.5%"]]}])
    row = next(p for p in chunk(doc).passages if p.passage_type == "table_row")
    c = row.as_contract(uuid4())
    assert c.location_kind == "table_row"
    assert c.text == row.text
    assert c.numeric_facts == row.numeric_facts
