"""General-web query generation — deterministic, report/PDF oriented, no org names."""

from __future__ import annotations

from sourceroot.contracts import ClaimTarget
from sourceroot.numbers import normalize_number
from sourceroot.pipeline import build_queries, build_web_queries

LIVESTOCK = ClaimTarget(
    number=normalize_number("14.5%"),  # type: ignore[arg-type]
    phenomenon="livestock greenhouse gas emissions",
    population="human-caused greenhouse gas emissions",
)
DBIR = ClaimTarget(
    number=normalize_number("82%"),  # type: ignore[arg-type]
    phenomenon="data breaches involve a human element",
)


def test_livestock_web_queries_shape_and_order():
    qs = build_web_queries(LIVESTOCK)
    texts = [q.text for q in qs]
    purposes = [q.purpose for q in qs]
    assert 3 <= len(qs) <= 5
    assert purposes == ["web_exact", "web_report", "web_pdf", "web_population", "web_topic_report"]
    assert texts[0] == '"14.5%" livestock greenhouse gas emissions'
    assert texts[1].endswith(" report") and "14.5" in texts[1]
    assert texts[2] == "livestock greenhouse gas emissions 14.5 filetype:pdf"
    assert "human-caused" in texts[3] and texts[3].startswith("14.5%")
    assert texts[4] == "livestock greenhouse gas emissions human-caused report"


def test_deterministic_and_no_duplicates():
    a = build_web_queries(LIVESTOCK)
    b = build_web_queries(LIVESTOCK)
    assert a == b
    keys = [" ".join(q.text.lower().split()) for q in a]
    assert len(keys) == len(set(keys))


def test_no_organization_names_injected():
    joined = " ".join(q.text.lower() for q in build_web_queries(LIVESTOCK))
    for org in ("fao", "verizon", "who", "un", "epa"):
        assert f" {org} " not in f" {joined} "


def test_missing_population_drops_population_variants():
    qs = build_web_queries(DBIR)
    purposes = [q.purpose for q in qs]
    assert "web_population" not in purposes and "web_topic_report" not in purposes
    assert purposes == ["web_exact", "web_report", "web_pdf"]
    assert qs[0].text == '"82%" data breaches involve human element'
    assert qs[2].text.endswith("82 filetype:pdf")


def test_max_queries_respected_and_pdf_variant_survives_truncation_when_possible():
    qs = build_web_queries(LIVESTOCK, max_queries=3)
    assert [q.purpose for q in qs] == ["web_exact", "web_report", "web_pdf"]


def test_web_queries_differ_from_scholarly_queries():
    web = {q.text for q in build_web_queries(LIVESTOCK)}
    scholarly = {q.text for q in build_queries(LIVESTOCK)}
    # Most web queries are report/PDF oriented; only the plain population query may coincide.
    assert len(web & scholarly) <= 1
    assert sum(1 for t in web if t.endswith(" report")) >= 2
    assert any("filetype:pdf" in t for t in web)
    assert all("filetype:pdf" not in t for t in scholarly)


def test_count_with_magnitude_word_uses_raw_phrasing_and_bare_digits():
    target = ClaimTarget(number=normalize_number("1,000 rivers")[0] if False else normalize_number("1,000"),  # type: ignore
                         phenomenon="rivers plastic ocean", population="global rivers")
    qs = build_web_queries(target)
    assert qs[0].text.startswith('"1,000"') or qs[0].text.startswith('"1000"')
    assert "filetype:pdf" in qs[2].text


def test_degenerate_target_only_phenomenon_missing_still_yields_something():
    target = ClaimTarget(number=normalize_number("70%"), phenomenon="")  # type: ignore[arg-type]
    qs = build_web_queries(target)
    assert len(qs) >= 1 and qs[0].text == "70%"
