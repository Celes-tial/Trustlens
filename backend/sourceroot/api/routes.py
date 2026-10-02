"""HTTP routes. They build an InputArtifact, store it, and enqueue the investigation id.

They do not search, fetch, parse, classify, or decide a verdict.
"""

from __future__ import annotations

import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from sourceroot.api.accept import QueueSubmitError, accept_submission
from sourceroot.api.errors import error_response
from sourceroot.api.models import HealthResponse, TextSubmission, investigation_view
from sourceroot.config import Settings
from sourceroot.inputs.models import InputArtifact, InputType
from sourceroot.investigation.models import InvestigationStatus

router = APIRouter(prefix="/api")

_JSON = "application/json"
_MULTIPART = "multipart/form-data"
_BINARY = frozenset({InputType.DOCUMENT, InputType.IMAGE, InputType.VIDEO})


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse()


@router.get("/ready")
def ready(request: Request) -> JSONResponse:
    """Local dependencies only. This does not call search providers or Ollama."""
    checks: dict[str, str] = {}
    try:
        request.app.state.store.ping()
        checks["store"] = "ok"
    except Exception:
        return JSONResponse(status_code=503, content={"status": "unavailable", "store": "unavailable"})
    try:
        request.app.state.coordinator.ping()
        checks["redis"] = "ok"
    except Exception:
        return JSONResponse(status_code=503, content={"status": "unavailable", "redis": "unavailable", **checks})
    return JSONResponse(content={"status": "ok", "checks": checks})


@router.post("/investigations", status_code=201)
async def create_investigation(request: Request) -> JSONResponse:
    settings: Settings = request.app.state.settings
    if not _within_submit_limit(request, settings.investigation_rate_limit_per_minute):
        return error_response(429, "too many submissions")
    artifact = await _artifact(request, settings)
    try:
        result, created = accept_submission(
            artifact,
            store=request.app.state.store,
            queue=request.app.state.queue,
            coordinator=request.app.state.coordinator,
            settings=settings,
            idempotency_key=_idempotency_key(request),
            force_refresh=_force_refresh(request),
        )
    except QueueSubmitError:
        return error_response(503, "job queue is unavailable")
    body = investigation_view(result).model_dump(mode="json")
    return JSONResponse(status_code=201 if created else 200, content=body)


@router.get("/investigations/{investigation_id}")
def read_investigation(investigation_id: str, request: Request) -> JSONResponse:
    result = request.app.state.store.get(investigation_id)
    if result is None:
        raise HTTPException(status_code=404, detail="investigation not found")
    return JSONResponse(content=investigation_view(result).model_dump(mode="json"))


@router.get("/investigations/{investigation_id}/report")
def read_report(investigation_id: str, request: Request) -> JSONResponse:
    result = request.app.state.store.get(investigation_id)
    if result is None:
        raise HTTPException(status_code=404, detail="investigation not found")
    reports = [report.model_dump(mode="json") for report in result.reports]
    if not reports:
        if result.status in {InvestigationStatus.QUEUED, InvestigationStatus.RUNNING}:
            raise HTTPException(status_code=404, detail="report not ready")
        raise HTTPException(status_code=404, detail="report not available")
    if len(reports) == 1:
        return JSONResponse(content=reports[0])
    return JSONResponse(content={"reports": reports})


async def _artifact(request: Request, settings: Settings) -> InputArtifact:
    content_type = request.headers.get("content-type", "")
    if content_type.startswith(_JSON):
        return await _from_json(request, settings)
    if content_type.startswith(_MULTIPART):
        return await _from_multipart(request, settings)
    raise HTTPException(status_code=415, detail="use application/json or multipart/form-data")


async def _from_json(request: Request, settings: Settings) -> InputArtifact:
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=422, detail="request body is not JSON") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="JSON body must be an object")
    try:
        body = TextSubmission.model_validate(payload)
        request.state.force_refresh = body.force_refresh
    except ValidationError:
        raise HTTPException(
            status_code=422,
            detail="JSON submissions must set input_type to text or url",
        ) from None
    if body.input_type == "text":
        text = body.text or ""
        if len(text.encode("utf-8")) > settings.api_max_upload_bytes:
            raise HTTPException(status_code=413, detail="payload too large")
        return _build(InputType.TEXT, original_text=text)
    return _build(InputType.URL, source_url=body.source_url)


async def _from_multipart(request: Request, settings: Settings) -> InputArtifact:
    form = await request.form()
    flag = form.get("force_refresh")
    request.state.force_refresh = isinstance(flag, str) and flag.strip().lower() in {"1", "true", "yes"}
    raw_type = form.get("input_type")
    if not isinstance(raw_type, str) or not raw_type.strip():
        raise HTTPException(status_code=422, detail="input_type is required")
    try:
        input_type = InputType(raw_type.strip().lower())
    except ValueError:
        raise HTTPException(status_code=422, detail="input_type is not supported") from None
    if input_type not in _BINARY:
        raise HTTPException(status_code=422, detail="text and url submissions use application/json")
    upload = form.get("file")
    if upload is None or not hasattr(upload, "read"):
        raise HTTPException(status_code=422, detail="file is required")
    data = await upload.read()
    if not data:
        raise HTTPException(status_code=422, detail="file is empty")
    limit = _upload_limit(input_type, settings)
    if len(data) > limit:
        raise HTTPException(status_code=413, detail="payload too large")
    filename = _safe_filename(getattr(upload, "filename", None))
    mime = getattr(upload, "content_type", None) or None
    if _looks_like_archive(filename, data):
        raise HTTPException(status_code=415, detail="archives are not accepted")
    return _build(input_type, payload=data, filename=filename, mime_type=mime)


def _upload_limit(input_type: InputType, settings: Settings) -> int:
    if input_type is InputType.VIDEO:
        return settings.video_max_bytes
    if input_type is InputType.DOCUMENT:
        return settings.fetch_max_document_bytes
    return settings.api_max_upload_bytes


def _within_submit_limit(request: Request, limit: int) -> bool:
    if limit <= 0:
        return True
    now = time.monotonic()
    bucket: list[float] = getattr(request.app.state, "submit_times", None)
    if bucket is None:
        bucket = []
        request.app.state.submit_times = bucket
    cutoff = now - 60
    while bucket and bucket[0] < cutoff:
        bucket.pop(0)
    if len(bucket) >= limit:
        return False
    bucket.append(now)
    return True


def _safe_filename(name: str | None) -> str | None:
    if not name:
        return None
    base = Path(name.replace("\\", "/")).name
    if base in {"", ".", ".."}:
        return None
    return base[:180]


_ARCHIVES = frozenset({".zip", ".tar", ".gz", ".tgz", ".7z", ".rar"})


def _looks_like_archive(filename: str | None, data: bytes) -> bool:
    suffix = Path(filename or "").suffix.lower()
    if suffix in _ARCHIVES:
        return True
    return data.startswith(b"PK\x03\x04") or data.startswith(b"\x1f\x8b")


def _idempotency_key(request: Request) -> str | None:
    raw = request.headers.get("idempotency-key")
    if raw is None:
        return None
    key = raw.strip()
    if not key:
        return None
    if len(key) > 200:
        raise HTTPException(status_code=422, detail="Idempotency-Key is too long")
    return key


def _force_refresh(request: Request) -> bool:
    raw = request.query_params.get("force_refresh", "")
    if isinstance(raw, str) and raw.strip().lower() in {"1", "true", "yes"}:
        return True
    return bool(getattr(request.state, "force_refresh", False))


def _build(input_type: InputType, **fields: object) -> InputArtifact:
    try:
        return InputArtifact(input_type=input_type, **fields)  # type: ignore[arg-type]
    except ValidationError:
        raise HTTPException(status_code=422, detail="invalid input") from None
