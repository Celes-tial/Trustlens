"""A temporary circuit for the media authenticity provider, and its internal health record.

Quota exhaustion, a rejected key and a rate limit open it at once; ordinary failures (timeout, outage,
unreadable answer) open it after ``failure_threshold`` in a row. While open, no request is sent: the caller
gets the state that opened it. After ``cooldown_s`` one trial request is let through (half-open); success
closes the circuit, a failure opens it again. Cache hits never consult it.

State is per process and shared by name, because a worker builds its runner for every job.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from sourceroot.authenticity import errors

CLOSED = "closed"
OPEN = "open"
HALF_OPEN = "half_open"

DEFAULT_FAILURE_THRESHOLD = 3
DEFAULT_COOLDOWN_S = 600.0
DEFAULT_RATE_LIMIT_PAUSE_S = 60.0

_IMMEDIATE = frozenset({errors.QUOTA, errors.INVALID_API_KEY})


class CircuitBreaker:
    def __init__(
        self,
        name: str = "aiornot",
        *,
        failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
        cooldown_s: float = DEFAULT_COOLDOWN_S,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.name = name
        self.failure_threshold = max(1, int(failure_threshold))
        self.cooldown_s = max(0.0, float(cooldown_s))
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._state = CLOSED
        self._consecutive = 0
        self._opened_until = 0.0
        self._open_status: str | None = None
        self._open_reason: str | None = None
        self._trial_in_flight = False
        self._failures_total = 0
        self._successes_total = 0
        self._last_reason: str | None = None

    # -- decisions ---------------------------------------------------------------------------------------

    def allow(self) -> tuple[bool, str | None, str | None]:
        """``(allowed, status, reason)``. When not allowed, status/reason are the state that opened it."""
        with self._lock:
            if self._state == CLOSED:
                return True, None, None
            if self._state == OPEN and self._clock() >= self._opened_until:
                self._state = HALF_OPEN
                self._trial_in_flight = False
            if self._state == HALF_OPEN and not self._trial_in_flight:
                self._trial_in_flight = True
                return True, None, None
            return False, self._open_status or errors.UNAVAILABLE, errors.CIRCUIT_OPEN

    def record_success(self) -> None:
        with self._lock:
            self._successes_total += 1
            self._state = CLOSED
            self._consecutive = 0
            self._trial_in_flight = False
            self._open_status = self._open_reason = None

    def record_failure(self, error: errors.AuthenticityError) -> None:
        """Count a failure. Unsupported media, or a segment we could not cut, says nothing about the provider's
        health: it is not counted, and a half-open trial it consumed is released."""
        if error.reason in (errors.UNSUPPORTED_MEDIA, errors.CLIP_FAILED):
            with self._lock:
                self._trial_in_flight = False
            return
        with self._lock:
            self._failures_total += 1
            self._last_reason = error.reason
            self._consecutive += 1
            self._trial_in_flight = False
            if error.reason in _IMMEDIATE:
                self._open(error, self.cooldown_s)
            elif error.reason == errors.RATE_LIMIT:
                pause = error.retry_after_s if error.retry_after_s is not None else DEFAULT_RATE_LIMIT_PAUSE_S
                self._open(error, min(max(pause, 1.0), self.cooldown_s) if self.cooldown_s else 0.0)
            elif self._state == HALF_OPEN or self._consecutive >= self.failure_threshold:
                self._open(error, self.cooldown_s)

    def _open(self, error: errors.AuthenticityError, seconds: float) -> None:
        self._state = OPEN
        self._opened_until = self._clock() + seconds
        self._open_status = error.status
        self._open_reason = error.reason

    # -- inspection --------------------------------------------------------------------------------------

    @property
    def state(self) -> str:
        with self._lock:
            if self._state == OPEN and self._clock() >= self._opened_until:
                return HALF_OPEN
            return self._state

    def health(self) -> dict[str, Any]:
        """Internal provider health. Never contains a credential."""
        with self._lock:
            state = HALF_OPEN if self._state == OPEN and self._clock() >= self._opened_until else self._state
            remaining = max(0.0, self._opened_until - self._clock()) if state == OPEN else 0.0
            return {
                "provider": self.name,
                "state": state,
                "consecutive_failures": self._consecutive,
                "failures_total": self._failures_total,
                "successes_total": self._successes_total,
                "last_failure_reason": self._last_reason,
                "open_status": self._open_status,
                "open_remaining_s": round(remaining, 1),
            }

    def reset(self) -> None:
        with self._lock:
            self._state = CLOSED
            self._consecutive = 0
            self._opened_until = 0.0
            self._open_status = self._open_reason = None
            self._trial_in_flight = False


_BREAKERS: dict[str, CircuitBreaker] = {}
_BREAKERS_LOCK = threading.Lock()


def shared_breaker(name: str, *, cooldown_s: float = DEFAULT_COOLDOWN_S) -> CircuitBreaker:
    """The process-wide breaker for a provider, created on first use."""
    with _BREAKERS_LOCK:
        breaker = _BREAKERS.get(name)
        if breaker is None:
            breaker = _BREAKERS[name] = CircuitBreaker(name, cooldown_s=cooldown_s)
        else:
            breaker.cooldown_s = max(0.0, float(cooldown_s))
        return breaker


def reset_shared_breakers() -> None:
    with _BREAKERS_LOCK:
        _BREAKERS.clear()
