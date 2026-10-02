"""HTTP transport. Offline: a fake runner, no provider calls."""

from __future__ import annotations

import ast
import socket
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from sourceroot.api.app import create_app
from sourceroot.api.store import InMemoryInvestigationStore
from sourceroot.claims import AtomicClaim
from sourceroot.config import ConfigError, Settings, load_settings
from sourceroot.inputs.models import InputArtifact, InputType
from sourceroot.investigation.models import (
    ClaimInvestigation,
    ClaimRunStatus,
    InputSummary,
    Investigation,
    InvestigationResult,
    InvestigationStage,
    InvestigationStatus,
    StageEvent,
)
from sourceroot.pipeline.report import ClaimInterpretation, EvidenceSummary, ReportVerdict, TrustLensReport
from sourceroot.pipeline.verdict import ClaimVerdict

ART = UUID("00000000-0000-4000-8000-000000000016")
MARKER = b"UNIQUE-PAYLOAD-MARKER"


class MemoryQueue:
    def __init__(self, error: Exception | None = None):
        self.jobs: list[str] = []
        self.error = error

    def enqueue(self, investigation_id: str) -> None:
        if self.error is not None:
            raise self.error
        self.jobs.append(investigation_id)


class FakeRunner:
    def __init__(self, factory=None, error: Exception | None = None):
        self.factory = factory or _completed
        self.error = error
        self.calls: list[tuple[InputArtifact, str | None]] = []

    def run(self, artifact: InputArtifact, *, investigation_id: str | None = None, on_progress=None):
        self.calls.append((artifact, investigation_id))
        if self.error is not None:
            raise self.error
        result = self.factory(investigation_id or "missing", artifact)
        if on_progress is not None:
            for event in result.stage_events:
                on_progress(event)
        return result


def _report(text: str, label: str = "SUPPORTED") -> TrustLensReport:
    return TrustLensReport(
        report_id=f"report:{text}",
        claim_id=str(ART),
        processing_status="complete",
        original_claim=text,
        normalized_claim=text,
        claim_type="factual",
        claim_span=(0, len(text)),
        interpretation=ClaimInterpretation(assertion=text),
        evidence_summary=EvidenceSummary(),
        verdict=ReportVerdict(label=label, status="success", reason_codes=["NO_GROUNDED_EVIDENCE"]),
    )


def _claim(text: str) -> AtomicClaim:
    return AtomicClaim(
        artifact_id=ART,
        claim_type="factual",
        source_text=text,
        char_start=0,
        char_end=len(text),
        normalized_text=text.strip(),
    )


def _completed(investigation_id: str, artifact: InputArtifact, *, status=InvestigationStatus.COMPLETE,
               reports: list[TrustLensReport] | None = None, terminal_code: str | None = None,
               claims: list[ClaimInvestigation] | None = None) -> InvestigationResult:
    text = artifact.original_text or ""
    investigation = Investigation(
        investigation_id=investigation_id,
        input_artifact=artifact,
        status=status,
        current_stage=InvestigationStage.COMPLETE,
        terminal_code=terminal_code,
        progress=[StageEvent(
            stage=InvestigationStage.RECEIVED, status="completed", code="RECEIVED",
            message="submission accepted", sequence=1,
        )],
    )
    return InvestigationResult(
        investigation_id=investigation_id,
        status=status,
        terminal_code=terminal_code,
        input_summary=InputSummary(
            artifact_id=str(artifact.artifact_id),
            input_type=artifact.input_type.value,
            text=text,
            filename=artifact.filename,
            source_url=artifact.source_url,
        ),
        claim_count=len(claims or []),
        completed_claim_count=len(claims or []) if status is InvestigationStatus.COMPLETE else 0,
        failed_claim_count=1 if status is InvestigationStatus.FAILED else 0,
        claims=list(claims or []),
        reports=list(reports or []),
        warnings=["noted"],
        stage_events=investigation.progress,
        investigation=investigation,
    )


def _client(runner: FakeRunner, settings: Settings | None = None, store=None, queue=None, coordinator=None) -> TestClient:
    application = create_app(
        runner=runner,
        store=store or InMemoryInvestigationStore(),
        settings=settings or Settings(),
        queue=queue or MemoryQueue(),
        coordinator=coordinator,
    )
    return TestClient(application)


def test_health_is_local_and_does_not_call_the_runner(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("network")

    monkeypatch.setattr(socket, "getaddrinfo", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    runner = FakeRunner()
    response = _client(runner).get("/api/health", headers={"Origin": "https://evil.example"})
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "trustlens"}
    assert runner.calls == []
    assert response.headers.get("access-control-allow-origin") is None


def test_text_post_get_and_single_report():
    text = "Livestock accounts for 14.5% of human-caused greenhouse gas emissions."
    report = _report(text)

    def factory(investigation_id, artifact):
        claim = _claim(text)
        run = ClaimInvestigation(
            claim_run_id=f"{investigation_id}:0:0:{len(text)}",
            claim_id=str(ART),
            claim=claim,
            status=ClaimRunStatus.COMPLETE,
            verdict=ClaimVerdict(
                claim_id=str(ART), verdict="SUPPORTED", status="success",
                reason_codes=["INDEPENDENT_SUPPORT_FOUND"],
            ),
            report=report,
        )
        return _completed(investigation_id, artifact, reports=[report], claims=[run])

    runner = FakeRunner(factory)
    client = _client(runner)
    created = client.post("/api/investigations", json={"input_type": "text", "text": text})
    assert created.status_code == 201
    body = created.json()
    assert body["status"] == "QUEUED"
    assert body["investigation_id"] == body["id"]
    assert body["report_available"] is False
    assert runner.calls == []
    assert client.app.state.queue.jobs == [body["id"]]
    from sourceroot.worker.jobs import perform

    perform(body["id"], runner=runner, store=client.app.state.store)
    assert len(runner.calls) == 1
    assert runner.calls[0][0].original_text == text
    fetched = client.get(f"/api/investigations/{body['id']}")
    assert fetched.json()["status"] == "COMPLETE"
    assert fetched.json()["claims"][0]["verdict"] == "SUPPORTED"
    assert fetched.status_code == 200
    assert fetched.json()["claims"][0]["report_available"] is True

    report_response = client.get(f"/api/investigations/{body['id']}/report")
    assert report_response.status_code == 200
    payload = report_response.json()
    assert payload["original_claim"] == text
    assert payload["verdict"]["label"] == "SUPPORTED"
    assert "reports" not in payload


def test_url_post_passes_the_url_to_the_runner():
    runner = FakeRunner()
    client = _client(runner)
    response = client.post(
        "/api/investigations",
        json={"input_type": "url", "source_url": "https://example.com/story"},
    )
    assert response.status_code == 201
    assert runner.calls == []
    assert client.app.state.queue.jobs == [response.json()["id"]]
    artifact = client.app.state.store.get(response.json()["id"]).investigation.input_artifact
    assert artifact.input_type is InputType.URL
    assert artifact.source_url == "https://example.com/story"
    assert artifact.payload is None


@pytest.mark.parametrize("kind, mime", [
    ("document", "application/pdf"),
    ("image", "image/png"),
    ("video", "video/mp4"),
])
def test_binary_upload_builds_an_artifact_and_does_not_echo_the_bytes(kind, mime):
    runner = FakeRunner()
    client = _client(runner)
    response = client.post(
        "/api/investigations",
        data={"input_type": kind},
        files={"file": (f"item.{kind}", MARKER, mime)},
    )
    assert response.status_code == 201
    assert runner.calls == []
    artifact = client.app.state.store.get(response.json()["id"]).investigation.input_artifact
    assert artifact.input_type is InputType(kind)
    assert artifact.payload == MARKER
    assert artifact.filename == f"item.{kind}"
    assert artifact.mime_type == mime
    assert MARKER.decode() not in response.text


def test_multiple_reports_stay_a_list():
    first = _report("The treaty was signed in Paris.")
    second = _report("The hearing was held in Geneva.", label="INSUFFICIENT_EVIDENCE")

    def factory(investigation_id, artifact):
        return _completed(investigation_id, artifact, reports=[first, second])

    runner = FakeRunner(factory)
    client = _client(runner)
    created = client.post("/api/investigations", json={"input_type": "text", "text": "two claims"})
    from sourceroot.worker.jobs import perform

    perform(created.json()["id"], runner=runner, store=client.app.state.store)
    response = client.get(f"/api/investigations/{created.json()['id']}/report")
    body = response.json()
    assert response.status_code == 200
    assert [item["original_claim"] for item in body["reports"]] == [
        "The treaty was signed in Paris.",
        "The hearing was held in Geneva.",
    ]
    assert "verdict" not in body


def test_unknown_investigation_is_404():
    client = _client(FakeRunner())
    missing = client.get("/api/investigations/does-not-exist")
    report = client.get("/api/investigations/does-not-exist/report")
    assert missing.status_code == 404
    assert report.status_code == 404
    assert missing.json()["detail"] == "investigation not found"
    assert "Traceback" not in missing.text


def test_invalid_json_is_rejected_before_the_runner():
    runner = FakeRunner()
    client = _client(runner)
    empty = client.post("/api/investigations", json={"input_type": "text", "text": "   "})
    kind = client.post("/api/investigations", json={"input_type": "document", "text": "x"})
    plain = client.post("/api/investigations", content=b"hello", headers={"content-type": "text/plain"})
    assert empty.status_code == 422
    assert kind.status_code == 422
    assert plain.status_code == 415
    assert runner.calls == []
    assert client.app.state.queue.jobs == []


def test_oversized_text_and_upload_are_413():
    settings = Settings(api_max_upload_bytes=4, fetch_max_document_bytes=4)
    runner = FakeRunner()
    client = _client(runner, settings=settings)
    text = client.post("/api/investigations", json={"input_type": "text", "text": "hello"})
    upload = client.post(
        "/api/investigations",
        data={"input_type": "document"},
        files={"file": ("a.pdf", b"12345", "application/pdf")},
    )
    assert text.status_code == 413
    assert upload.status_code == 413
    assert runner.calls == []
    assert client.app.state.queue.jobs == []


def test_queue_failure_is_generic_and_does_not_run_the_pipeline():
    runner = FakeRunner()
    client = _client(runner, queue=MemoryQueue(error=RuntimeError("secret provider token")))
    response = client.post("/api/investigations", json={"input_type": "text", "text": "hello"})
    assert response.status_code == 503
    assert response.json() == {"detail": "job queue is unavailable"}
    assert runner.calls == []
    assert "secret provider token" not in response.text
    assert "Traceback" not in response.text


def test_failed_investigation_is_not_an_http_error():
    def factory(investigation_id, artifact):
        return _completed(
            investigation_id, artifact,
            status=InvestigationStatus.FAILED,
            terminal_code="INPUT_FAILED",
        )

    runner = FakeRunner(factory)
    client = _client(runner)
    created = client.post("/api/investigations", json={"input_type": "text", "text": "hello"})
    assert created.status_code == 201
    assert created.json()["status"] == "QUEUED"
    waiting = client.get(f"/api/investigations/{created.json()['id']}/report")
    assert waiting.status_code == 404
    assert waiting.json()["detail"] == "report not ready"
    from sourceroot.worker.jobs import perform

    perform(created.json()["id"], runner=runner, store=client.app.state.store)
    fetched = client.get(f"/api/investigations/{created.json()['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["status"] == "FAILED"
    assert fetched.json()["terminal_code"] == "INPUT_FAILED"
    missing = client.get(f"/api/investigations/{created.json()['id']}/report")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "report not available"


def test_insufficient_evidence_report_is_returned():
    report = _report("70% of clinics reported a shorter wait.", label="INSUFFICIENT_EVIDENCE")

    def factory(investigation_id, artifact):
        return _completed(investigation_id, artifact, reports=[report])

    runner = FakeRunner(factory)
    client = _client(runner)
    created = client.post("/api/investigations", json={"input_type": "text", "text": report.original_claim})
    from sourceroot.worker.jobs import perform

    perform(created.json()["id"], runner=runner, store=client.app.state.store)
    fetched = client.get(f"/api/investigations/{created.json()['id']}/report")
    assert created.status_code == 201
    assert fetched.status_code == 200
    assert fetched.json()["verdict"]["label"] == "INSUFFICIENT_EVIDENCE"


def test_memory_store_is_per_app_and_keeps_a_result():
    store = InMemoryInvestigationStore()
    runner = FakeRunner()
    first = _client(runner, store=store)
    created = first.post("/api/investigations", json={"input_type": "text", "text": "hello"})
    investigation_id = created.json()["id"]
    assert first.get(f"/api/investigations/{investigation_id}").status_code == 200
    other = _client(FakeRunner())
    assert other.get(f"/api/investigations/{investigation_id}").status_code == 404
    assert store.get(investigation_id) is not None
    assert store.get("missing") is None


def test_cors_must_list_explicit_origins_and_defaults_are_closed():
    settings = load_settings(env={})
    assert settings.api_host == "127.0.0.1"
    assert settings.api_port == 8000
    assert settings.cors_allowed_origins == ()
    with pytest.raises(ConfigError):
        load_settings(env={"CORS_ALLOWED_ORIGINS": "*"})
    allowed = load_settings(env={"CORS_ALLOWED_ORIGINS": "http://localhost:3000"})
    assert allowed.cors_allowed_origins == ("http://localhost:3000",)


def test_api_modules_do_not_import_providers_or_fetch_urls():
    root = Path(__file__).resolve().parents[1] / "sourceroot" / "api"
    imported: set[str] = set()
    source = ""
    for path in root.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        source += text
        imported.update(
            alias.name
            for node in ast.parse(text).body
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
        )
    assert imported.isdisjoint({
        "httpx", "OllamaClient", "OpenAlexClient", "CrossrefClient", "SearXNGClient", "Fetcher",
    })
    assert "httpx.get" not in source
    assert "socket.getaddrinfo" not in source


def test_ready_checks_local_dependencies_only():
    response = _client(FakeRunner()).get("/api/ready")
    assert response.status_code == 200
    assert response.json()["checks"]["store"] == "ok"
    assert response.json()["checks"]["redis"] == "ok"


def test_submit_rate_limit_is_bounded():
    client = _client(FakeRunner(), settings=Settings(investigation_rate_limit_per_minute=1))
    first = client.post("/api/investigations", json={"input_type": "text", "text": "A checkable sentence."})
    second = client.post("/api/investigations", json={"input_type": "text", "text": "Another checkable sentence."})
    assert first.status_code == 201
    assert second.status_code == 429
    assert second.json()["detail"] == "too many submissions"
    assert client.app.state.queue.jobs == [first.json()["id"]]


def test_archive_and_path_traversal_filenames_are_rejected_or_flattened():
    client = _client(FakeRunner())
    archive = client.post(
        "/api/investigations",
        data={"input_type": "document"},
        files={"file": ("notes.zip", b"PK\x03\x04not-a-real-zip", "application/zip")},
    )
    disguised = client.post(
        "/api/investigations",
        data={"input_type": "document"},
        files={"file": ("report.pdf", b"PK\x03\x04still-a-zip", "application/pdf")},
    )
    assert archive.status_code == 415
    assert disguised.status_code == 415
    nested = client.post(
        "/api/investigations",
        data={"input_type": "document"},
        files={"file": ("../../secret.txt", b"%PDF-1.4 tiny", "application/pdf")},
    )
    assert nested.status_code == 201
    stored = client.app.state.store.get(nested.json()["id"]).investigation.input_artifact
    assert stored.filename == "secret.txt"
    assert ".." not in (stored.filename or "")
