"""build_queries / number_variants: deterministic, small, no LLM. Pure functions."""

from __future__ import annotations

from sourceroot.contracts import ClaimTarget, NumericValue
from sourceroot.numbers import normalize_number
from sourceroot.pipeline import build_queries, content_terms, number_variants
from sourceroot.pipeline.query import DEFAULT_MAX_QUERIES


def _nv(raw: str) -> NumericValue:
    nv = normalize_number(raw)
    assert nv is not None, raw
    return nv


LIVESTOCK = ClaimTarget(
    number=_nv("14.5%"),
    phenomenon="livestock greenhouse gas emissions",
    population="human-caused greenhouse gas emissions",
)
REMOTE = ClaimTarget(number=_nv("13%"), phenomenon="remote work productivity", direction="increase")


# --- term extraction ---------------------------------------------------------


def test_content_terms_drop_stopwords_keep_order_and_hyphens():
    assert content_terms("Livestock is responsible for 14.5% of all human-caused emissions") == [
        "livestock",
        "human-caused",
        "emissions",
    ]
    assert content_terms(None) == []
    assert content_terms("the of and") == []


# --- number variants ---------------------------------------------------------


def test_percent_variants():
    assert number_variants(_nv("14.5%")) == ["14.5%", "14.5 percent"]
    assert number_variants(_nv("70 percent")) == ["70%", "70 percent"]
    # comparator words are dropped, never searched
    assert number_variants(_nv("about 55%")) == ["55%", "55 percent"]


def test_fraction_variant_only_when_percent_is_whole():
    assert number_variants(_nv("1 in 5")) == ["1 in 5", "20%"]
    assert number_variants(_nv("1/3")) == ["1/3"]  # 33.333…% is not a safe rewrite


def test_count_variants():
    assert number_variants(_nv("more than 1,000")) == ["1,000", "1000"]
    assert number_variants(_nv("1.5 million")) == ["1.5 million", "1,500,000", "1500000"]
    assert number_variants(_nv("5 grams")) == ["5 grams", "5"]


def test_multiplier_ratio_range_variants():
    assert number_variants(_nv("twice")) == ["twice", "2 times"]
    assert number_variants(_nv("HR 0.30")) == ["HR 0.30"]
    assert number_variants(_nv("30-40%")) == ["30-40%"]
    assert number_variants(_nv("between 30% and 40%")) == ["between 30% and 40%", "30-40%"]


def test_percentage_points_are_not_respelled_as_percent():
    assert number_variants(_nv("5 percentage points")) == ["5 percentage points"]


# --- build_queries -----------------------------------------------------------


def test_percentage_claim_with_population():
    qs = build_queries(LIVESTOCK)
    assert [q.text for q in qs] == [
        "14.5% livestock greenhouse gas emissions",
        "14.5 percent livestock greenhouse gas emissions",
        "livestock greenhouse gas emissions human-caused",
        "14.5% livestock greenhouse gas emissions human-caused",
    ]
    assert [q.purpose for q in qs] == [
        "statistic_phenomenon",
        "statistic_variant",
        "topic_population",
        "statistic_population",
    ]


def test_missing_optional_population_gives_topic_query():
    qs = build_queries(REMOTE)
    assert [q.text for q in qs] == [
        "13% remote work productivity",
        "13 percent remote work productivity",
        "remote work productivity",
    ]
    assert qs[-1].purpose == "topic"


def test_count_claim():
    t = ClaimTarget(number=_nv("more than 1,000"), phenomenon="rivers carrying plastic",
                    population="plastic entering the ocean")
    texts = [q.text for q in build_queries(t)]
    assert texts[0] == "1,000 rivers carrying plastic"
    assert texts[1] == "1000 rivers carrying plastic"
    assert "more than" not in " ".join(texts)


def test_range_and_qualifier_claim_adds_a_qualifier_query():
    t = ClaimTarget(
        number=_nv("30-40%"),
        phenomenon="food wasted",
        geography="United States",
        qualifier_terms=["retail"],
    )
    texts = [q.text for q in build_queries(t)]
    assert texts[0] == "30-40% food wasted"
    assert "food wasted united states retail" in texts
    assert 3 <= len(texts) <= DEFAULT_MAX_QUERIES


def test_population_terms_already_in_phenomenon_are_not_repeated():
    t = ClaimTarget(number=_nv("93%"), phenomenon="bottled water contains microplastics",
                    population="bottled water")
    texts = [q.text for q in build_queries(t)]
    assert texts == ["93% bottled water contains microplastics",
                     "93 percent bottled water contains microplastics",
                     "bottled water contains microplastics"]


def test_no_duplicate_queries_and_bounded_count():
    for target in (LIVESTOCK, REMOTE):
        qs = build_queries(target)
        keys = [" ".join(q.text.lower().split()) for q in qs]
        assert len(keys) == len(set(keys))
        assert 3 <= len(qs) <= DEFAULT_MAX_QUERIES
    assert len(build_queries(LIVESTOCK, max_queries=2)) == 2


def test_deterministic_ordering():
    assert build_queries(LIVESTOCK) == build_queries(LIVESTOCK)
    assert build_queries(LIVESTOCK) == build_queries(LIVESTOCK.model_copy())


def test_phenomenon_of_only_stopwords_falls_back_to_population():
    t = ClaimTarget(number=_nv("71%"), phenomenon="is responsible for",
                    population="global greenhouse-gas emissions")
    texts = [q.text for q in build_queries(t)]
    assert texts[0] == "71% global greenhouse-gas emissions"
    assert all(t.strip() for t in texts)
