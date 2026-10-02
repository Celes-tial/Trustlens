"""Worker behavior with a fake runner and the in-memory store. No Redis."""

from __future__ import annotations

from sourceroot.api.store import InMemoryInvestigationStore
from sourceroot.api.submit import queue_submission
from sourceroot.inputs.models import InputArtifact, InputType
from sourceroot.investigation.models import InvestigationStatus
from sourceroot.worker.jobs import RetryableJobError, perform
from tests.test_api import ART, FakeRunner, _completed


def _queued():
    artifact = InputArtifact(artifact_id=ART, input_type=InputType.TEXT, original_text="hello")
    return queue_submission(artifact, "job-1")


def test_worker_success_partial_failure_and_replay():
    store = InMemoryInvestigationStore()
    store.put(_queued())
    runner = FakeRunner(lambda investigation_id, artifact: _completed(investigation_id, artifact))
    done = perform("job-1", runner=runner, store=store)
    assert done is not None and done.status is InvestigationStatus.COMPLETE
    assert runner.calls == [(store.get("job-1").investigation.input_artifact, "job-1")] or len(runner.calls) == 1
    again = perform("job-1", runner=runner, store=store)
    assert again.status is InvestigationStatus.COMPLETE
    assert len(runner.calls) == 1

    store.put(_queued())
    partial = FakeRunner(lambda investigation_id, artifact: _completed(
        investigation_id, artifact, status=InvestigationStatus.PARTIAL,
    ))
    assert perform("job-1", runner=partial, store=store).status is InvestigationStatus.PARTIAL

    store.put(_queued())
    broken = FakeRunner(error=RuntimeError("secret traceback token"))
    failed = perform("job-1", runner=broken, store=store)
    assert failed.status is InvestigationStatus.FAILED
    assert failed.failures[0].message == "investigation failed"
    assert "secret" not in failed.model_dump_json()


def test_retryable_failure_is_raised_and_does_not_finish_the_investigation():
    store = InMemoryInvestigationStore()
    store.put(_queued())
    runner = FakeRunner(error=ConnectionError("redis down"))
    try:
        perform("job-1", runner=runner, store=store)
    except RetryableJobError as exc:
        assert str(exc) == "infrastructure failure"
    else:
        raise AssertionError("retryable failure was swallowed")
    assert store.get("job-1").status is InvestigationStatus.RUNNING
    assert "redis down" not in store.get("job-1").model_dump_json()
