"""Real StageEvents persisted by the worker. No timers and no percentages."""

from __future__ import annotations

from pathlib import Path

from sourceroot.api.models import investigation_view
from sourceroot.api.store import InMemoryInvestigationStore
from sourceroot.api.submit import queue_submission
from sourceroot.inputs.models import InputArtifact, InputType
from sourceroot.investigation.models import InvestigationStage, InvestigationStatus
from sourceroot.investigation.runner import InvestigationRunner
from sourceroot.persistence.codec import dump_result, load_result
from sourceroot.worker.jobs import perform
from tests.test_api import ART, FakeRunner, MemoryQueue, _client, _completed, _report
from tests.test_investigation import (
    CLINICS,
    LIVESTOCK,
    Segmenter,
    SplitSearch,
    _candidate,
    _clock,
    _reply,
)
from tests.comparison.test_compare import LIVESTOCK_HTML, LIVESTOCK_URL
from tests.fakes import fake_client, fake_fetcher, html_response
from tests.retrieval.test_federated import router_for
from tests.retrieval.test_retrieve import FAO, cand
from tests.comparison.test_compare import _with_page


class EmptySegmenter:
    def segment(self, text: str) -> list:
        return []


class CountingStore(InMemoryInvestigationStore):
    def __init__(self) -> None:
        super().__init__()
        self.appends = 0

    def append_event(self, investigation_id: str, event) -> None:
        self.appends += 1
        super().append_event(investigation_id, event)


def test_runner_events_are_real_and_ordered():
    artifact = InputArtifact(artifact_id=ART, input_type=InputType.TEXT, original_text="No checkable sentence here.")
    seen: list[str] = []
    result = InvestigationRunner(segmenter=EmptySegmenter(), clock=_clock).run(
        artifact, investigation_id="progress-empty", on_progress=lambda event: seen.append(event.stage.value),
    )
    assert seen == [event.stage.value for event in result.stage_events]
    assert seen == ["RECEIVED", "UNDERSTANDING_CONTENT", "EXTRACTING_CLAIMS", "COMPLETE"]
    assert [event.sequence for event in result.stage_events] == [1, 2, 3, 4]
    assert result.investigation.current_stage is InvestigationStage.COMPLETE


def test_worker_persists_events_and_a_reload_keeps_their_order():
    artifact = InputArtifact(artifact_id=ART, input_type=InputType.TEXT, original_text="No checkable sentence here.")
    store = CountingStore()
    store.put(queue_submission(artifact, "progress-worker"))
    result = perform(
        "progress-worker",
        runner=InvestigationRunner(segmenter=EmptySegmenter(), clock=_clock),
        store=store,
    )
    assert result is not None
    assert store.appends == 4
    stored = store.get("progress-worker")
    assert stored is not None
    assert [event.sequence for event in stored.stage_events] == [1, 2, 3, 4]
    assert stored.investigation.current_stage is InvestigationStage.COMPLETE
    restored = load_result(dump_result(stored))
    assert [event.stage.value for event in restored.stage_events] == [
        "RECEIVED", "UNDERSTANDING_CONTENT", "EXTRACTING_CLAIMS", "COMPLETE",
    ]


def test_two_claims_keep_separate_progress_and_a_partial_result(tmp_path):
    page = _with_page(cand(FAO), LIVESTOCK_URL)
    providers = {
        name: SplitSearch(label, [page] if name == "openalex" else [], "clinics")
        for name, label in (("openalex", "openalex"), ("crossref", "crossref"), ("searxng", "web_search"))
    }
    fetcher, _transport = fake_fetcher({LIVESTOCK_URL: html_response(LIVESTOCK_HTML)}, blob_dir=tmp_path)
    client, _llm = fake_client(_reply(), _reply())
    text = f"{LIVESTOCK} {CLINICS}"
    artifact = InputArtifact(artifact_id=ART, input_type=InputType.TEXT, original_text=text)
    store = InMemoryInvestigationStore()
    store.put(queue_submission(artifact, "progress-partial"))
    result = perform(
        "progress-partial",
        runner=InvestigationRunner(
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
        ),
        store=store,
    )
    assert result is not None and result.status is InvestigationStatus.PARTIAL
    good, bad = result.claims
    assert good.status.value == "COMPLETE"
    assert bad.status.value == "FAILED"
    search_ids = {
        event.claim_id for event in result.stage_events if event.stage is InvestigationStage.SEARCHING_SOURCES
    }
    assert search_ids == {good.claim_run_id, bad.claim_run_id}
    reloaded = store.load_events("progress-partial")
    assert [event.sequence for event in reloaded] == list(range(1, len(reloaded) + 1))
    assert {event.claim_id for event in reloaded if event.claim_id} == search_ids
    view = investigation_view(store.get("progress-partial"))
    assert view.current_stage == "PARTIAL"
    assert view.status == "PARTIAL"
    assert [claim.status for claim in view.claims] == ["COMPLETE", "FAILED"]
    assert view.report_available is True
    assert "percent" not in view.model_dump()


def test_worker_failure_records_a_terminal_event_without_a_traceback():
    artifact = InputArtifact(artifact_id=ART, input_type=InputType.TEXT, original_text="hello")
    store = InMemoryInvestigationStore()
    store.put(queue_submission(artifact, "progress-fail"))
    failed = perform(
        "progress-fail",
        runner=FakeRunner(error=RuntimeError("secret traceback token")),
        store=store,
    )
    assert failed is not None and failed.status is InvestigationStatus.FAILED
    assert failed.stage_events[-1].stage is InvestigationStage.FAILED
    assert failed.stage_events[-1].message == "investigation failed"
    assert "secret" not in failed.model_dump_json()
    assert store.get("progress-fail").investigation.current_stage is InvestigationStage.FAILED


def test_api_progress_and_report_availability():
    report = _report("The treaty was signed in Paris.")
    runner = FakeRunner(lambda investigation_id, artifact: _completed(
        investigation_id, artifact, reports=[report],
    ))
    client = _client(runner, queue=MemoryQueue())
    created = client.post("/api/investigations", json={"input_type": "text", "text": report.original_claim})
    body = created.json()
    assert body["status"] == "QUEUED"
    assert body["current_stage"] == "RECEIVED"
    assert body["report_available"] is False
    waiting = client.get(f"/api/investigations/{body['id']}/report")
    assert waiting.status_code == 404
    assert waiting.json()["detail"] == "report not ready"
    perform(body["id"], runner=runner, store=client.app.state.store)
    fetched = client.get(f"/api/investigations/{body['id']}")
    payload = fetched.json()
    assert payload["status"] == "COMPLETE"
    assert payload["current_stage"] == "COMPLETE"
    assert payload["report_available"] is True
    assert payload["progress"][0]["stage"] == "RECEIVED"
    assert "percent" not in payload
    ready = client.get(f"/api/investigations/{body['id']}/report")
    assert ready.status_code == 200


def test_progress_modules_do_not_simulate_a_percentage():
    root = Path(__file__).parents[1] / "sourceroot"
    for relative in ("worker/jobs.py", "investigation/runner.py", "api/routes.py"):
        source = (root / relative).read_text(encoding="utf-8")
        assert "sleep(" not in source
        assert "progress +=" not in source
        assert "random." not in source
