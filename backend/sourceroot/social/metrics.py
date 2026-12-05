"""Internal counters for social URL resolution. Never part of the public API, never holds a credential or cookie.

Per-process and thread-safe; ``snapshot()`` reads them. Each resolution also writes one structured line through
the existing ``log_timing`` convention (event ``social_resolution``).
"""

from __future__ import annotations

import threading
from typing import Any

COUNTERS = (
    "social_urls_seen",
    "social_direct_fetch_success",
    "social_direct_fetch_blocked",
    "social_search_recovery_attempts",
    "social_recovery_success",
    "social_recovery_partial",
    "social_recovery_failed",
    "social_media_available",
    "social_media_unavailable",
    "social_cache_hits",
    "social_resolution_ms",
)


class SocialMetrics:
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
            return {name: (round(v, 1) if isinstance(v, float) else v) for name, v in self._values.items()}

    def reset(self) -> None:
        with self._lock:
            self._values = {name: 0 for name in COUNTERS}


METRICS = SocialMetrics()
