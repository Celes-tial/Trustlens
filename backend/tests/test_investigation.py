"""Investigation orchestration. Offline fakes only; no network."""

from __future__ import annotations

import ast
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from PIL import Image

from sourceroot.claims import ClaimCandidate
from sourceroot.inputs.image_services import OCRResult, QRResult
from sourceroot.inputs.models import InputArtifact, InputType
from sourceroot.investigation import InvestigationStage, InvestigationStatus, run_investigation, validate_transitions
from sourceroot.services.search import SearchResult, SearchTimeoutError
from tests.comparison.test_compare import LIVESTOCK_HTML, LIVESTOCK_URL, MISSING_URL, _with_page
from tests.fakes import FakeResponse, FakeSearchProvider, fake_client, fake_fetcher, html_response, ollama_chat_response
from tests.retrieval.test_federated import router_for
from tests.retrieval.test_retrieve import FAO, cand

ART = UUID("00000000-0000-4000-8000-000000000015")
WHEN = datetime(2026, 10, 1, tzinfo=timezone.utc)
LIVESTOCK = "Livestock accounts for 14.5% of human-caused greenhouse gas emissions."
CLINICS = "70% of clinics reported a shorter wait."
PASSAGE_FACT = "14.5 percent of all human-caused greenhouse gas emissions"
GLOBAL = [
    InvestigationStage.RECEIVED,
    InvestigationStage.UNDERSTANDING_CONTENT,
    InvestigationStage.EXTRACTING_CLAIMS,
]
CLAIM = [
    InvestigationStage.SEARCHING_SOURCES,
    InvestigationStage.TRACING_SOURCES,
    InvestigationStage.COMPARING_EVIDENCE,
    InvestigationStage.ANALYZING_STANCE,
    InvestigationStage.ANALYZING_SOURCES,
    InvestigationStage.APPLYING_VERDICT,
    InvestigationStage.BUILDING_REPORT,
]


class Segmenter:
    def __init__(self, candidates: list[ClaimCandidate]):
        self.candidates = candidates
        self.calls = 0

    def segment(self, text: str) -> list[ClaimCandidate]:
        self.calls += 1
        return [item for item in self.candidates if item.text in text]


class Boom:
    def segment(self, text: str) -> list[ClaimCandidate]:
        raise RuntimeError("segmenter exploded")


class SplitSearch:
    """Return candidates, except queries for one phenomenon, which time out."""

    def __init__(self, name: str, candidates: list, needle: str):
        self.name = name
        self.candidates = candidates
        self.needle = needle
        self.calls: list[str] = []

    def search(self, query: str, *, limit: int):
        self.calls.append(query)
        if self.needle in query.lower():
            raise SearchTimeoutError(self.name)
        return SearchResult(
            provider=self.name, query=query, candidates=list(self.candidates),
            latency_ms=1.0, raw_count=len(self.candidates),
        )


class OCR:
    def __init__(self, text: str, warning: str):
        self.calls = 0
        self.text = text
        self.warning = warning

    def extract_text(self, image, data: bytes) -> OCRResult:
        self.calls += 1
        return OCRResult(text=self.text, warnings=[self.warning], provider="fake")


class QR:
    def decode(self, image, data: bytes) -> list[QRResult]:
        return []


def _clock() -> datetime:
    return WHEN


def _candidate(text: str, *, phenomenon: str, population: str | None = None, number: str | None = None):
    return ClaimCandidate(
        text=text,
        claim_type="statistical" if number else "factual",
        phenomenon=phenomenon,
        population=population,
        statistic_text=number,
    )


def _reply():
    return ollama_chat_response({
        "stance": "supports",
        "confidence": 0.9,
        "rationale": "The passage states the same livestock figure.",
        "grounded_facts": [PASSAGE_FACT],
    })


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 16), "red").save(buf, format="PNG")
    return buf.getvalue()


def _strip_elapsed(value):
    if isinstance(value, dict):
        return {key: _strip_elapsed(item) for key, item in value.items() if key != "elapsed_ms"}
    if isinstance(value, list):
        return [_strip_elapsed(item) for item in value]
    return value


def _livestock(tmp_path, *, pages: dict | None = None, providers=None, replies: int = 2):
    page = _with_page(cand(FAO), LIVESTOCK_URL)
    if providers is None:
        providers = {
            "openalex": FakeSearchProvider(default=[page], name="openalex"),
            "crossref": FakeSearchProvider(default=[], name="crossref"),
            "searxng": FakeSearchProvider(default=[], name="web_search"),
        }
    fetcher, transport = fake_fetcher(pages or {LIVESTOCK_URL: html_response(LIVESTOCK_HTML)}, blob_dir=tmp_path)
    client, llm = fake_client(*[_reply() for _ in range(replies)])
    result = run_investigation(
        InputArtifact(artifact_id=ART, input_type=InputType.TEXT, original_text=LIVESTOCK),
        segmenter=Segmenter([_candidate(
            LIVESTOCK, phenomenon="livestock greenhouse gas emissions",
            population="human-caused greenhouse gas emissions", number="14.5%",
        )]),
        router=router_for(**providers),
        fetcher=fetcher,
        stance_client=client,
        isolate=False,
        clock=_clock,
        investigation_id="investigation-livestock",
    )
    return result, transport, llm


def test_text_investigation_reaches_one_supported_report(tmp_path):
    result, transport, _ = _livestock(tmp_path)
    assert result.status is InvestigationStatus.COMPLETE
    assert result.claim_count == 1 and result.completed_claim_count == 1
    assert result.input_summary.text == LIVESTOCK
    run = result.claims[0]
    assert run.search_result is not None and run.provenance_graph is not None
    assert run.comparison is not None and run.stance is not None
    assert run.source_intelligence is not None
    assert run.verdict is not None and run.report is not None
    assert run.verdict.verdict == "SUPPORTED"
    assert run.report.verdict is not None
    assert run.report.verdict.label == run.verdict.verdict
    assert run.report.verdict.reason_codes == run.verdict.reason_codes
    assert run.report.original_claim == LIVESTOCK
    assert PASSAGE_FACT in run.report.evidence_items[0].exact_text
    assert run.stance.classifications[0].stance == "supports"
    assert run.verdict.supporting_origin_count == 1
    assert run.report.evidence_summary.independent_support_origins == 1
    assert transport.calls == [LIVESTOCK_URL]
    stages = [event.stage for event in result.stage_events]
    assert stages == [*GLOBAL, *CLAIM, InvestigationStage.COMPLETE]
    assert InvestigationStage.RETRIEVING_DOCUMENTS not in stages
    assert [event.sequence for event in result.stage_events] == list(range(1, len(stages) + 1))
    assert all(event.claim_id == run.claim_run_id for event in result.stage_events if event.stage in CLAIM)
    assert all(event.claim_id is None for event in result.stage_events if event.stage in (*GLOBAL, InvestigationStage.COMPLETE))
    validate_transitions(result.stage_events)


def test_no_checkable_claims_does_not_search():
    provider = FakeSearchProvider(default=[], name="openalex")
    segmenter = Segmenter([ClaimCandidate(text="Have a great day!", claim_type="factual", checkable=False)])
    result = run_investigation(
        InputArtifact(artifact_id=ART, input_type=InputType.TEXT, original_text="Have a great day!"),
        segmenter=segmenter,
        router=router_for(openalex=provider),
        clock=_clock,
        investigation_id="investigation-none",
    )
    assert result.status is InvestigationStatus.COMPLETE
    assert result.terminal_code == "NO_CHECKABLE_CLAIMS"
    assert result.claim_count == 0 and result.claims == [] and result.reports == []
    assert provider.calls == [] and segmenter.calls == 1
    assert [event.stage for event in result.stage_events] == [*GLOBAL, InvestigationStage.COMPLETE]


def test_two_claims_keep_separate_insufficient_results():
    first = "The treaty was signed in Paris."
    second = "The hearing was held in Geneva."
    provider = FakeSearchProvider(default=[], name="web_search")
    client, llm = fake_client()
    result = run_investigation(
        InputArtifact(artifact_id=ART, input_type=InputType.TEXT, original_text=f"{first} {second}"),
        segmenter=Segmenter([
            _candidate(first, phenomenon="Paris climate treaty"),
            _candidate(second, phenomenon="Geneva hearing"),
        ]),
        router=router_for(searxng=provider),
        stance_client=client,
        isolate=False,
        clock=_clock,
        investigation_id="investigation-two",
    )
    assert result.status is InvestigationStatus.COMPLETE
    assert result.claim_count == 2 and result.failed_claim_count == 0
    assert [run.claim.source_text for run in result.claims] == [first, second]
    assert len(result.reports) == 2
    assert {run.verdict.verdict for run in result.claims} == {"INSUFFICIENT_EVIDENCE"}
    assert all("NO_GROUNDED_EVIDENCE" in run.verdict.reason_codes for run in result.claims)
    assert result.claims[0].claim_run_id != result.claims[1].claim_run_id
    assert result.reports[0].original_claim != result.reports[1].original_claim
    joined = " ".join(query for query, _limit in provider.calls).lower()
    assert "paris" in joined and "geneva" in joined
    assert llm.calls == []
    claim_ids = {event.claim_id for event in result.stage_events if event.stage is InvestigationStage.SEARCHING_SOURCES}
    assert claim_ids == {run.claim_run_id for run in result.claims}


def test_one_claim_can_fail_search_without_dropping_the_other(tmp_path):
    page = _with_page(cand(FAO), LIVESTOCK_URL)
    providers = {
        name: SplitSearch(label, [page] if name == "openalex" else [], "clinics")
        for name, label in (("openalex", "openalex"), ("crossref", "crossref"), ("searxng", "web_search"))
    }
    fetcher, transport = fake_fetcher({LIVESTOCK_URL: html_response(LIVESTOCK_HTML)}, blob_dir=tmp_path)
    client, _ = fake_client(_reply(), _reply())
    result = run_investigation(
        InputArtifact(artifact_id=ART, input_type=InputType.TEXT, original_text=f"{LIVESTOCK} {CLINICS}"),
        segmenter=Segmenter([
            _candidate(
                LIVESTOCK, phenomenon="livestock greenhouse gas emissions",
                population="human-caused greenhouse gas emissions", number="14.5%",
            ),
            _candidate(CLINICS, phenomenon="clinics reported a shorter wait", number="70%"),
        ]),
        router=router_for(**providers),
        fetcher=fetcher,
        stance_client=client,
        isolate=False,
        clock=_clock,
        investigation_id="investigation-partial",
    )
    assert result.status is InvestigationStatus.PARTIAL
    assert result.completed_claim_count == 1 and result.failed_claim_count == 1
    good, bad = result.claims
    assert good.report is not None and good.verdict.verdict == "SUPPORTED"
    assert bad.search_result is not None and bad.search_result.status == "failed"
    assert bad.report is None and bad.comparison is None
    assert any(failure.code == "SEARCH_FAILED" for failure in bad.failures)
    assert transport.calls == [LIVESTOCK_URL]
    assert result.reports == [good.report]


def test_unusable_input_fails_before_search():
    provider = FakeSearchProvider(default=[], name="openalex")
    result = run_investigation(
        InputArtifact(artifact_id=ART, input_type=InputType.URL, source_url="https://example.com/story"),
        segmenter=Segmenter([]),
        router=router_for(openalex=provider),
        clock=_clock,
        investigation_id="investigation-bad",
    )
    assert result.status is InvestigationStatus.FAILED
    assert result.terminal_code == "INPUT_FAILED"
    assert result.failures[0].code == "INPUT_FAILED"
    assert result.failures[0].detail["kind"] == "invalid"
    assert provider.calls == []
    assert [event.stage for event in result.stage_events] == [
        InvestigationStage.RECEIVED,
        InvestigationStage.UNDERSTANDING_CONTENT,
        InvestigationStage.FAILED,
    ]


def test_claim_extraction_failure_does_not_search():
    provider = FakeSearchProvider(default=[], name="openalex")
    result = run_investigation(
        InputArtifact(artifact_id=ART, input_type=InputType.TEXT, original_text=LIVESTOCK),
        segmenter=Boom(),
        router=router_for(openalex=provider),
        clock=_clock,
        investigation_id="investigation-extract",
    )
    assert result.status is InvestigationStatus.FAILED
    assert result.terminal_code == "CLAIM_EXTRACTION_FAILED"
    assert provider.calls == []


def test_search_with_no_hits_still_builds_an_insufficient_report():
    provider = FakeSearchProvider(default=[], name="web_search")
    client, llm = fake_client()
    text = "The treaty was signed in Paris."
    result = run_investigation(
        InputArtifact(artifact_id=ART, input_type=InputType.TEXT, original_text=text),
        segmenter=Segmenter([_candidate(text, phenomenon="Paris climate treaty")]),
        router=router_for(searxng=provider),
        stance_client=client,
        isolate=False,
        clock=_clock,
        investigation_id="investigation-empty",
    )
    run = result.claims[0]
    assert result.status is InvestigationStatus.COMPLETE
    assert run.search_result.status == "no_results"
    assert run.comparison is not None and run.comparison.sources_selected == 0
    assert run.verdict.verdict == "INSUFFICIENT_EVIDENCE"
    assert run.report is not None and run.report.verdict.label == "INSUFFICIENT_EVIDENCE"
    assert llm.calls == []
    assert provider.calls


def test_a_failed_fetch_keeps_the_source_that_worked(tmp_path):
    missing = _with_page(cand(FAO), MISSING_URL)
    found = _with_page(cand(dict(
        id="https://openalex.org/W_OK",
        doi="https://doi.org/10.0000/ok-report",
        title="Livestock greenhouse gas emissions assessment",
        abstract="A second livestock greenhouse gas assessment.",
    )), LIVESTOCK_URL)
    providers = {
        "openalex": FakeSearchProvider(default=[missing, found], name="openalex"),
        "crossref": FakeSearchProvider(default=[], name="crossref"),
        "searxng": FakeSearchProvider(default=[], name="web_search"),
    }
    fetcher, transport = fake_fetcher({
        MISSING_URL: FakeResponse(404, b"gone", {"content-type": "text/plain"}),
        LIVESTOCK_URL: html_response(LIVESTOCK_HTML),
    }, blob_dir=tmp_path)
    client, _ = fake_client(_reply(), _reply())
    result = run_investigation(
        InputArtifact(artifact_id=ART, input_type=InputType.TEXT, original_text=LIVESTOCK),
        segmenter=Segmenter([_candidate(
            LIVESTOCK, phenomenon="livestock greenhouse gas emissions",
            population="human-caused greenhouse gas emissions", number="14.5%",
        )]),
        router=router_for(**providers),
        fetcher=fetcher,
        stance_client=client,
        isolate=False,
        clock=_clock,
        investigation_id="investigation-fetch",
    )
    run = result.claims[0]
    assert result.status is InvestigationStatus.PARTIAL
    assert run.verdict.verdict == "SUPPORTED"
    assert run.report.processing_status == "partial"
    assert "SOURCE_FETCH_FAILED" in run.report.limitations
    assert PASSAGE_FACT in run.report.evidence_items[0].exact_text
    assert set(transport.calls) == {MISSING_URL, LIVESTOCK_URL}


def test_a_stance_failure_keeps_the_comparison(tmp_path):
    from sourceroot.services.llm import LLMUnavailableError

    page = _with_page(cand(FAO), LIVESTOCK_URL)
    providers = {
        "openalex": FakeSearchProvider(default=[page], name="openalex"),
        "crossref": FakeSearchProvider(default=[], name="crossref"),
        "searxng": FakeSearchProvider(default=[], name="web_search"),
    }
    fetcher, _ = fake_fetcher({LIVESTOCK_URL: html_response(LIVESTOCK_HTML)}, blob_dir=tmp_path)
    client, _ = fake_client(LLMUnavailableError("down"), LLMUnavailableError("down"))
    result = run_investigation(
        InputArtifact(artifact_id=ART, input_type=InputType.TEXT, original_text=LIVESTOCK),
        segmenter=Segmenter([_candidate(
            LIVESTOCK, phenomenon="livestock greenhouse gas emissions",
            population="human-caused greenhouse gas emissions", number="14.5%",
        )]),
        router=router_for(**providers),
        fetcher=fetcher,
        stance_client=client,
        isolate=False,
        clock=_clock,
        investigation_id="investigation-stance",
    )
    run = result.claims[0]
    assert result.status is InvestigationStatus.PARTIAL
    assert run.comparison is not None and run.comparison.sources[0].passages
    assert run.stance is not None and run.stance.failures
    assert run.report is not None
    assert PASSAGE_FACT in run.comparison.sources[0].passages[0].text


def test_same_inputs_serialize_to_the_same_json(tmp_path):
    page = _with_page(cand(FAO), LIVESTOCK_URL)
    providers = {
        "openalex": FakeSearchProvider(default=[page], name="openalex"),
        "crossref": FakeSearchProvider(default=[], name="crossref"),
        "searxng": FakeSearchProvider(default=[], name="web_search"),
    }
    first, _, _ = _livestock(tmp_path, providers=providers)
    second, _, _ = _livestock(tmp_path, providers=providers)
    dumped = _strip_elapsed(first.model_dump(mode="json"))
    again = _strip_elapsed(second.model_dump(mode="json"))
    assert dumped == again
    encoded = json.dumps(dumped)
    assert "abstract_inverted_index" not in encoded
    assert "chain_of_thought" not in encoded
    assert "ProvenanceGraph" not in encoded


def test_image_input_keeps_the_ocr_warning_and_does_not_search():
    provider = FakeSearchProvider(default=[], name="openalex")
    ocr = OCR("Have a great day!", "OCR confidence is low")
    result = run_investigation(
        InputArtifact(artifact_id=ART, input_type=InputType.IMAGE, payload=_png()),
        segmenter=Segmenter([ClaimCandidate(text="Have a great day!", claim_type="factual", checkable=False)]),
        router=router_for(openalex=provider),
        ocr=ocr,
        qr=QR(),
        clock=_clock,
        investigation_id="investigation-image",
    )
    assert result.status is InvestigationStatus.COMPLETE
    assert result.terminal_code == "NO_CHECKABLE_CLAIMS"
    assert result.input_summary.input_type == "image"
    assert "OCR confidence is low" in result.warnings
    assert ocr.calls == 1 and provider.calls == []


def test_runner_does_not_import_provider_clients_or_sleep():
    source = Path(__file__).resolve().parents[1] / "sourceroot" / "investigation" / "runner.py"
    text = source.read_text(encoding="utf-8")
    assert "sleep(" not in text
    imported = {
        alias.name
        for node in ast.parse(text).body
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert imported.isdisjoint({
        "httpx", "OllamaClient", "OpenAlexClient", "CrossrefClient", "SearXNGClient", "Fetcher",
    })
