"""Settings are centralized, deterministic by default, and never pick a paid provider."""

from __future__ import annotations

import pytest

from sourceroot.config import ConfigError, Settings, load_settings


def test_defaults_are_local_ollama_and_deterministic():
    s = load_settings(env={})
    assert s.llm_backend == "ollama"
    assert s.ollama_base_url == "http://localhost:11434"
    assert s.ollama_model == "qwen3:8b"
    assert s.llm_temperature == 0.0
    assert s.llm_max_attempts == 2


def test_env_overrides_are_read():
    s = load_settings(env={
        "OLLAMA_BASE_URL": "http://box:11434/",
        "OLLAMA_MODEL": "qwen2.5:7b-instruct",
        "OLLAMA_TIMEOUT_S": "30",
        "LLM_MAX_ATTEMPTS": "1",
    })
    assert s.ollama_base_url == "http://box:11434"   # trailing slash stripped
    assert s.ollama_model == "qwen2.5:7b-instruct"
    assert s.ollama_timeout_s == 30.0
    assert s.llm_max_attempts == 1


def test_empty_openai_key_is_irrelevant():
    s = load_settings(env={"OPENAI_API_KEY": ""})
    assert s.llm_backend == "ollama"


def test_unsupported_backend_fails_loudly_and_never_falls_back():
    with pytest.raises(ConfigError, match="not supported"):
        load_settings(env={"LLM_BACKEND": "openai"})


def test_retry_bound_is_enforced():
    with pytest.raises(ConfigError):
        load_settings(env={"LLM_MAX_ATTEMPTS": "10"})


def test_bad_numeric_env_is_a_config_error():
    with pytest.raises(ConfigError, match="OLLAMA_TIMEOUT_S"):
        load_settings(env={"OLLAMA_TIMEOUT_S": "soon"})


@pytest.mark.parametrize("model,expected", [
    ("qwen3:8b", True), ("qwen2.5:7b-instruct", False), ("deepseek-r1:7b", True),
])
def test_thinking_is_disabled_only_for_thinking_models(model, expected):
    assert Settings(ollama_model=model).disable_thinking is expected
