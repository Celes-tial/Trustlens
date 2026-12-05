"""Ollama client — the single place SourceRoot speaks HTTP to a language model.

Nothing else in the codebase makes raw model calls. The client is synchronous
(the v1 worker is one Python process) and takes an injectable `Transport` so unit
tests never need a running Ollama.

Infrastructure problems raise typed LLMError subclasses; they are NOT extraction
failures and callers must not convert them into ExtractionFailure.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Protocol

from sourceroot.config import Settings, load_settings

# --- errors ------------------------------------------------------------------


class LLMError(RuntimeError):
    """Base class for model-infrastructure errors."""


class LLMUnavailableError(LLMError):
    """Ollama is not reachable (not installed / not running / wrong URL)."""


class LLMTimeoutError(LLMError):
    """The request exceeded the configured timeout."""


class LLMModelMissingError(LLMError):
    """Ollama is running but the configured model has not been pulled."""


class LLMHTTPError(LLMError):
    """Ollama answered with an HTTP error we do not have a more specific class for."""

    def __init__(self, status: int, body: str):
        super().__init__(f"Ollama HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


# --- transport ---------------------------------------------------------------


class Transport(Protocol):
    """Performs one HTTP round-trip and returns the parsed JSON body.

    Implementations must translate their own exceptions into LLMError subclasses:
    connection problems -> LLMUnavailableError, timeouts -> LLMTimeoutError,
    HTTP >= 400 -> LLMHTTPError.
    """

    def __call__(
        self, method: str, url: str, payload: dict[str, Any] | None, timeout_s: float
    ) -> dict[str, Any]: ...


def httpx_transport(
    method: str, url: str, payload: dict[str, Any] | None, timeout_s: float
) -> dict[str, Any]:
    """Default transport backed by httpx (imported lazily so tests never need it)."""
    import httpx

    try:
        with httpx.Client(timeout=timeout_s) as client:
            response = client.request(method, url, json=payload)
    except httpx.TimeoutException as exc:
        raise LLMTimeoutError(f"Ollama request to {url} timed out after {timeout_s}s") from exc
    except httpx.HTTPError as exc:
        raise LLMUnavailableError(
            f"Cannot reach Ollama at {url}: {exc}. Is Ollama installed and running? "
            "(https://ollama.com/download, then `ollama serve`)"
        ) from exc
    if response.status_code >= 400:
        raise LLMHTTPError(response.status_code, response.text)
    return response.json()


# --- client ------------------------------------------------------------------


@dataclass(frozen=True)
class ChatResult:
    content: str
    model: str
    latency_ms: float                 # measured client-side, wall clock
    total_duration_ms: float | None   # reported by Ollama, if present
    eval_count: int | None            # generated tokens, if present


class OllamaClient:
    """Thin, deterministic wrapper over Ollama's /api/chat and /api/tags."""

    def __init__(self, settings: Settings | None = None, transport: Transport | None = None):
        self.settings = settings or load_settings()
        self._transport: Transport = transport or httpx_transport

    # -- helpers --------------------------------------------------------------

    def _url(self, path: str) -> str:
        return f"{self.settings.ollama_base_url}{path}"

    def _request(self, method: str, path: str, payload: dict[str, Any] | None) -> dict[str, Any]:
        try:
            return self._transport(method, self._url(path), payload, self.settings.ollama_timeout_s)
        except LLMHTTPError as exc:
            if exc.status == 404 and "not found" in exc.body.lower():
                raise LLMModelMissingError(self._missing_model_message()) from exc
            raise

    def _missing_model_message(self) -> str:
        return (
            f"Model {self.settings.ollama_model!r} is not installed in Ollama. "
            f"Run: ollama pull {self.settings.ollama_model}"
        )

    # -- public ---------------------------------------------------------------

    def list_models(self) -> list[str]:
        """Names of locally installed models (raises LLMUnavailableError if Ollama is down)."""
        body = self._request("GET", "/api/tags", None)
        return [m.get("name", "") for m in body.get("models", []) if m.get("name")]

    def ensure_model_available(self) -> None:
        """Raise LLMModelMissingError with a `ollama pull` hint if the model is absent."""
        installed = self.list_models()
        wanted = self.settings.ollama_model
        # "qwen3:8b" is listed as "qwen3:8b"; a bare "qwen3" matches "qwen3:latest".
        if wanted in installed or (":" not in wanted and f"{wanted}:latest" in installed):
            return
        raise LLMModelMissingError(self._missing_model_message())

    def cache_identity(self) -> dict[str, Any] | None:
        """What a stored answer depends on: model name, its content digest, and every sampling parameter.

        The digest comes from Ollama's ``/api/tags`` (read once per client). A model whose digest cannot be read
        has no identity (None) and nothing is cached for it: a re-pulled tag with the same name must not be
        mistaken for the model that produced an older answer."""
        cached = getattr(self, "_identity", None)
        if cached is not None:
            return cached or None
        s = self.settings
        digest = None
        try:
            body = self._request("GET", "/api/tags", None)
            wanted = s.ollama_model
            for entry in body.get("models", []):
                name = entry.get("name") or entry.get("model")
                if name == wanted or (":" not in wanted and name == f"{wanted}:latest"):
                    digest = entry.get("digest")
                    break
        except Exception:                                   # noqa: BLE001 - no digest, no identity, no caching
            digest = None
        if not digest:
            self._identity = {}
            return None
        self._identity = {
            "backend": s.llm_backend, "model": s.ollama_model, "digest": digest,
            "temperature": s.llm_temperature, "seed": s.llm_seed, "num_predict": s.llm_num_predict,
            "max_attempts": s.llm_max_attempts, "disable_thinking": getattr(s, "disable_thinking", None),
        }
        return self._identity

    def version(self) -> str | None:
        body = self._request("GET", "/api/version", None)
        return body.get("version")

    def chat_json(
        self,
        system: str,
        user: str,
        json_schema: dict[str, Any],
        *,
        num_predict: int | None = None,
        images: list[str] | None = None,
    ) -> ChatResult:
        """One structured-output chat turn. Returns the raw content string; the caller
        validates it (this client does not know about Claims). `num_predict` raises or
        lowers the output limit for this call only; None uses Settings.llm_num_predict.
        `images` are base64-encoded image bytes attached to the user turn (vision models only)."""
        s = self.settings
        payload: dict[str, Any] = {
            "model": s.ollama_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "format": json_schema,  # Ollama constrains decoding to this JSON schema
            "options": {
                "temperature": s.llm_temperature,
                "seed": s.llm_seed,
                "num_predict": num_predict if num_predict is not None else s.llm_num_predict,
            },
            "keep_alive": "10m",
        }
        if images:
            payload["messages"][1]["images"] = images
        if s.disable_thinking:
            payload["think"] = False

        started = time.perf_counter()
        body = self._request("POST", "/api/chat", payload)
        latency_ms = (time.perf_counter() - started) * 1000.0

        content = (body.get("message") or {}).get("content")
        if not isinstance(content, str):
            raise LLMHTTPError(200, f"malformed Ollama response (no message.content): {body!r}")
        total_ns = body.get("total_duration")
        return ChatResult(
            content=content,
            model=body.get("model", s.ollama_model),
            latency_ms=latency_ms,
            total_duration_ms=(total_ns / 1e6) if isinstance(total_ns, (int, float)) else None,
            eval_count=body.get("eval_count") if isinstance(body.get("eval_count"), int) else None,
        )
