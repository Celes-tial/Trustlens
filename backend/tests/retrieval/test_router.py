"""SearchRouter: deterministic plans and offline execution. No network."""

from __future__ import annotations

from uuid import uuid4

from sourceroot.claims import AtomicClaim
from sourceroot.contracts import Claim, ClaimTarget, Document, RetrievalCandidate
from sourceroot.numbers import normalize_number
from sourceroot.pipeline.query import build_queries, build_web_queries
from sourceroot.pipeline.retrieve import prescreen
from sourceroot.pipeline.router import SearchRouter, build_search_context
from sourceroot.services.search import SearchHTTPError, SearchTimeoutError, SearchUnavailableError
from tests.fakes import FakeSearchProvider

DOI = "10.1186/2041-7136-4-1"


def _claim(kind: str, text: str, **kwargs) -> AtomicClaim:
    return AtomicClaim(
        artifact_id=uuid4(),
        claim_type=kind,  # type: ignore[arg-type]
        source_text=text,
        char_start=0,
        char_end=len(text),
        normalized_text=text,
        **kwargs,
    )


def statistical_claim() -> AtomicClaim:
    number = normalize_number("14.5%")
    assert number is not None
    text = "Livestock accounts for 14.5% of human-caused greenhouse gas emissions."
    target = ClaimTarget(
        number=number,
        phenomenon="livestock greenhouse gas emissions",
        population="human-caused greenhouse gas emissions",
    )
    return AtomicClaim(
        artifact_id=uuid4(),
        claim_type="statistical",
        source_text=text,
        char_start=0,
        char_end=len(text),
        normalized_text=text,
        number=number,
        phenomenon=target.phenomenon,
        population=target.population,
        statistical_claim=Claim(
            raw_text=text,
            normalized_text=text,
            target=target,
            extraction_method="regex_fallback",
        ),
    )


def _selected(plan) -> list[str]:
    return [choice.provider for choice in plan.selected]


def _skipped(plan) -> list[str]:
    return [choice.provider for choice in plan.skipped]


def _plan(kind: str, text: str, *, input_type: str = "text", **kwargs):
    if kind in {"comparative", "other_checkable"}:
        return build_search_context(
            input_type=input_type, claim_type=kind, claim_text=text, **kwargs,
        )
    claim = _claim(kind, text, **{k: v for k, v in kwargs.items() if k in {
        "number", "attribution", "entities", "phenomenon",
    }})
    extra = {k: v for k, v in kwargs.items() if k not in {
        "number", "attribution", "entities", "phenomenon",
    }}
    return build_search_context(claim, input_type=input_type, **extra)


def _candidate(provider: str, doi: str, *, found_by: list[str] | None = None, abstract: str | None = None):
    title = "Livestock greenhouse gas emissions inventory"
    return RetrievalCandidate(
        document=Document(
            canonical_key=f"doi:{doi}",
            doi=doi,
            url=f"https://doi.org/{doi}",
            title=title,
        ),
        provider=provider,  # type: ignore[arg-type]
        rank_in_provider=1,
        external_id=f"https://doi.org/{doi}",
        abstract=abstract if abstract is not None else title,
        found_by=found_by if found_by is not None else [],
    )


def _router(**providers) -> SearchRouter:
    return SearchRouter(providers, per_query_limit=3, max_queries=1, max_results=10)


def _trio(oa, cr, web) -> SearchRouter:
    return _router(openalex=oa, crossref=cr, searxng=web)


# --- routing -----------------------------------------------------------------


def test_statistical_selects_all_three_with_reasons():
    plan = SearchRouter().plan(_plan("statistical", "Livestock accounts for 14.5% of emissions."))
    assert _selected(plan) == ["openalex", "crossref", "searxng"]
    assert _skipped(plan) == []
    reasons = {choice.provider: choice.reason for choice in plan.selected}
    assert "statistical" in reasons["openalex"]
    assert "DOI" in reasons["crossref"]
    assert "web" in reasons["searxng"]
    assert plan.signals.requires_scholarly is True
    assert plan.signals.requires_web is True
    assert plan.warnings == []


def test_factual_without_research_signal_is_web_only():
    plan = SearchRouter().plan(_plan("factual", "Paris is the capital of France."))
    assert _selected(plan) == ["searxng"]
    assert _skipped(plan) == ["openalex", "crossref"]
    assert "no scholarly signal" in plan.skipped[0].reason


def test_factual_with_research_signal_adds_scholarly_indexes():
    plan = SearchRouter().plan(_plan("factual", "A peer-reviewed paper reported the result."))
    assert _selected(plan) == ["openalex", "crossref", "searxng"]


def test_event_selects_web_and_records_news_as_unavailable_capability():
    plan = SearchRouter().plan(_plan("event", "The treaty was signed in Geneva."))
    assert _selected(plan) == ["searxng"]
    assert "openalex" in _skipped(plan) and "crossref" in _skipped(plan)
    assert "news" in _skipped(plan)
    assert "news" not in _selected(plan)
    assert any("news search" in warning for warning in plan.warnings)
    assert plan.signals.requires_news is True


def test_quote_and_attribution_are_web_only_until_a_scholarly_signal():
    quote = SearchRouter().plan(_plan("quotation", "The sky is blue."))
    attributed = SearchRouter().plan(_plan(
        "attribution", "Smith said the sky is blue.", attribution="Smith",
    ))
    named = SearchRouter().plan(build_search_context(
        claim_type="quote_attribution", claim_text="The sky is blue.",
    ))
    assert _selected(quote) == _selected(attributed) == _selected(named) == ["searxng"]
    scholarly = SearchRouter().plan(_plan(
        "quotation", "A journal article quotes the figure.",
    ))
    assert _selected(scholarly) == ["openalex", "crossref", "searxng"]


def test_causal_needs_a_research_signal_for_scholarly_indexes():
    plain = SearchRouter().plan(_plan("causal", "Livestock causes warming."))
    studied = SearchRouter().plan(_plan("causal", "A study found that livestock causes warming."))
    assert _selected(plain) == ["searxng"]
    assert _selected(studied) == ["openalex", "crossref", "searxng"]


def test_comparative_uses_scholarly_indexes_only_with_numeric_context():
    plain = SearchRouter().plan(_plan("comparative", "Beef emits more than chicken."))
    numeric = SearchRouter().plan(_plan(
        "comparative", "Beef emits more than chicken.", has_numbers=True,
    ))
    assert _selected(plain) == ["searxng"]
    assert plain.signals.has_numbers is False
    assert _selected(numeric) == ["openalex", "crossref", "searxng"]


def test_other_checkable_stays_on_the_web_even_with_a_number():
    plan = SearchRouter().plan(_plan(
        "other_checkable", "Something happened to 14.5% of farms.", has_numbers=True,
    ))
    assert _selected(plan) == ["searxng"]
    assert plan.signals.requires_scholarly is False


def test_input_origin_does_not_invent_image_or_video_search():
    text = SearchRouter().plan(build_search_context(statistical_claim(), input_type="text"))
    document = SearchRouter().plan(build_search_context(statistical_claim(), input_type="document"))
    url = SearchRouter().plan(_plan("event", "The treaty was signed in Geneva.", input_type="url"))
    image = SearchRouter().plan(_plan("factual", "Paris is the capital of France.", input_type="image"))
    video = SearchRouter().plan(_plan("event", "The treaty was signed in Geneva.", input_type="video"))
    assert _selected(text) == _selected(document) == ["openalex", "crossref", "searxng"]
    assert _selected(url) == ["searxng"]
    assert url.signals.source_url_present is True
    assert _selected(image) == ["searxng"]
    assert image.signals.requires_image_search is True
    assert "image_search" in _skipped(image) and "image_search" not in _selected(image)
    assert _selected(video) == ["searxng"]
    assert video.signals.requires_video_search is True
    assert "video_search" not in _selected(video)


def test_image_statistical_text_still_uses_scholarly_providers():
    plan = SearchRouter().plan(build_search_context(statistical_claim(), input_type="image"))
    assert _selected(plan) == ["openalex", "crossref", "searxng"]
    assert "image_search" in _skipped(plan)


def test_the_same_context_always_builds_the_same_plan():
    ctx = build_search_context(statistical_claim(), input_type="document")
    assert SearchRouter().plan(ctx).model_dump() == SearchRouter().plan(ctx).model_dump()


def test_a_missing_client_does_not_change_the_plan():
    ctx = build_search_context(statistical_claim())
    assert _selected(SearchRouter({}).plan(ctx)) == ["openalex", "crossref", "searxng"]


# --- execution ---------------------------------------------------------------


def test_all_providers_succeed_and_queries_come_from_the_query_builder():
    claim = statistical_claim()
    target = claim.statistical_claim.target  # type: ignore[union-attr]
    oa = FakeSearchProvider(default=[_candidate("openalex", "10.1000/oa")], name="openalex")
    cr = FakeSearchProvider(default=[_candidate("crossref", "10.1000/cr", found_by=["crossref"])], name="crossref")
    web = FakeSearchProvider(default=[_candidate("web_search", "10.1000/web")], name="web_search")
    run = _trio(oa, cr, web).execute(build_search_context(claim), claim=claim)
    assert run.status == "success"
    assert [item.provider for item in run.executions] == ["openalex", "crossref", "searxng"]
    assert all(item.status == "success" and item.normalized_count == 1 for item in run.executions)
    assert all(item.elapsed_ms is not None and item.elapsed_ms >= 0 for item in run.executions)
    assert run.merged_count == 3 and run.ranked_count == 3
    assert oa.calls == [(build_queries(target, max_queries=1)[0].text, 3)]
    assert cr.calls == oa.calls
    assert web.calls == [(build_web_queries(target, max_queries=1)[0].text, 3)]


def test_same_doi_from_openalex_and_crossref_is_one_source():
    claim = statistical_claim()
    oa = FakeSearchProvider(default=[_candidate("openalex", DOI)], name="openalex")
    cr = FakeSearchProvider(
        default=[_candidate("crossref", DOI, found_by=["crossref"])], name="crossref",
    )
    web = FakeSearchProvider(default=[], name="web_search")
    run = _trio(oa, cr, web).execute(build_search_context(claim), claim=claim)
    assert run.status == "success"
    assert run.raw_count == 2
    assert run.merged_count == 1 and run.ranked_count == 1
    assert run.candidates[0].document.doi == DOI
    assert run.candidates[0].found_by == ["openalex", "crossref"]
    assert run.merged_count != run.raw_count


def test_existing_prescreen_still_scores_the_merged_candidate():
    claim = statistical_claim()
    raw = _candidate(
        "openalex", DOI,
        abstract="Livestock greenhouse gas emissions account for 14.5% of the total.",
    )
    router = _trio(
        FakeSearchProvider(default=[raw], name="openalex"),
        FakeSearchProvider(default=[], name="crossref"),
        FakeSearchProvider(default=[], name="web_search"),
    )
    run = router.execute(build_search_context(claim), claim=claim)
    expected = prescreen(raw, claim.statistical_claim.target)  # type: ignore[union-attr]
    assert run.candidates[0].score == expected.score
    assert run.candidates[0].score > 0
    assert run.candidates[0].score_terms == expected.score_terms


def test_one_provider_returning_nothing_is_still_a_success():
    claim = statistical_claim()
    run = _trio(
        FakeSearchProvider(default=[], name="openalex"),
        FakeSearchProvider(default=[_candidate("crossref", DOI, found_by=["crossref"])], name="crossref"),
        FakeSearchProvider(default=[_candidate("web_search", "10.1000/web")], name="web_search"),
    ).execute(build_search_context(claim), claim=claim)
    assert run.status == "success"
    assert run.executions[0].status == "success" and run.executions[0].normalized_count == 0
    assert run.merged_count == 2


def test_openalex_failure_keeps_the_other_results_and_the_plan():
    claim = statistical_claim()
    ctx = build_search_context(claim)
    router = _trio(
        FakeSearchProvider(default=SearchUnavailableError("down"), name="openalex"),
        FakeSearchProvider(default=[_candidate("crossref", DOI, found_by=["crossref"])], name="crossref"),
        FakeSearchProvider(default=[_candidate("web_search", "10.1000/web")], name="web_search"),
    )
    before = router.plan(ctx)
    run = router.execute(ctx, claim=claim)
    assert run.plan == before
    assert _selected(run.plan) == ["openalex", "crossref", "searxng"]
    assert run.status == "partial"
    assert run.executions[0].status == "unavailable"
    assert run.executions[0].failure_code == "unavailable"
    assert {c.document.doi for c in run.candidates} == {DOI, "10.1000/web"}


def test_crossref_failure_keeps_openalex_and_web_results():
    claim = statistical_claim()
    run = _trio(
        FakeSearchProvider(default=[_candidate("openalex", DOI)], name="openalex"),
        FakeSearchProvider(default=SearchHTTPError("Crossref", 500, "down"), name="crossref"),
        FakeSearchProvider(default=[_candidate("web_search", "10.1000/web")], name="web_search"),
    ).execute(build_search_context(claim), claim=claim)
    assert run.status == "partial"
    assert run.executions[1].failure_code == "http_error"
    assert run.merged_count == 2


def test_searxng_timeout_is_partial_and_stays_selected():
    claim = statistical_claim()
    run = _trio(
        FakeSearchProvider(default=[_candidate("openalex", DOI)], name="openalex"),
        FakeSearchProvider(default=[_candidate("crossref", DOI, found_by=["crossref"])], name="crossref"),
        FakeSearchProvider(default=SearchTimeoutError("slow"), name="web_search"),
    ).execute(build_search_context(claim), claim=claim)
    assert run.status == "partial"
    web = run.executions[2]
    assert web.provider == "searxng" and web.status == "unavailable"
    assert web.failure_code == "timeout" and web.failure and web.failure.startswith("timeout:")
    assert run.merged_count == 1
    assert "searxng" in _selected(run.plan)


def test_a_malformed_provider_does_not_drop_the_others():
    class Malformed:
        name = "crossref"

        def search(self, query: str, *, limit: int):
            raise RuntimeError("malformed provider result")

    claim = statistical_claim()
    run = _trio(
        FakeSearchProvider(default=[_candidate("openalex", DOI)], name="openalex"),
        Malformed(),
        FakeSearchProvider(default=[], name="web_search"),
    ).execute(build_search_context(claim), claim=claim)
    assert run.status == "partial"
    assert run.executions[1].failure_code == "error"
    assert "malformed" in (run.executions[1].failure or "")
    assert run.candidates[0].document.doi == DOI


def test_event_can_succeed_with_only_searxng():
    ctx = _plan("event", "The treaty was signed in Geneva.")
    web = FakeSearchProvider(default=[_candidate("web_search", "10.1000/web")], name="web_search")
    run = _router(searxng=web).execute(ctx)
    assert _selected(run.plan) == ["searxng"]
    assert run.status == "success"
    assert len(run.executions) == 1 and run.executions[0].query_count == 1
    assert run.ranked_count == 1


def test_every_provider_failing_is_not_an_empty_success():
    claim = statistical_claim()
    run = _trio(
        FakeSearchProvider(default=SearchUnavailableError("oa"), name="openalex"),
        FakeSearchProvider(default=SearchTimeoutError("cr"), name="crossref"),
        FakeSearchProvider(default=SearchUnavailableError("web"), name="web_search"),
    ).execute(build_search_context(claim), claim=claim)
    assert run.status == "failed"
    assert run.candidates == [] and run.merged_count == 0
    assert all(item.status == "unavailable" for item in run.executions)


def test_successful_providers_with_no_hits_are_no_results():
    claim = statistical_claim()
    run = _trio(
        FakeSearchProvider(default=[], name="openalex"),
        FakeSearchProvider(default=[], name="crossref"),
        FakeSearchProvider(default=[], name="web_search"),
    ).execute(build_search_context(claim), claim=claim)
    assert run.status == "no_results"
    assert all(item.status == "success" and item.normalized_count == 0 for item in run.executions)
    assert run.candidates == []


def test_unregistered_providers_stay_selected_and_fail_the_run():
    claim = statistical_claim()
    ctx = build_search_context(claim)
    run = SearchRouter({}).execute(ctx, claim=claim)
    assert _selected(run.plan) == ["openalex", "crossref", "searxng"]
    assert run.status == "failed"
    assert all(item.status == "unavailable" and item.failure_code == "unavailable" for item in run.executions)
    assert "not registered" in (run.executions[0].failure or "")
