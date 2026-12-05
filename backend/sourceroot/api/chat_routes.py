"""HTTP routes for the TrustLens investigation assistant.

``POST /api/chat`` is the one top-level entry point: it is not tied to a single investigation, because a message may
start one, search the history, or compare two. The caller is the authenticated user and nothing else: the request
body has no owner field (an extra field is refused), and every conversation, investigation and report the turn touches
is read through the owner-scoped stores.

The routes do not classify, search, fetch, or decide a verdict. They authenticate, rate-limit, validate the body, call the
orchestrator, and shape the response.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from sourceroot.api.auth import AuthUser, current_user
from sourceroot.api.errors import error_response
from sourceroot.api.models import ErrorBody
from sourceroot.api import routes as _routes
from sourceroot.api.routes import _AUTH_503, _UNAUTHORIZED, _idempotency_key, _within_submit_limit
from sourceroot.chat.models import (
    Block, ChatRequest, ChatResponse, ConversationDetail, ConversationList,
)
from sourceroot.chat.orchestrator import ChatOrchestrator, ChatRequestError

chat_router = APIRouter(prefix="/api/chat")

_NOT_ENABLED = "chat is not available"
_ERROR = {"model": ErrorBody}


class CardResponse(BaseModel):
    """The current block for one investigation: a progress card while it runs, the finished card afterwards."""

    blocks: list[Block] = Field(default_factory=list)


def _orchestrator(request: Request) -> ChatOrchestrator | None:
    state = request.app.state
    if not getattr(state.settings, "chat_enabled", True):
        return None
    return state.chat


@chat_router.post(
    "",
    openapi_extra={
        "requestBody": {"required": True, "content": {"application/json": {"schema": ChatRequest.model_json_schema()}}},
        "parameters": [{
            "name": "Idempotency-Key", "in": "header", "required": False,
            "schema": {"type": "string", "maxLength": 200},
            "description": "Same key in the same conversation = the same turn. A retry returns the stored reply and "
                           "starts nothing twice.",
        }],
    },
    responses={
        200: {"model": ChatResponse, "description": "The assistant's reply: text plus structured blocks."},
        401: _UNAUTHORIZED,
        404: {**_ERROR, "description": "`chat is not available`, or `conversation not found` (unknown or someone else's)."},
        409: {**_ERROR, "description": "The same message is already being processed."},
        422: _ERROR, 429: _ERROR, 500: _ERROR, 503: _AUTH_503,
    },
)
async def post_chat(request: Request, user: AuthUser = Depends(current_user)) -> JSONResponse:
    # Authentication is the first check: an anonymous caller learns nothing about limits, bodies or features.
    orchestrator = _orchestrator(request)
    if orchestrator is None:
        return error_response(404, _NOT_ENABLED)
    if not request.app.state.chat_limiter.allow(user.user_id):
        from sourceroot.chat.metrics import METRICS

        METRICS.add("chat_rate_limited")
        return error_response(429, "too many messages")
    try:
        payload = await request.json()
    except Exception:
        return error_response(422, "request body is not JSON")
    if not isinstance(payload, dict):
        return error_response(422, "JSON body must be an object")
    try:
        body = ChatRequest.model_validate(payload)
        key = _idempotency_key(request)
    except ValidationError as error:
        too_long = any(item["loc"] == ("message",) and item["type"] == "string_too_long" for item in error.errors())
        return error_response(422, "message is too long" if too_long else "invalid chat request")
    settings = request.app.state.settings
    try:
        response = await run_in_threadpool(
            orchestrator.handle, user.user_id, body,
            idempotency_key=key,
            # The same two gates as POST /api/investigations: the per-user submit rate and the running-jobs cap.
            create_gate=lambda: (
                _within_submit_limit(request, user.user_id, settings.investigation_rate_limit_per_minute)
                and request.app.state.store.count_active(user.user_id) < _routes.MAX_ACTIVE_PER_USER
            ),
        )
    except ChatRequestError as error:
        return error_response(error.status, error.detail)
    return JSONResponse(content=response.model_dump(mode="json"))


@chat_router.get(
    "/conversations",
    responses={200: {"model": ConversationList, "description": "The caller's own conversations, most recent first."},
               401: _UNAUTHORIZED, 404: _ERROR, 500: _ERROR, 503: _AUTH_503},
)
def list_conversations(request: Request, user: AuthUser = Depends(current_user)) -> JSONResponse:
    orchestrator = _orchestrator(request)
    if orchestrator is None:
        return error_response(404, _NOT_ENABLED)
    records = request.app.state.chat_store.list_conversations(user.user_id, limit=30)
    body = ConversationList(conversations=[orchestrator.conversation_view(record) for record in records])
    return JSONResponse(content=body.model_dump(mode="json"))


@chat_router.get(
    "/conversations/{conversation_id}",
    responses={200: {"model": ConversationDetail},
               401: _UNAUTHORIZED,
               404: {**_ERROR, "description": "Unknown id, or a conversation that belongs to someone else."},
               500: _ERROR, 503: _AUTH_503},
)
def read_conversation(conversation_id: str, request: Request, user: AuthUser = Depends(current_user)) -> JSONResponse:
    orchestrator = _orchestrator(request)
    if orchestrator is None:
        return error_response(404, _NOT_ENABLED)
    store = request.app.state.chat_store
    record = store.get_conversation(conversation_id, user.user_id)
    if record is None:
        return error_response(404, "conversation not found")
    messages = [
        orchestrator.message_view(item, user.user_id) for item in store.list_messages(conversation_id, user.user_id)
    ]
    body = ConversationDetail(conversation=orchestrator.conversation_view(record), messages=messages)
    return JSONResponse(content=body.model_dump(mode="json"))


@chat_router.get(
    "/investigations/{investigation_id}/card",
    responses={200: {"model": CardResponse},
               401: _UNAUTHORIZED,
               404: {**_ERROR, "description": "Unknown id, or an investigation that belongs to someone else."},
               500: _ERROR, 503: _AUTH_503},
)
def read_card(investigation_id: str, request: Request, user: AuthUser = Depends(current_user)) -> JSONResponse:
    orchestrator = _orchestrator(request)
    if orchestrator is None:
        return error_response(404, _NOT_ENABLED)
    blocks = orchestrator.card(user.user_id, investigation_id)
    if blocks is None:
        return error_response(404, "investigation not found")
    return JSONResponse(content=CardResponse(blocks=blocks).model_dump(mode="json"))
