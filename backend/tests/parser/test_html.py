"""parsing/html.py: readability + BeautifulSoup over the two HTML fixtures and edge cases."""

from __future__ import annotations

import pytest

from sourceroot.numbers import extract_numeric_facts
from sourceroot.parsing import ParsedDocument, ParseFailure, parse_bytes
from sourceroot.parsing.html import parse_html_bytes
from sourceroot.parsing.models import ParseError


def _doc(data: bytes | str, **kw) -> ParsedDocument:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    out = parse_bytes("html", raw, **kw)
    assert isinstance(out, ParsedDocument), out
    return out


# --- HTML 1: clean article -------------------------------------------------------------


def test_title_paragraphs_headings_and_list_items(clean_html):
    doc = _doc(clean_html)
    assert doc.document_type == "html" and doc.page_count is None
    assert doc.title == "Fibre intake linked to 14.5% lower cardiometabolic risk, synthetic study finds"
    headings = [b.text for b in doc.blocks if b.kind == "heading"]
    assert headings == [doc.title, "What the study measured", "Caveats"]
    paragraphs = [b for b in doc.blocks if b.kind == "paragraph"]
    assert any(p.text.startswith("Adults who ate the most dietary fibre") for p in paragraphs)
    items = [b.text for b in doc.blocks if b.kind == "list_item"]
    assert items == ["Highest quartile: more than 30 g of fibre per day",
                     "Lowest quartile: fewer than 12 g of fibre per day",
                     "Median follow-up: 6.2 years"]
    assert all(b.section == "What the study measured" for b in doc.blocks if b.kind == "list_item")


def test_script_and_style_are_removed(clean_html):
    text = _doc(clean_html).full_text()
    assert "TRACKING_TOKEN_123" not in text and "console.log" not in text
    assert "font-family" not in text


def test_numeric_content_preserved_for_numbers_py(clean_html):
    text = _doc(clean_html).full_text()
    assert "14.5%" in text and "0.855" in text and "2,400" in text
    assert any(f.number.value == 14.5 and f.number.kind == "percent" for f in extract_numeric_facts(text))


def test_anchor_text_inside_a_paragraph_stays_as_prose(clean_html):
    doc = _doc(clean_html)
    caveat = next(b for b in doc.blocks if b.section == "Caveats")
    assert "full paper" in caveat.text          # visible words stay; the URL does not
    assert "https://example.org/paper" not in doc.full_text()


# --- HTML 2: noisy page -------------------------------------------------------------------


def test_noise_is_removed_but_main_content_survives(noisy_html):
    doc = _doc(noisy_html)
    text = doc.full_text()
    for noise in ("We use cookies", "Accept all cookies", "Most read", "Ten things you did not know",
                  "Advertisement", "AD_NOISE_TOKEN", "NOISE_SCRIPT_TOKEN", "NOISE_STYLE_TOKEN",
                  "Subscribe now", "Share this article", "Related story", "All rights reserved",
                  "Sign up for our newsletter", "Privacy policy", "enable JavaScript"):
        assert noise not in text, noise
    assert "Livestock supply chains are responsible for 14.5%" in text
    assert "7.1 gigatonnes" in text
    assert [b.text for b in doc.blocks if b.kind == "heading"] == [
        "Livestock account for 14.5 percent of emissions, synthetic report says",
        "Where the emissions come from",
        "Mitigation",
    ]


def test_site_name_suffix_is_stripped_from_title(noisy_html):
    assert _doc(noisy_html).title == "Livestock account for 14.5 percent of emissions, synthetic report says"


def test_navigation_links_are_not_body_evidence(noisy_html):
    doc = _doc(noisy_html)
    texts = {b.text for b in doc.blocks}
    for link in ("World", "Science", "Climate", "Facebook", "Email", "Terms"):
        assert link not in texts
    assert not any(b.kind == "list_item" for b in doc.blocks)      # every list on that page is a menu


def test_html_table_becomes_rows_with_caption(noisy_html):
    doc = _doc(noisy_html)
    assert len(doc.tables) == 1
    t = doc.tables[0]
    assert t.rows[0] == ["Source", "Share"]
    assert ["Enteric fermentation", "39%"] in t.rows
    assert t.caption.startswith("Table 1.")
    assert t.section == "Where the emissions come from"
    assert "Enteric fermentation | 39%" in t.row_texts


# --- edge cases ---------------------------------------------------------------------------


def test_empty_html_is_typed_failure():
    for body in (b"", b"   \n", b"<html><body></body></html>", b"<html><head><title>x</title></head><body><nav>a b c</nav></body></html>"):
        out = parse_bytes("html", body)
        assert isinstance(out, ParseFailure), body
        assert out.reason_code == "source_parse_failed:scanned_no_text"


def test_javascript_only_page_is_a_controlled_limitation():
    page = ("<html><head><title>App</title><script src='app.js'></script></head>"
            "<body><div id='root'></div><noscript>You need to enable JavaScript to run this app.</noscript></body></html>")
    with pytest.raises(ParseError) as exc:
        parse_html_bytes(page.encode())
    assert exc.value.suffix == "scanned_no_text"
    assert "javascript_required" in exc.value.detail


def test_publisher_redirect_shell_is_a_controlled_limitation():
    """Real publisher link resolvers return a meta-refresh + script stub instead of the article."""
    page = ("<html><head><meta HTTP-EQUIV=\"REFRESH\" content=\"2; url='/retrieve/x?Redirect=https%3A%2F%2Fpub.example%2F'\"/>"
            "<script src='/static/helper.js'></script><title>Redirecting</title></head>"
            "<body><form><input type='hidden' id='key' value='abc'></form></body></html>")
    with pytest.raises(ParseError) as exc:
        parse_html_bytes(page.encode())
    assert exc.value.suffix == "scanned_no_text"
    assert exc.value.detail.startswith("redirect_shell")


def test_malformed_but_recoverable_html():
    page = ("<html><body><h1>Unclosed heading<p>First paragraph with 14.5% of something meaningful enough "
            "to count as real content in this recoverable test document.<p>Second paragraph continues the text "
            "so that the total comfortably clears the minimum character threshold.<div>Trailing <b>bold")
    doc = _doc(page)
    assert doc.title == "Unclosed heading"
    assert any("14.5%" in b.text for b in doc.blocks)
    assert doc.char_count >= 120


def test_page_without_paragraph_tags_uses_substantial_bare_text():
    page = ("<html><head><title>Bare</title></head><body><main>"
            "Prevalence among adults was 14.5% in the invented survey, with a confidence interval of 13.9 to 15.1 "
            "percent, according to this deliberately tag-poor page used to exercise loose-text extraction."
            "</main></body></html>")
    doc = _doc(page)
    assert any("14.5%" in b.text for b in doc.blocks)


def test_non_utf8_bytes_are_decoded():
    page = ("<html><head><meta charset='windows-1252'><title>Latin</title></head><body><article><p>"
            "Caf\xe9 owners reported 14.5% higher sales \u2013 an invented figure long enough to be kept as main "
            "content for this decoding test of legacy code pages.</p></article></body></html>").encode("cp1252")
    doc = _doc(page)
    assert "Café owners reported 14.5% higher sales" in doc.full_text()


def test_long_multi_section_document_keeps_every_section():
    """readability tends to pick one 'best' node; a long report must not lose its other sections."""
    sections = []
    for i in range(1, 13):
        paras = "".join(
            f"<p>Section {i} paragraph {j}: the invented indicator stood at {i}.{j}% in the reference year, a figure "
            f"placed here so that each of the twelve sections carries several substantial paragraphs of text.</p>"
            for j in range(1, 5)
        )
        sections.append(f"<section id='s{i}'><h2>Section {i} heading</h2>{paras}</section>")
    acks = ("<section id='acks'><h2>Acknowledgements</h2><p>" + "Many people helped with this synthetic document. " * 40
            + "</p></section>")
    page = f"<html><head><title>Long report</title></head><body>{''.join(sections)}{acks}</body></html>"
    doc = _doc(page)
    headings = [b.text for b in doc.blocks if b.kind == "heading"]
    assert headings == [f"Section {i} heading" for i in range(1, 13)] + ["Acknowledgements"]
    assert any("12.4%" in b.text for b in doc.blocks)
    assert any("1.1%" in b.text for b in doc.blocks)


def test_parse_is_deterministic(noisy_html):
    a = _doc(noisy_html).model_dump(exclude={"parse_ms"})
    b = _doc(noisy_html).model_dump(exclude={"parse_ms"})
    assert a == b
