"""extract_claim(): LLM language fields + deterministic numbers, fully offline.

Every test uses a FakeTransport with a scripted model reply, so the ordinary
suite never needs Ollama. The numbers come from numbers.py, never from the LLM.
"""

from __future__ import annotations

import pytest

from sourceroot.contracts import Claim, ExtractionFailure
from sourceroot.services.extraction import (
    LLMClaimExtraction,
    extract_claim,
    extract_claim_with_trace,
    infer_direction,
)
from sourceroot.services.llm import LLMTimeoutError, LLMUnavailableError
from tests.fakes import fake_client, ollama_chat_response


def llm_ok(statistic_text, population=None, phenomenon=None, qualifier=None,
           claim_text=None, geography=None, time_period=None) -> dict:
    return {
        "checkable": True, "not_checkable_reason": None, "claim_text": claim_text,
        "statistic_text": statistic_text, "population": population, "phenomenon": phenomenon,
        "qualifier": qualifier, "geography": geography, "time_period": time_period,
    }


def llm_not_checkable(reason: str) -> dict:
    return {"checkable": False, "not_checkable_reason": reason, "claim_text": None,
            "statistic_text": None, "population": None, "phenomenon": None,
            "qualifier": None, "geography": None, "time_period": None}


# --- successful claims -------------------------------------------------------


def test_successful_claim_percent():
    text = "Studies show 70% of teenagers are addicted to social media."
    client, transport = fake_client(ollama_chat_response(llm_ok(
        "70%", population="teenagers", phenomenon="addicted to social media",
        claim_text="70% of teenagers are addicted to social media")))
    claim = extract_claim(text, client)

    assert isinstance(claim, Claim)
    assert claim.raw_text == text
    assert claim.normalized_text == "70% of teenagers are addicted to social media"
    assert claim.target.number.value == 70.0
    assert claim.target.number.kind == "percent" and claim.target.number.unit == "%"
    assert claim.target.number.comparator == "eq"
    assert claim.target.population == "teenagers"
    assert claim.target.phenomenon == "addicted to social media"
    assert claim.target.qualifier_terms == []
    assert claim.target.geography is None and claim.target.time_period is None
    assert claim.extraction_method == "llm" and claim.extraction_model == "qwen3:8b"
    assert len(transport.calls) == 1


def test_qualifier_up_to_is_normalized_by_numbers_engine():
    text = "Up to 70% of adults check their phone within 15 minutes of waking."
    client, _ = fake_client(ollama_chat_response(llm_ok(
        "Up to 70%", population="adults", phenomenon="check their phone within 15 minutes of waking",
        qualifier="up to")))
    claim = extract_claim(text, client)
    assert isinstance(claim, Claim)
    assert claim.target.number.comparator == "up_to"   # decided by numbers.py, not the LLM
    assert claim.target.number.value == 70.0
    assert claim.target.qualifier_terms == ["up to"]


def test_count_with_comparator():
    text = "More than 1,000 rivers are responsible for 80% of the plastic carried into the ocean."
    client, _ = fake_client(ollama_chat_response(llm_ok(
        "More than 1,000", population="rivers", phenomenon="responsible for plastic carried into the ocean",
        qualifier="more than")))
    claim = extract_claim(text, client)
    assert isinstance(claim, Claim)
    assert claim.target.number.kind == "count"
    assert claim.target.number.value == 1000.0
    assert claim.target.number.comparator == "gt"


def test_decimal_percentage():
    text = "Livestock accounts for 14.5% of all human-caused greenhouse-gas emissions."
    client, _ = fake_client(ollama_chat_response(llm_ok(
        "14.5%", population="human-caused greenhouse-gas emissions", phenomenon="share from livestock")))
    claim = extract_claim(text, client)
    assert isinstance(claim, Claim)
    assert claim.target.number.value == 14.5 and claim.target.number.kind == "percent"


def test_direction_is_inferred_deterministically_from_text():
    text = "Loneliness increases your risk of premature death by 26%."
    client, _ = fake_client(ollama_chat_response(llm_ok("26%", phenomenon="risk of premature death")))
    claim = extract_claim(text, client)
    assert isinstance(claim, Claim)
    assert claim.target.direction == "increase"


@pytest.mark.parametrize("text,expected", [
    ("reduce your risk of premature death by up to 70%", "decrease"),
    ("increases your risk of colorectal cancer by 18%", "increase"),
    ("93% of bottled water contains microplastics", "none"),
    ("lower costs but higher risk", "none"),  # mixed cues -> unknown, not a guess
])
def test_infer_direction(text, expected):
    assert infer_direction(text) == expected


def test_numbers_engine_owns_numeric_meaning_not_the_llm():
    # The LLM schema has NO numeric fields: the only way a number enters a Claim is numbers.py.
    assert not any(k in LLMClaimExtraction.model_fields for k in ("value", "number", "unit", "comparator"))
    text = "Using an e-reader before bed suppresses melatonin by about 55%."
    client, _ = fake_client(ollama_chat_response(llm_ok("about 55%", phenomenon="melatonin suppression",
                                                        qualifier="about")))
    claim = extract_claim(text, client)
    assert isinstance(claim, Claim)
    assert claim.target.number.value == 55.0
    assert claim.target.number.comparator == "approx"
    assert claim.target.direction == "decrease"


# --- non-statistical input -----------------------------------------------


def test_no_statistic_is_extraction_no_statistic():
    client, _ = fake_client(ollama_chat_response(llm_not_checkable("no_statistic")))
    result = extract_claim("Coffee is good for you.", client)
    assert isinstance(result, ExtractionFailure)
    assert result.reason_code == "extraction_no_statistic"


def test_opinion_is_claim_not_checkable():
    client, _ = fake_client(ollama_chat_response(llm_not_checkable("opinion_or_motive")))
    result = extract_claim("This is obviously the best policy ever.", client)
    assert isinstance(result, ExtractionFailure)
    assert result.reason_code == "claim_not_checkable"


def test_preference_is_claim_not_checkable():
    client, _ = fake_client(ollama_chat_response(llm_not_checkable("opinion_or_motive")))
    assert extract_claim("I really like social media.", client).reason_code == "claim_not_checkable"


def test_model_says_no_statistic_but_text_has_a_number_is_not_trusted():
    client, _ = fake_client(ollama_chat_response(llm_not_checkable("no_statistic")))
    result = extract_claim("About 40% of dementia cases could be prevented.", client)
    assert isinstance(result, ExtractionFailure)
    assert result.reason_code == "claim_not_checkable"   # never claim "no statistic" when one exists


def test_empty_input_never_calls_the_model():
    client, transport = fake_client()
    result = extract_claim("   ", client)
    assert isinstance(result, ExtractionFailure) and result.reason_code == "extraction_no_statistic"
    assert transport.calls == []


# --- malformed model output ----------------------------------------------


def test_invalid_json_then_valid_uses_one_repair_attempt():
    text = "93% of bottled water contains microplastics."
    client, transport = fake_client(
        ollama_chat_response("I think the claim is {checkable: true"),   # not JSON
        ollama_chat_response(llm_ok("93%", population="bottled water", phenomenon="contains microplastics")),
    )
    trace = extract_claim_with_trace(text, client)
    assert isinstance(trace.result, Claim)
    assert trace.attempts_used == 2
    assert trace.attempts[0].accepted is False and "invalid JSON" in trace.attempts[0].error
    assert trace.attempts[1].accepted is True
    repair_prompt = transport.calls[1]["payload"]["messages"][1]["content"]
    assert "rejected" in repair_prompt and "invalid JSON" in repair_prompt


def test_invalid_json_twice_is_extraction_failed_and_stops_at_two_calls():
    client, transport = fake_client(ollama_chat_response("nope"), ollama_chat_response("still nope"))
    result = extract_claim("93% of bottled water contains microplastics.", client)
    assert isinstance(result, ExtractionFailure) and result.reason_code == "extraction_failed"
    assert len(transport.calls) == 2


def test_missing_required_field_is_a_schema_violation():
    client, _ = fake_client(ollama_chat_response({"claim_text": "x"}), ollama_chat_response({"claim_text": "x"}))
    trace = extract_claim_with_trace("Coffee is good for you.", client)
    assert isinstance(trace.result, ExtractionFailure) and trace.result.reason_code == "extraction_failed"
    assert "schema violation" in trace.attempts[0].error


def test_wrong_type_is_a_schema_violation():
    bad = llm_ok("93%") | {"checkable": "yes please"}
    client, _ = fake_client(ollama_chat_response(bad), ollama_chat_response(bad))
    trace = extract_claim_with_trace("93% of bottled water contains microplastics.", client)
    assert trace.result.reason_code == "extraction_failed"
    assert "checkable" in trace.attempts[0].error


def test_json_array_is_rejected():
    client, _ = fake_client(ollama_chat_response("[1,2,3]"), ollama_chat_response("[1,2,3]"))
    assert extract_claim("93% of bottled water contains microplastics.", client).reason_code == "extraction_failed"


def test_hallucinated_statistic_is_rejected_then_falls_back_to_the_text_number():
    # Model invents "50%" that is not in the text (twice). Text has exactly one number,
    # so the deterministic engine supplies it and the method is marked regex_fallback.
    text = "93% of bottled water contains microplastics."
    bad = llm_ok("50%", population="bottled water", phenomenon="contains microplastics")
    client, _ = fake_client(ollama_chat_response(bad), ollama_chat_response(bad))
    trace = extract_claim_with_trace(text, client)
    assert isinstance(trace.result, Claim)
    assert trace.result.extraction_method == "regex_fallback"
    assert trace.result.target.number.value == 93.0
    assert "verbatim" in trace.attempts[0].error


def test_hallucinated_statistic_with_ambiguous_text_is_extraction_failed():
    # Two numbers in the text: we refuse to guess which one the model meant.
    text = "Walking about 7,000 steps a day can reduce your risk of premature death by up to 70%."
    bad = llm_ok("65%", phenomenon="risk of premature death")
    client, _ = fake_client(ollama_chat_response(bad), ollama_chat_response(bad))
    result = extract_claim(text, client)
    assert isinstance(result, ExtractionFailure) and result.reason_code == "extraction_failed"


def test_statistic_with_two_numbers_is_rejected():
    text = "Walking about 7,000 steps a day can reduce your risk of premature death by up to 70%."
    two = llm_ok("7,000 steps a day can reduce your risk of premature death by up to 70%")
    good = llm_ok("up to 70%", phenomenon="risk of premature death", qualifier="up to")
    client, _ = fake_client(ollama_chat_response(two), ollama_chat_response(good))
    trace = extract_claim_with_trace(text, client)
    assert "exactly one number" in trace.attempts[0].error
    assert isinstance(trace.result, Claim) and trace.result.target.number.value == 70.0
    assert trace.result.target.number.comparator == "up_to"
    assert trace.result.target.direction == "decrease"


def test_checkable_without_statistic_text_is_rejected():
    out = llm_ok(None, phenomenon="x")
    client, _ = fake_client(ollama_chat_response(out), ollama_chat_response(out))
    trace = extract_claim_with_trace("93% of bottled water contains microplastics.", client)
    assert "requires statistic_text" in trace.attempts[0].error


# --- infrastructure errors are NOT extraction failures ------------------


def test_model_timeout_propagates():
    client, _ = fake_client(LLMTimeoutError("timed out"))
    with pytest.raises(LLMTimeoutError):
        extract_claim("93% of bottled water contains microplastics.", client)


def test_model_unavailable_propagates():
    client, _ = fake_client(LLMUnavailableError("down"))
    with pytest.raises(LLMUnavailableError):
        extract_claim("93% of bottled water contains microplastics.", client)


# --- trace ---------------------------------------------------------------


def test_trace_records_latency_and_model():
    client, _ = fake_client(ollama_chat_response(llm_ok("93%", phenomenon="contains microplastics")))
    trace = extract_claim_with_trace("93% of bottled water contains microplastics.", client)
    assert trace.model == "qwen3:8b"
    assert trace.attempts_used == 1
    assert trace.total_latency_ms >= 0
    assert trace.llm_output is not None and trace.llm_output.statistic_text == "93%"
