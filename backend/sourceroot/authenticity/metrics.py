"""Internal counters for media authenticity. Never part of the public API, never contains a credential.

Per-process, thread-safe, and readable with ``snapshot()``. Each analysis also writes one structured line
through the existing ``log_timing`` convention (event ``media_authenticity``).
"""

from __future__ import annotations

import threading
from typing import Any

COUNTERS = (
    "authenticity_api_calls",
    "authenticity_cache_hits",
    "authenticity_cache_misses",
    "authenticity_total_ms",
    "authenticity_timeout_count",
    "authenticity_quota_errors",
    "authenticity_rate_limit_errors",
    "authenticity_reports_requested",
    "authenticity_video_seconds_analyzed",
)


class AuthenticityMetrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._values: dict[str, float] = {name: 0 for name in COUNTERS}

    def add(self, name: str, amount: float = 1) -> None:
        if name not in self._values:
            raise KeyError(name)
        with self._lock:
            self._values[name] += amount

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                name: (round(value, 1) if isinstance(value, float) else value)
                for name, value in self._values.items()
            }

    def reset(self) -> None:
        with self._lock:
            self._values = {name: 0 for name in COUNTERS}


# The process-wide instance the default service uses. Tests inject their own.
METRICS = AuthenticityMetrics()
