"""Internal counters for the investigation assistant. Counts and milliseconds only.

A message, a claim, a URL, a title or an investigation id is never recorded here or in the log line a turn writes:
those are the user's own data and the counters do not need them. Per-process and thread-safe; ``snapshot()`` reads them.
"""

from __future__ import annotations

import threading
from typing import Any

COUNTERS = (
    "chat_messages",
    "chat_conversations",
    "chat_out_of_scope",
    "chat_tool_calls",
    "chat_tool_failures",
    "chat_create_investigation",
    "chat_history_search",
    "chat_report_explanations",
    "chat_navigation_actions",
    "chat_classifier_failures",
    "chat_llm_failures",
    "chat_rate_limited",
    "chat_clarifications",
    "chat_replays",
    "chat_explanation_rejected",
    "chat_total_ms",
)


class ChatMetrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._values: dict[str, float] = {name: 0 for name in COUNTERS}
        self._intents: dict[str, int] = {}

    def add(self, name: str, amount: float = 1) -> None:
        if name not in self._values:
            raise KeyError(name)
        with self._lock:
            self._values[name] += amount

    def intent(self, name: str) -> None:
        with self._lock:
            self._intents[name] = self._intents.get(name, 0) + 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            out: dict[str, Any] = {name: (round(v, 1) if isinstance(v, float) else v) for name, v in self._values.items()}
            out["chat_intent_counts"] = dict(sorted(self._intents.items()))
            return out

    def reset(self) -> None:
        with self._lock:
            self._values = {name: 0 for name in COUNTERS}
            self._intents = {}


METRICS = ChatMetrics()
