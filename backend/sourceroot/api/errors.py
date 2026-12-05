"""HTTP error policy for the TrustLens API.

A finished investigation whose status is FAILED, PARTIAL, or whose verdict is
INSUFFICIENT_EVIDENCE is a normal response. Only an unexpected exception becomes
HTTP 500, and that body is a fixed sentence. Tracebacks are not returned.
"""

from __future__ import annotations

from fastapi.responses import JSONResponse

INTERNAL_DETAIL = "internal error"


def error_response(status_code: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": detail})


def internal_error_response() -> JSONResponse:
    return error_response(500, INTERNAL_DETAIL)
