"""OllamaClient: request shape, error mapping, model discovery — all offline."""

from __future__ import annotations

import pytest

from sourceroot.services.llm import (
    LLMHTTPError,
    LLMModelMissingError,
    LLMTimeoutError,
    LLMUnavailableError,
)
from tests.fakes import fake_client, ollama_chat_response, ollama_tags_response

SCHEMA = {"type": "object", "properties": {"x": {"type": "string"}}}


def test_chat_payload_is_deterministic_and_schema_constrained():
    client, transport = fake_client(ollama_chat_response('{"x": "y"}'))
    result = client.chat_json("SYS", "USER", SCHEMA)

    call = transport.calls[0]
    assert call["method"] == "POST" and call["url"].endswith("/api/chat")
    payload = call["payload"]
    assert payload["model"] == "qwen3:8b"
    assert payload["stream"] is False
    assert payload["format"] == SCHEMA
    assert payload["options"]["temperature"] == 0.0
    assert payload["options"]["seed"] == 7
    assert payload["messages"][0] == {"role": "system", "content": "SYS"}
    assert payload["messages"][1] == {"role": "user", "content": "USER"}
    assert payload["think"] is False  # qwen3 thinking channel disabled
    assert result.content == '{"x": "y"}'
    assert result.total_duration_ms == 1500.0
    assert result.latency_ms >= 0


def test_non_thinking_model_does_not_send_think_flag():
    client, transport = fake_client(ollama_chat_response("{}", model="qwen2.5:7b-instruct"),
                                    model="qwen2.5:7b-instruct")
    client.chat_json("s", "u", SCHEMA)
    assert "think" not in transport.calls[0]["payload"]


def test_timeout_propagates_as_llm_timeout():
    client, _ = fake_client(LLMTimeoutError("slow"))
    with pytest.raises(LLMTimeoutError):
        client.chat_json("s", "u", SCHEMA)


def test_unreachable_propagates_as_llm_unavailable():
    client, _ = fake_client(LLMUnavailableError("down"))
    with pytest.raises(LLMUnavailableError):
        client.chat_json("s", "u", SCHEMA)


def test_404_model_not_found_becomes_model_missing_with_pull_hint():
    client, _ = fake_client(LLMHTTPError(404, '{"error":"model \'qwen3:8b\' not found"}'))
    with pytest.raises(LLMModelMissingError, match="ollama pull qwen3:8b"):
        client.chat_json("s", "u", SCHEMA)


def test_other_http_errors_are_not_disguised():
    client, _ = fake_client(LLMHTTPError(500, "boom"))
    with pytest.raises(LLMHTTPError):
        client.chat_json("s", "u", SCHEMA)


def test_malformed_ollama_body_is_an_error_not_a_claim():
    client, _ = fake_client({"model": "qwen3:8b", "done": True})  # no message.content
    with pytest.raises(LLMHTTPError, match="malformed"):
        client.chat_json("s", "u", SCHEMA)


def test_list_models_and_ensure_available():
    client, _ = fake_client(ollama_tags_response("qwen3:8b", "qwen2.5:7b-instruct"))
    assert client.list_models() == ["qwen3:8b", "qwen2.5:7b-instruct"]

    client, _ = fake_client(ollama_tags_response("qwen3:8b"))
    client.ensure_model_available()  # no raise

    client, _ = fake_client(ollama_tags_response("llama3:8b"))
    with pytest.raises(LLMModelMissingError, match="ollama pull qwen3:8b"):
        client.ensure_model_available()
