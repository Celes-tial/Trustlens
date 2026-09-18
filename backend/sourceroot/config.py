"""Centralized runtime configuration for SourceRoot services.

Only the `services` layer reads settings. Pure modules (numbers.py, contracts.py)
never touch the environment. v1 supports exactly one LLM backend — local Ollama —
and no paid provider is ever selected implicitly. OPENAI_API_KEY is deliberately
not read; it may be empty or absent.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass


class ConfigError(RuntimeError):
    """Raised for invalid or unsupported configuration."""


SUPPORTED_LLM_BACKENDS: tuple[str, ...] = ("ollama",)

# Model families that emit a "thinking" channel; we disable it for extraction so
# the response is the JSON object only.
THINKING_MODEL_PREFIXES: tuple[str, ...] = ("qwen3", "deepseek-r1")


@dataclass(frozen=True)
class Settings:
    llm_backend: str = "ollama"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen3:8b"
    ollama_timeout_s: float = 120.0
    # Extraction is a structured task: deterministic settings, no creativity.
    llm_temperature: float = 0.0
    llm_seed: int = 7
    llm_num_predict: int = 400
    llm_max_attempts: int = 2  # 1 attempt + 1 structured repair

    @property
    def disable_thinking(self) -> bool:
        return self.ollama_model.lower().startswith(THINKING_MODEL_PREFIXES)


def _get_float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be a number, got {raw!r}") from exc


def _get_int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be an integer, got {raw!r}") from exc


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build Settings from `env` (defaults to os.environ). Fails loudly on bad config."""
    e: Mapping[str, str] = os.environ if env is None else env

    backend = e.get("LLM_BACKEND", "ollama").strip().lower() or "ollama"
    if backend not in SUPPORTED_LLM_BACKENDS:
        raise ConfigError(
            f"LLM_BACKEND={backend!r} is not supported in v1. "
            f"Supported: {', '.join(SUPPORTED_LLM_BACKENDS)}. "
            "SourceRoot does not fall back to a paid provider."
        )

    max_attempts = _get_int(e, "LLM_MAX_ATTEMPTS", 2)
    if not 1 <= max_attempts <= 3:
        raise ConfigError("LLM_MAX_ATTEMPTS must be between 1 and 3 (no uncontrolled retries)")

    return Settings(
        llm_backend=backend,
        ollama_base_url=e.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/"),
        ollama_model=e.get("OLLAMA_MODEL", "qwen3:8b").strip() or "qwen3:8b",
        ollama_timeout_s=_get_float(e, "OLLAMA_TIMEOUT_S", 120.0),
        llm_temperature=_get_float(e, "LLM_TEMPERATURE", 0.0),
        llm_seed=_get_int(e, "LLM_SEED", 7),
        llm_num_predict=_get_int(e, "LLM_NUM_PREDICT", 400),
        llm_max_attempts=max_attempts,
    )
