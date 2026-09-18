"""Offline test doubles for the Ollama transport. No network, no Ollama."""

from __future__ import annotations

import json
from typing import Any

from sourceroot.config import Settings
from sourceroot.services.llm import OllamaClient


def ollama_chat_response(content: str | dict[str, Any], model: str = "qwen3:8b") -> dict[str, Any]:
    """Shape of a non-streaming /api/chat reply. `content` may be a dict (dumped) or raw text."""
    text = json.dumps(content) if isinstance(content, dict) else content
    return {
        "model": model,
        "message": {"role": "assistant", "content": text},
        "done": True,
        "total_duration": 1_500_000_000,  # 1.5 s in ns
        "eval_count": 80,
    }


def ollama_tags_response(*names: str) -> dict[str, Any]:
    return {"models": [{"name": n} for n in names]}


class FakeTransport:
    """Returns queued replies in order; a queued Exception is raised instead."""

    def __init__(self, *responses: dict[str, Any] | Exception):
        self.queue = list(responses)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, method: str, url: str, payload: dict[str, Any] | None, timeout_s: float):
        self.calls.append({"method": method, "url": url, "payload": payload, "timeout_s": timeout_s})
        if not self.queue:
            raise AssertionError("FakeTransport: unexpected extra call")
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def fake_client(*responses: dict[str, Any] | Exception, model: str = "qwen3:8b") -> tuple[OllamaClient, FakeTransport]:
    transport = FakeTransport(*responses)
    client = OllamaClient(settings=Settings(ollama_model=model), transport=transport)
    return client, transport
