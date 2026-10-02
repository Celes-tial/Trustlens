"""ExtractedContent -> 0..N atomic claims. Offline; numbers come from numbers.py."""

from uuid import UUID

from sourceroot.claims import (
    ClaimCandidate,
    ClaimExtraction,
    DeterministicClaimSegmenter,
    extract_atomic_claims,
)
from sourceroot.inputs import InputArtifact, InputType, TextInputAdapter
from sourceroot.numbers import normalize_number

ART = UUID("00000000-0000-4000-8000-000000000009")
LIVESTOCK = "Livestock is responsible for 14.5% of human-caused greenhouse-gas emissions."
WHO = "The WHO says loneliness is a major public-health risk."


class FakeSegmenter:
    def __init__(self, candidates: list[ClaimCandidate] | None = None, error: Exception | None = None):
        self.candidates = candidates or []
        self.error = error

    def segment(self, text: str) -> list[ClaimCandidate]:
        if self.error is not None:
            raise self.error
        return self.candidates


def _content(text: str):
    return TextInputAdapter().extract(InputArtifact(
        artifact_id=ART, input_type=InputType.TEXT, original_text=text,
    ))


def test_empty_content_yields_no_claims():
    content = _content("   x")
    # whitespace-only cannot be built; use a content object with empty text via model copy
    empty = content.model_copy(update={"text": "   "})
    result = extract_atomic_claims(empty, FakeSegmenter([
        ClaimCandidate(text="invented", claim_type="factual"),
    ]))
    assert result.claims == [] and result.rejected == []


def test_statistical_claim_uses_numbers_py_not_the_segmenter():
    content = _content(LIVESTOCK)
    result = extract_atomic_claims(content, FakeSegmenter([
        ClaimCandidate(
            text=LIVESTOCK,
            claim_type="statistical",
            statistic_text="14.5%",
            phenomenon="human-caused greenhouse-gas emissions",
            population="livestock",
            origin="llm",
            model="fake",
            entities=["livestock"],
        ),
    ]))
    assert len(result.claims) == 1
    claim = result.claims[0]
    expected = normalize_number("14.5%")
    assert expected is not None
    assert claim.number is not None
    assert claim.number.value == expected.value == 14.5
    assert claim.number.kind == "percent"
    assert claim.source_text == LIVESTOCK
    assert content.text[claim.char_start:claim.char_end] == LIVESTOCK
    assert claim.artifact_id == ART
    assert claim.statistical_claim is not None
    assert claim.statistical_claim.target.number.value == 14.5
    assert claim.statistical_claim.target.population == "livestock"
    assert claim.statistical_claim.extraction_method == "llm"
    assert claim.entities == ["livestock"]


def test_compound_text_yields_two_checkable_claims_and_drops_an_opinion():
    text = f"{LIVESTOCK} {WHO} I think that is alarming."
    opinion = "I think that is alarming."
    result = extract_atomic_claims(_content(text), FakeSegmenter([
        ClaimCandidate(text=LIVESTOCK, claim_type="statistical", statistic_text="14.5%",
                       phenomenon="greenhouse-gas emissions", population="livestock", origin="llm"),
        ClaimCandidate(text=WHO, claim_type="attribution", attribution="WHO",
                       phenomenon="loneliness is a major public-health risk", entities=["WHO"]),
        ClaimCandidate(text=opinion, claim_type="factual", checkable=False),
    ]))
    assert [c.claim_type for c in result.claims] == ["statistical", "attribution"]
    assert result.claims[1].number is None and result.claims[1].statistical_claim is None
    assert result.claims[1].attribution == "WHO"
    assert result.rejected[0].reason == "not checkable"
    assert all(opinion not in c.source_text for c in result.claims)


def test_ungrounded_paraphrase_and_ambiguous_statistic_are_rejected():
    both = "Emissions were 14.5% in 2013."
    content = _content(both)
    result = extract_atomic_claims(content, FakeSegmenter([
        ClaimCandidate(text="Livestock causes most emissions.", claim_type="factual"),
        ClaimCandidate(text=both, claim_type="statistical", statistic_text=both),
    ]))
    assert result.claims == []
    assert [item.reason for item in result.rejected] == [
        "not grounded in the content",
        "statistic_text is not a single number",
    ]


def test_other_claim_kinds_keep_place_time_and_quote_fields():
    quote = 'The report said "loneliness is a pressing health threat."'
    event = "The commission launched in 2023 in Geneva."
    causal = "Remote work improves productivity because interruptions fall."
    text = f"{quote} {event} {causal}"
    result = extract_atomic_claims(_content(text), FakeSegmenter([
        ClaimCandidate(text=quote, claim_type="quotation", attribution="the report"),
        ClaimCandidate(text=event, claim_type="event", geography="Geneva", timeframe="2023"),
        ClaimCandidate(text=causal, claim_type="causal", phenomenon="productivity"),
    ]))
    assert [c.claim_type for c in result.claims] == ["quotation", "event", "causal"]
    assert result.claims[0].attribution == "the report"
    assert result.claims[1].geography == "Geneva" and result.claims[1].timeframe == "2023"
    assert result.claims[2].phenomenon == "productivity"
    assert all(c.statistical_claim is None for c in result.claims)


def test_deterministic_segmenter_marks_one_number_as_statistical():
    text = f"{LIVESTOCK} The hearing was held in Geneva."
    result = extract_atomic_claims(_content(text), DeterministicClaimSegmenter())
    assert [claim.claim_type for claim in result.claims] == ["statistical", "factual"]
    assert result.claims[0].source_text == LIVESTOCK
    assert result.claims[0].number is not None
    assert result.claims[0].number.value == 14.5


def test_unavailable_segmenter_invents_nothing():
    result = extract_atomic_claims(_content(LIVESTOCK))
    assert isinstance(result, ClaimExtraction)
    assert result.claims == []
    assert result.warnings == ["Claim segmentation is not configured"]


def test_segmenter_crash_does_not_become_a_claim():
    result = extract_atomic_claims(_content(LIVESTOCK), FakeSegmenter(error=RuntimeError("down")))
    assert result.claims == []
    assert any("segmentation failed" in warning for warning in result.warnings)
