"""Structured logs for one investigation. Values stay short and non-secret."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

_LOG = logging.getLogger("trustlens")
_BLOCKED = frozenset({
    "authorization",
    "password",
    "secret",
    "token",
    "database_url",
    "redis_url",
    "payload",
    "text",
    "traceback",
    "api_key",
})


def log_event(event: str, **fields: Any) -> None:
    safe = {
        key: value
        for key, value in fields.items()
        if key.lower() not in _BLOCKED and not key.lower().endswith("_url")
    }
    if not _LOG.handlers:
        logging.basicConfig(level=logging.INFO)
    _LOG.info("%s", json.dumps({"event": event, **safe}, default=str, ensure_ascii=True))


class StageTimer:
    def __init__(self) -> None:
        self.started = time.perf_counter()

    def milliseconds(self) -> int:
        return int((time.perf_counter() - self.started) * 1000)
