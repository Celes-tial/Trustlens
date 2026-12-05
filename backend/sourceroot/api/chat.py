"""Follow-up chat about a finished verdict ("Ask about this verdict").

GET  /api/chat/info                          which model answers (local or cloud), the suggested questions, the caps.
POST /api/investigations/{id}/chat           {question, report_id?} -> a stream of JSON lines (start, delta, done | error).

Signed-in users only, and only for their own investigation (someone else's id gives the same 404 as an unknown one).
Caps per account: CHAT_PER_MINUTE (default 6) and CHAT_PER_HOUR (default 40) questions, and CHAT_PER_CLAIM
(default 15) questions per report. The report is read, never written: the chat cannot change a verdict.
Kept out of the OpenAPI document, like /api/news and /api/complaints.
"""

from __future__ import annotations

import json
import os
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from sourceroot.api.auth import AuthUser, current_user
from sourceroot.services import verdict_chat

router = APIRouter()
_lock = threading.Lock()
_asked: dict[str, list[float]] = {}            # user id -> times of recent questions (this process)
_per_claim: dict[tuple[str, str], int] = {}    # (user id, report id) -> questions asked (this process)
# shortcut: in-memory counters reset when the API restarts and are per process; move them to Redis if the API
# ever runs as more than one process.


def _limit(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default)).strip()))
    except ValueError:
        return default


class Question(BaseModel):
    question: str = ""
    report_id: str | None = None


def _error(status: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail})


@router.get("/api/chat/info", include_in_schema=False)
def chat_info(request: Request, user: AuthUser = Depends(current_user)) -> JSONResponse:  # noqa: ARG001
    found = verdict_chat.providers(request.app.state.settings)
    first = found[0] if found else None
    return JSONResponse(content={
        "available": bool(found), "provider": first.kind if first else None, "cloud": bool(first and first.cloud),
        "cloud_fallback": any(p.cloud for p in found[1:]), "suggestions": list(verdict_chat.SUGGESTIONS),
        "per_claim": _limit("CHAT_PER_CLAIM", 15), "max_question": verdict_chat.MAX_QUESTION,
    })


@router.post("/api/investigations/{investigation_id}/chat", include_in_schema=False)
def ask(investigation_id: str, body: Question, request: Request, user: AuthUser = Depends(current_user)):
    from sourceroot.api.routes import _load        # the same ownership check as every investigation route

    question = " ".join((body.question or "").split())
    if not question:
        return _error(400, "Type a question about this verdict.")
    if len(question) > verdict_chat.MAX_QUESTION:
        return _error(400, f"Keep questions under {verdict_chat.MAX_QUESTION} characters.")
    try:
        result = _load(investigation_id, request, user)
    except HTTPException as exc:
        return _error(exc.status_code, str(exc.detail))
    reports = [r for r in result.reports if r.verdict is not None]
    report = next((r for r in reports if r.report_id == body.report_id), None) if body.report_id else (reports[0] if reports else None)
    if report is None:
        return _error(404, "There is no finished verdict to ask about.")

    per_claim = _limit("CHAT_PER_CLAIM", 15)
    now = time.time()
    with _lock:
        recent = [t for t in _asked.get(user.user_id, []) if now - t < 3600]
        if sum(1 for t in recent if now - t < 60) >= _limit("CHAT_PER_MINUTE", 6) or len(recent) >= _limit("CHAT_PER_HOUR", 40):
            return _error(429, "You're asking very quickly. Please wait a little and try again.")
        key = (user.user_id, report.report_id)
        used = _per_claim.get(key, 0)
        if used >= per_claim:
            return _error(429, f"You've reached the limit of {per_claim} questions for this claim.")
        _asked[user.user_id] = [*recent, now]
        _per_claim[key] = used + 1
        if len(_per_claim) > 20000:                 # forget the oldest counters rather than grow without bound
            for old in list(_per_claim)[:10000]:
                _per_claim.pop(old, None)
    remaining = per_claim - used - 1
    events = verdict_chat.answer_events(report, question, request.app.state.settings, remaining=remaining)
    lines = (json.dumps(e, ensure_ascii=False) + "\n" for e in events)
    return StreamingResponse(lines, media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
