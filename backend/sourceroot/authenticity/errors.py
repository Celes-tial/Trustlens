"""Typed media-authenticity failures.

Every error carries a stable ``status`` (one of the typed states) and a short ``reason`` code. None of them
ever carries a request header, a response body, a URL with credentials or the API key: the only free text is
fixed wording written here, plus an HTTP status number.
"""

from __future__ import annotations

# The typed overall states. COMPLETED is the only one that means "the provider answered in full".
COMPLETED = "COMPLETED"
NOT_CHECKED = "NOT_CHECKED"
UNAVAILABLE = "MEDIA_AUTHENTICITY_UNAVAILABLE"
QUOTA_EXHAUSTED = "MEDIA_AUTHENTICITY_QUOTA_EXHAUSTED"
RATE_LIMITED = "MEDIA_AUTHENTICITY_RATE_LIMITED"
TIMEOUT = "MEDIA_AUTHENTICITY_TIMEOUT"
PARTIAL = "MEDIA_AUTHENTICITY_PARTIAL"

FAILURE_STATES = frozenset({UNAVAILABLE, QUOTA_EXHAUSTED, RATE_LIMITED, TIMEOUT, PARTIAL})

# Reason codes (the "why" behind a typed state).
MISSING_API_KEY = "missing_api_key"
INVALID_API_KEY = "invalid_api_key"
QUOTA = "quota_exhausted"
RATE_LIMIT = "rate_limited"
PROVIDER_TIMEOUT = "timeout"
PROVIDER_UNAVAILABLE = "provider_unavailable"
MALFORMED_RESPONSE = "malformed_response"
PARTIAL_RESPONSE = "partial_response"
UNSUPPORTED_MEDIA = "unsupported_media"
CIRCUIT_OPEN = "circuit_open"
CLIP_FAILED = "clip_failed"

# A failure that says nothing about the media: retrying later (or after fixing configuration) can succeed.
# An unsupported file is the one permanent reason.
_PERMANENT_REASONS = frozenset({UNSUPPORTED_MEDIA})


def is_transient(status: str, reason: str | None) -> bool:
    """True when the result describes this deployment at this moment rather than the media."""
    return status in FAILURE_STATES and reason not in _PERMANENT_REASONS


class AuthenticityError(RuntimeError):
    """Base class. ``status`` and ``reason`` are the typed state; the message is fixed wording."""

    status = UNAVAILABLE
    reason = PROVIDER_UNAVAILABLE
    message = "the media authenticity provider is unavailable"

    def __init__(self, message: str | None = None, *, http_status: int | None = None,
                 retry_after_s: float | None = None):
        super().__init__(message or self.message)
        self.http_status = http_status
        self.retry_after_s = retry_after_s

    def __str__(self) -> str:                                     # never anything but fixed wording + a number
        base = self.args[0] if self.args else self.message
        return f"{base} (HTTP {self.http_status})" if self.http_status else str(base)


class MissingApiKey(AuthenticityError):
    status, reason = UNAVAILABLE, MISSING_API_KEY
    message = "no API key is configured for the media authenticity provider"


class InvalidApiKey(AuthenticityError):
    status, reason = UNAVAILABLE, INVALID_API_KEY
    message = "the media authenticity provider rejected the configured API key"


class QuotaExhausted(AuthenticityError):
    status, reason = QUOTA_EXHAUSTED, QUOTA
    message = "the media authenticity provider quota is exhausted"


class RateLimited(AuthenticityError):
    status, reason = RATE_LIMITED, RATE_LIMIT
    message = "the media authenticity provider is rate limiting requests"


class ProviderTimeout(AuthenticityError):
    status, reason = TIMEOUT, PROVIDER_TIMEOUT
    message = "the media authenticity provider did not answer in time"


class ProviderUnavailable(AuthenticityError):
    status, reason = UNAVAILABLE, PROVIDER_UNAVAILABLE
    message = "the media authenticity provider is unavailable"


class MalformedResponse(AuthenticityError):
    status, reason = UNAVAILABLE, MALFORMED_RESPONSE
    message = "the media authenticity provider returned an unreadable response"


class UnsupportedMedia(AuthenticityError):
    status, reason = UNAVAILABLE, UNSUPPORTED_MEDIA
    message = "the media authenticity provider cannot analyze this media"


class ClipFailed(AuthenticityError):
    status, reason = UNAVAILABLE, CLIP_FAILED
    message = "the part of the video to analyze could not be prepared"


class TransportTimeout(RuntimeError):
    """The transport gave up waiting. Raised by a transport, mapped to ``ProviderTimeout`` by the provider."""


class TransportError(RuntimeError):
    """The transport could not reach the provider. Fixed wording only."""
