"""The frozen public API contract, as data.

``python -m sourceroot.api.contract --write`` regenerates ``docs/api/contract.json``.
``tests/test_api_contract.py`` fails when the running code and that file disagree, so a
change to a field, enum, route or limit is a deliberate, reviewed edit and never an accident.

Nothing here reads the environment: limits are the code defaults, not a deployment's values.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import get_args

from sourceroot.api.app import create_app
from sourceroot.api.models import QUESTION_MAX_CHARS
from sourceroot.config import Settings
from sourceroot.chat.models import (
    BLOCK_TYPES, CLIENT_ACTIONS, MESSAGE_MAX_CHARS, ChatActionType, ChatIntent, ChatToolName,
)
from sourceroot.services.contentsafety import CONTENT_NOT_ALLOWED, USER_MESSAGE as ADULT_LINK_MESSAGE
from sourceroot.inputs.capabilities import (
    MEDIA_INVALID,
    MEDIA_TOOL_UNAVAILABLE,
    MEDIA_UNSUPPORTED,
    NO_USABLE_CONTENT,
    OCR_UNAVAILABLE,
    TRANSCRIPTION_UNAVAILABLE,
)
from sourceroot.investigation.models import (
    ClaimRunStatus,
    EventStatus,
    InvestigationStage,
    InvestigationStatus,
)
from sourceroot.pipeline.claim_select import NO_QUESTION_RELEVANT_CLAIMS
from sourceroot.pipeline.report import ReportStatus
from sourceroot.pipeline.verdict import VerdictLabel, VerdictStatus
from sourceroot.persistence.lease import JOB_TIMEOUT, WORKER_LOST
from sourceroot.security.models import FAILURE_CODES as SECURITY_FAILURES
from sourceroot.social.models import FAILURE_CODES as SOCIAL_FAILURES, WARNING_CODES as SOCIAL_WARNINGS

CONTRACT_PATH = Path(__file__).resolve().parents[2] / "docs" / "api" / "contract.json"

# Stages an investigation actually records, in order. The other three stages in
# ``InvestigationStage`` are declared but never emitted (they run inside COMPARING_EVIDENCE).
EMITTED_STAGES = {
    "RECEIVED": ["RECEIVED"],
    "UNDERSTANDING_CONTENT": [
        "CONTENT_EXTRACTED", "INPUT_FAILED", MEDIA_UNSUPPORTED, MEDIA_INVALID,
        MEDIA_TOOL_UNAVAILABLE, OCR_UNAVAILABLE, TRANSCRIPTION_UNAVAILABLE, CONTENT_NOT_ALLOWED, *SOCIAL_FAILURES, *SECURITY_FAILURES,
    ],
    "EXTRACTING_CLAIMS": ["CLAIMS_EXTRACTED", "CLAIM_EXTRACTION_FAILED"],
    "SEARCHING_SOURCES": ["SOURCES_SEARCHED", "SEARCH_NOT_CONFIGURED", "SEARCH_FAILED"],
    "TRACING_SOURCES": ["SOURCES_TRACED"],
    "COMPARING_EVIDENCE": ["EVIDENCE_COMPARED", "FETCHER_MISSING", "COMPARE_FAILED"],
    "ANALYZING_STANCE": [
        "STANCE_CLASSIFIED", "STANCE_CLIENT_MISSING", "STANCE_FAILED",
    ],
    "ANALYZING_SOURCES": ["SOURCES_ANALYZED", "SOURCE_INTELLIGENCE_FAILED"],
    "APPLYING_VERDICT": ["VERDICT_APPLIED"],
    "BUILDING_REPORT": ["REPORT_BUILT"],
    # The last event of every investigation. code is terminal_code, or the status when there is none.
    "COMPLETE": ["COMPLETE", "NO_CHECKABLE_CLAIMS"],
    "PARTIAL": ["PARTIAL", "NO_CHECKABLE_CLAIMS"],
    # Also written by the worker, with stage FAILED, when a job dies outside the pipeline.
    "FAILED": [
        "FAILED", "INPUT_FAILED", "CLAIM_EXTRACTION_FAILED", "CLAIMS_FAILED",
        MEDIA_UNSUPPORTED, MEDIA_INVALID, MEDIA_TOOL_UNAVAILABLE, OCR_UNAVAILABLE,
        TRANSCRIPTION_UNAVAILABLE, CONTENT_NOT_ALLOWED, *SOCIAL_FAILURES, *SECURITY_FAILURES,
        "QUEUE_UNAVAILABLE", "WORKER_FAILED", JOB_TIMEOUT, WORKER_LOST,
    ],
}

# Values of ``terminal_code`` on the investigation. None means "no special reason".
TERMINAL_CODES = {
    "COMPLETE": ["NO_CHECKABLE_CLAIMS"],
    "PARTIAL": ["NO_CHECKABLE_CLAIMS"],
    "FAILED": [
        "INPUT_FAILED", "CLAIM_EXTRACTION_FAILED", "CLAIMS_FAILED",
        MEDIA_UNSUPPORTED, MEDIA_INVALID, MEDIA_TOOL_UNAVAILABLE, OCR_UNAVAILABLE,
        TRANSCRIPTION_UNAVAILABLE, CONTENT_NOT_ALLOWED, *SOCIAL_FAILURES, *SECURITY_FAILURES,
        "QUEUE_UNAVAILABLE", "WORKER_FAILED", JOB_TIMEOUT, WORKER_LOST,
    ],
}

# ``InvestigationFailure.code`` values (investigation.failures / claims[].failures).
FAILURE_CODES = [
    "INPUT_FAILED", MEDIA_UNSUPPORTED, MEDIA_INVALID, MEDIA_TOOL_UNAVAILABLE,
    OCR_UNAVAILABLE, TRANSCRIPTION_UNAVAILABLE, CONTENT_NOT_ALLOWED, *SOCIAL_FAILURES, *SECURITY_FAILURES,
    "CLAIM_EXTRACTION_FAILED",
    "SEARCH_NOT_CONFIGURED", "SEARCH_FAILED",
    "FETCHER_MISSING", "COMPARE_FAILED",
    "STANCE_CLIENT_MISSING", "STANCE_FAILED", "STANCE_CLASSIFICATION_FAILED",
    "SOURCE_INTELLIGENCE_FAILED",
    "QUEUE_UNAVAILABLE", "WORKER_FAILED", JOB_TIMEOUT, WORKER_LOST,
]

# Strings that appear in ``warnings`` and are stable enough to branch on.
WARNING_CODES = [
    "NO_CHECKABLE_CLAIMS", "SEARCH_NO_RESULTS", "STANCE_CLIENT_MISSING", NO_USABLE_CONTENT,
    NO_QUESTION_RELEVANT_CLAIMS, *SOCIAL_WARNINGS,
]

HTTP_ERRORS = {
    "400": ["malformed multipart body"],
    "401": ["authentication required", "invalid or expired token"],
    "404": [
        "investigation not found", "report not ready", "report not available",
        "conversation not found", "chat is not available",
    ],
    "409": ["investigation is still running", "that message is already being processed"],
    "413": ["payload too large"],
    "415": ["use application/json or multipart/form-data", "archives are not accepted"],
    "422": [
        "request body is not JSON", "JSON body must be an object",
        "JSON submissions must set input_type to text or url", "invalid input",
        "input_type is required", "input_type is not supported",
        "text and url submissions use application/json",
        "file is required", "file is empty", "Idempotency-Key is too long", "question is too long",
        "limit must be a whole number from 1 to 100", "before is not a valid cursor",
        ADULT_LINK_MESSAGE,
        "message is required", "message is too long", "invalid chat request", "send either a message or an action",
        "that action is not available", "attachments are not supported yet",
    ],
    "429": ["too many submissions", "too many messages"],
    "500": ["internal error"],
    "503": ["job queue is unavailable", "authentication unavailable"],
}

# How callers authenticate. Supabase Auth issues the token; the API only verifies it.
AUTHENTICATION = {
    "scheme": "Bearer",
    "header": "Authorization",
    "token": "Supabase Auth access token (JWT)",
    "protected_routes": [
        "POST /api/investigations",
        "GET /api/investigations",
        "GET /api/investigations/{investigation_id}",
        "GET /api/investigations/{investigation_id}/report",
        "DELETE /api/investigations/{investigation_id}",
        "DELETE /api/investigations",
        "POST /api/chat",
        "GET /api/chat/conversations",
        "GET /api/chat/conversations/{conversation_id}",
        "GET /api/chat/investigations/{investigation_id}/card",
    ],
    "public_routes": ["GET /api/health", "GET /api/ready", "GET /openapi.json"],
    "unauthenticated_status": 401,
    "cross_user_status": 404,
    "verification_unavailable_status": 503,
    "forbidden_status_used": False,
}


def _limits() -> dict:
    field = Settings.model_fields if hasattr(Settings, "model_fields") else {}
    default = (lambda name: field[name].default) if field else (lambda name: getattr(Settings(), name))
    return {
        "text_max_utf8_bytes": default("api_max_upload_bytes"),
        "image_max_bytes": default("api_max_upload_bytes"),
        "document_max_bytes": default("fetch_max_document_bytes"),
        "video_max_bytes": default("video_max_bytes"),
        "video_max_duration_seconds": default("video_max_duration_s"),
        "video_max_keyframes": default("video_max_keyframes"),
        "submissions_per_minute_per_process": default("investigation_rate_limit_per_minute"),
        "idempotency_key_max_chars": 200,
        "question_max_chars": QUESTION_MAX_CHARS,
        "question_guided_max_claims_default": default("question_guided_max_claims"),
        "investigation_timeout_seconds": default("investigation_timeout_seconds"),
        "result_cache_ttl_seconds": default("investigation_cache_ttl_seconds"),
        "chat_message_max_chars": MESSAGE_MAX_CHARS,
        "chat_messages_per_minute_per_user": default("chat_rate_limit_per_minute"),
        "chat_investigations_per_minute_per_user": default("chat_create_limit_per_minute"),
        "chat_history_results_default": default("chat_history_max_results"),
        "chat_history_results_max": 10,
    }


def build_contract() -> dict:
    application = create_app()
    return {
        "contract_version": "1",
        "openapi": application.openapi(),
        "enums": {
            "investigation_status": [item.value for item in InvestigationStatus],
            "terminal_statuses": ["COMPLETE", "PARTIAL", "FAILED"],
            "claim_status": [item.value for item in ClaimRunStatus],
            "stage": [item.value for item in InvestigationStage],
            "stage_event_status": list(get_args(EventStatus)),
            "verdict_label": list(get_args(VerdictLabel)),
            "verdict_status": list(get_args(VerdictStatus)),
            "report_processing_status": list(get_args(ReportStatus)),
            "input_type": ["text", "url", "document", "image", "video"],
            "chat_intent": [item.value for item in ChatIntent],
            "chat_tool": [item.value for item in ChatToolName],
            "chat_action": [item.value for item in ChatActionType],
            "chat_client_action": sorted(item.value for item in CLIENT_ACTIONS),
            "chat_block_type": list(BLOCK_TYPES),
        },
        "emitted_stage_codes": EMITTED_STAGES,
        "terminal_codes": TERMINAL_CODES,
        "failure_codes": FAILURE_CODES,
        "warning_codes": WARNING_CODES,
        "authentication": AUTHENTICATION,
        "http_error_details": HTTP_ERRORS,
        "limits_at_code_defaults": _limits(),
    }


def render() -> str:
    return json.dumps(build_contract(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    if "--write" in sys.argv:
        CONTRACT_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONTRACT_PATH.write_text(render(), encoding="utf-8", newline="\n")
        print(f"wrote {CONTRACT_PATH}")
    else:
        sys.stdout.write(render())
