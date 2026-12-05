"""HTTP routes. They build an InputArtifact, store it, and enqueue the investigation id.

They do not search, fetch, parse, classify, or decide a verdict.
"""

from __future__ import annotations

import time
from pathlib import Path

from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError

from sourceroot.api.accept import QueueSubmitError, accept_submission
from sourceroot.api.auth import AuthUser, current_user
from sourceroot.api.errors import error_response
from sourceroot.persistence.history import DEFAULT_LIMIT, MAX_LIMIT, decode_cursor, encode_cursor
from sourceroot.api.models import (
    DeleteSummary,
    ErrorBody,
    HealthResponse,
    HistoryItem,
    HistoryPage,
    InvestigationView,
    QUESTION_MAX_CHARS,
    ReadyResponse,
    ReportList,
    TextSubmission,
    investigation_view,
)
from sourceroot.pipeline.report import TrustLensReport
from sourceroot.services.contentsafety import USER_MESSAGE as ADULT_LINK_MESSAGE, adult_link_reason
from sourceroot.config import Settings
from sourceroot.inputs.models import InputArtifact, InputType
from sourceroot.investigation.models import InvestigationStatus
from sourceroot.worker.recovery import recover_if_stale

router = APIRouter(prefix="/api")

# One person can have this many investigations waiting or running. One worker and one local model do one at a time.
MAX_ACTIVE_PER_USER = 3

_JSON = "application/json"
_MULTIPART = "multipart/form-data"
_BINARY = frozenset({InputType.DOCUMENT, InputType.IMAGE, InputType.VIDEO})

# Documentation only: these describe the responses the handlers already return.
_ERROR = {"model": ErrorBody}
_UNAUTHORIZED = {
    "model": ErrorBody,
    "description": "Missing, malformed, invalid or expired bearer token. Sends `WWW-Authenticate: Bearer`.",
}
_AUTH_503 = {
    "model": ErrorBody,
    "description": "`authentication unavailable`: tokens cannot be verified right now (auth is not configured, or "
                   "the signing keys cannot be fetched and none are cached). Fails closed. "
                   "On `POST` this status also means `job queue is unavailable`.",
}
_SUBMIT_REQUEST = {
    "parameters": [
        {"name": "Idempotency-Key", "in": "header", "required": False,
         "schema": {"type": "string", "maxLength": 200},
         "description": "Same key = same investigation. Surrounding whitespace is trimmed; blank means absent."},
        {"name": "force_refresh", "in": "query", "required": False,
         "schema": {"type": "string", "enum": ["1", "true", "yes"]},
         "description": "Skip result reuse. Also accepted in the JSON body or multipart form."},
    ],
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {"schema": TextSubmission.model_json_schema()},
            "multipart/form-data": {"schema": {
                "type": "object",
                "required": ["input_type", "file"],
                "properties": {
                    "input_type": {"type": "string", "enum": ["document", "image", "video"]},
                    "file": {"type": "string", "format": "binary"},
                    "question": {"type": "string", "maxLength": QUESTION_MAX_CHARS,
                                 "description": "Optional. What you want checked about this file. When set, "
                                                "only the claims that answer it are investigated."},
                    "force_refresh": {"type": "string", "enum": ["1", "true", "yes"],
                                      "description": "Optional. Any other value means false."},
                },
            }},
        },
    },
}


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse()


@router.get("/ready", response_model=ReadyResponse, responses={503: {"model": ReadyResponse}})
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


@router.post(
    "/investigations",
    status_code=201,
    openapi_extra=_SUBMIT_REQUEST,
    responses={
        200: {"model": InvestigationView, "description": "Existing investigation: idempotent replay, cache hit, or an active duplicate. Nothing new was queued."},
        201: {"model": InvestigationView, "description": "New investigation queued."},
        400: {**_ERROR, "description": "malformed multipart body"},
        401: _UNAUTHORIZED,
        413: _ERROR, 415: _ERROR, 422: _ERROR, 429: _ERROR, 500: _ERROR, 503: _AUTH_503,
    },
)
async def create_investigation(request: Request, user: AuthUser = Depends(current_user)) -> JSONResponse:
    # Authentication is the first check: an anonymous caller learns nothing about limits or bodies.
    settings: Settings = request.app.state.settings
    if not _within_submit_limit(request, user.user_id, settings.investigation_rate_limit_per_minute):
        return error_response(429, "too many submissions")
    if request.app.state.store.count_active(user.user_id) >= MAX_ACTIVE_PER_USER:
        return error_response(429, "too many investigations are still running; wait for one to finish")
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
            owner_id=user.user_id,
        )
    except QueueSubmitError:
        return error_response(503, "job queue is unavailable")
    body = investigation_view(result).model_dump(mode="json")
    return JSONResponse(status_code=201 if created else 200, content=body)


def _load(investigation_id: str, request: Request, user: AuthUser):
    """Read one of the caller's investigations. A RUNNING one whose worker is gone is failed here.

    Someone else's investigation, an unknown id and a pre-authentication row (no owner) all give
    the same 404, so an id cannot be probed. Ownership is checked before anything is written.
    """
    state = request.app.state
    # Status and report views never use the provenance graphs, and rebuilding them is most of the cost of a read.
    result = state.store.get_owned(investigation_id, user.user_id, with_graphs=False)
    if result is None:
        raise HTTPException(status_code=404, detail="investigation not found")
    return recover_if_stale(state.store, state.coordinator, result, state.settings)


def _history_query(request: Request) -> tuple[int, tuple | None]:
    raw = request.query_params.get("limit")
    limit = DEFAULT_LIMIT
    if raw is not None:
        try:
            limit = int(raw.strip())
        except ValueError:
            raise HTTPException(status_code=422, detail="limit must be a whole number from 1 to 100") from None
        if not 1 <= limit <= MAX_LIMIT:
            raise HTTPException(status_code=422, detail="limit must be a whole number from 1 to 100")
    cursor = request.query_params.get("before")
    if cursor is None or not cursor.strip():
        return limit, None
    try:
        return limit, decode_cursor(cursor.strip())
    except ValueError:
        raise HTTPException(status_code=422, detail="before is not a valid cursor") from None


@router.get(
    "/investigations",
    responses={
        200: {"model": HistoryPage, "description": "The caller's own investigations, newest first."},
        401: _UNAUTHORIZED, 422: _ERROR, 500: _ERROR, 503: _AUTH_503,
    },
    openapi_extra={"parameters": [
        {"name": "limit", "in": "query", "required": False,
         "schema": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT, "default": DEFAULT_LIMIT}},
        {"name": "before", "in": "query", "required": False, "schema": {"type": "string"},
         "description": "Opaque cursor: the `next_cursor` of the previous page."},
    ]},
)
def list_investigations(request: Request, user: AuthUser = Depends(current_user)) -> JSONResponse:
    limit, before = _history_query(request)
    records = request.app.state.store.list_for_user(user.user_id, limit=limit + 1, before=before)
    page = records[:limit]
    more = len(records) > limit
    body = HistoryPage(
        items=[HistoryItem(**asdict(record)) for record in page],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if more and page else None,
    )
    return JSONResponse(content=body.model_dump(mode="json"))


@router.get(
    "/investigations/{investigation_id}",
    responses={
        200: {"model": InvestigationView},
        401: _UNAUTHORIZED,
        404: {**_ERROR, "description": "Unknown id, or an investigation that belongs to someone else."},
        500: _ERROR, 503: _AUTH_503,
    },
)
def read_investigation(
    investigation_id: str, request: Request, user: AuthUser = Depends(current_user),
) -> JSONResponse:
    result = _load(investigation_id, request, user)
    return JSONResponse(content=investigation_view(result).model_dump(mode="json"))


@router.delete(
    "/investigations/{investigation_id}",
    status_code=204,
    responses={
        204: {"description": "Deleted: the investigation, its claims, progress and reports."},
        401: _UNAUTHORIZED,
        404: {**_ERROR, "description": "Unknown id or someone else's investigation."},
        409: {**_ERROR, "description": "Still running: wait for it to finish."},
        500: _ERROR, 503: _AUTH_503,
    },
)
def delete_investigation(
    investigation_id: str, request: Request, user: AuthUser = Depends(current_user),
) -> Response:
    """Remove one of the caller's investigations for good. Someone else's id gives the same 404 as an unknown one."""
    outcome = request.app.state.store.delete_owned(investigation_id, user.user_id)
    if outcome == "missing":
        raise HTTPException(status_code=404, detail="investigation not found")
    if outcome == "active":
        raise HTTPException(status_code=409, detail="investigation is still running")
    return Response(status_code=204)


@router.delete(
    "/investigations",
    responses={
        200: {"model": DeleteSummary, "description": "Everything the caller owns that was not still running is gone."},
        401: _UNAUTHORIZED, 500: _ERROR, 503: _AUTH_503,
    },
)
def clear_history(request: Request, user: AuthUser = Depends(current_user)) -> JSONResponse:
    """Clear the caller's whole history. Investigations still running are kept and counted."""
    deleted, running = request.app.state.store.delete_all_for_user(user.user_id)
    return JSONResponse(content=DeleteSummary(deleted=deleted, still_running=running).model_dump())


@router.get(
    "/investigations/{investigation_id}/report",
    responses={
        200: {"model": TrustLensReport | ReportList,
              "description": "One claim: the report itself. Several claims: {\"reports\": [...]}."},
        401: _UNAUTHORIZED,
        404: {**_ERROR, "description": "Unknown id, someone else's investigation, or no report."},
        500: _ERROR, 503: _AUTH_503,
    },
)
def read_report(
    investigation_id: str, request: Request, user: AuthUser = Depends(current_user),
) -> JSONResponse:
    result = _load(investigation_id, request, user)
    reports = [report.model_dump(mode="json") for report in result.reports]
    if not reports:
        if result.status in {InvestigationStatus.QUEUED, InvestigationStatus.RUNNING}:
            raise HTTPException(status_code=404, detail="report not ready")
        raise HTTPException(status_code=404, detail="report not available")
    if len(reports) == 1:
        return JSONResponse(content=reports[0])
    return JSONResponse(content={"reports": reports})


async def _artifact(request: Request, settings: Settings) -> InputArtifact:
    # Refuse a body that announces itself as too big before reading any of it. 1 MB covers the multipart wrapping.
    # shortcut: this trusts the Content-Length header; a chunked body without one is not bounded here, so put a size limit in front of a public server.
    declared = request.headers.get("content-length", "")
    biggest = max(settings.video_max_bytes, settings.fetch_max_document_bytes, settings.api_max_upload_bytes)
    if declared.isdigit() and int(declared) > biggest + 1_000_000:
        raise HTTPException(status_code=413, detail="payload too large")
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
    question = _question(body.question)
    if body.input_type == "text":
        text = body.text or ""
        if len(text.encode("utf-8")) > settings.api_max_upload_bytes:
            raise HTTPException(status_code=413, detail="payload too large")
        return _build(InputType.TEXT, original_text=text, question=question)
    if body.source_url and adult_link_reason(body.source_url):
        # The checkpoint for links: refused here, before a job is queued or any page is fetched.
        raise HTTPException(status_code=422, detail=ADULT_LINK_MESSAGE)
    return _build(InputType.URL, source_url=body.source_url, question=question)


def _question(raw: object) -> str | None:
    """The optional question. Blank means none; longer than the limit is refused, not truncated."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise HTTPException(status_code=422, detail="invalid input")
    text = " ".join(raw.split())
    if len(text) > QUESTION_MAX_CHARS:
        raise HTTPException(status_code=422, detail="question is too long")
    return text or None


async def _from_multipart(request: Request, settings: Settings) -> InputArtifact:
    try:
        form = await request.form()
    except Exception:
        # A body the multipart parser rejects is the client's mistake, not a server fault.
        raise HTTPException(status_code=400, detail="malformed multipart body") from None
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
    question = _question(form.get("question"))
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
    return _build(input_type, payload=data, filename=filename, mime_type=mime, question=question)


def _upload_limit(input_type: InputType, settings: Settings) -> int:
    if input_type is InputType.VIDEO:
        return settings.video_max_bytes
    if input_type is InputType.DOCUMENT:
        return settings.fetch_max_document_bytes
    return settings.api_max_upload_bytes


def _within_submit_limit(request: Request, user_id: str, limit: int) -> bool:
    """At most ``limit`` submissions a minute for each signed-in user, so one person cannot lock out the others."""
    if limit <= 0:
        return True
    now = time.monotonic()
    buckets: dict[str, list[float]] = getattr(request.app.state, "submit_times", None)
    if buckets is None:
        buckets = request.app.state.submit_times = {}
    if len(buckets) > 1000:  # forget users who have gone quiet
        buckets = request.app.state.submit_times = {k: v for k, v in buckets.items() if v and v[-1] > now - 60}
    bucket = buckets.setdefault(user_id, [])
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
