"""A small per-user sliding-window limiter. In-process, like the API's own submission limit.

Keyed by the authenticated user id, so one person's burst never slows another's. A limit of 0 turns it off.
"""

from __future__ import annotations

import time
from collections import deque
from threading import Lock
from typing import Callable


class Pause:
    """Stop asking a flaky dependency for a while. After ``threshold`` failures in a row it is closed for ``cooldown_s``;
    then one try is let through (success reopens it, another failure closes it again). ``cooldown_s <= 0`` never pauses.

    Used for the optional explanation model: the stored-facts text is instant and correct, so a model that keeps timing out
    should cost the person one wait, not one per message.
    """

    def __init__(self, threshold: int = 2, cooldown_s: float = 300.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.threshold = threshold
        self.cooldown = cooldown_s
        self._clock = clock
        self._failures = 0
        self._until = 0.0
        self._lock = Lock()

    def allowed(self) -> bool:
        if self.cooldown <= 0:
            return True
        with self._lock:
            return self._clock() >= self._until

    def succeeded(self) -> None:
        with self._lock:
            self._failures = 0
            self._until = 0.0

    def failed(self) -> None:
        if self.cooldown <= 0:
            return
        with self._lock:
            self._failures += 1
            if self._failures >= self.threshold:
                self._until = self._clock() + self.cooldown
                self._failures = self.threshold - 1       # the next try after the pause is a single probe


class SlidingWindow:
    def __init__(self, limit: int, window_s: float = 60.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.limit = limit
        self.window = window_s
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = Lock()

    def allow(self, key: str) -> bool:
        if self.limit <= 0:
            return True
        now = self._clock()
        cutoff = now - self.window
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            if len(self._hits) > 5000:
                for other in [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]:
                    del self._hits[other]
            return True
