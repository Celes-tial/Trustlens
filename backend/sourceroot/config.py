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
# "none" disables general-web retrieval (scholarly-only); no paid provider exists.
SUPPORTED_WEB_SEARCH_PROVIDERS: tuple[str, ...] = ("searxng", "none")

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

    # Scholarly retrieval (services/openalex.py). The API key is OPTIONAL: OpenAlex
    # serves unauthenticated requests; `mailto` opts into the faster polite pool.
    openalex_base_url: str = "https://api.openalex.org"
    openalex_api_key: str | None = None
    openalex_mailto: str | None = None
    openalex_timeout_s: float = 20.0
    # Crossref (services/crossref.py). Complements OpenAlex; it is not called
    # unless a caller injects CrossrefClient. Contact email opts into the polite pool.
    crossref_base_url: str = "https://api.crossref.org"
    crossref_timeout_s: float = 20.0
    crossref_max_results: int = 20
    crossref_contact_email: str | None = None
    # Per-query result cap before deduplication (v1: 5-10 is enough).
    retrieval_per_query_limit: int = 8
    retrieval_max_queries: int = 5

    # General web / report retrieval (services/searxng.py). Self-hosted SearXNG:
    # no paid API. "none" turns the web path off.
    web_search_provider: str = "searxng"
    searxng_base_url: str = "http://localhost:8080"
    web_search_timeout_s: float = 20.0
    web_search_results_per_query: int = 8
    web_search_max_queries: int = 5

    # Depth-1 source expansion (pipeline/expand.py). 0 disables; 1 is the maximum:
    # discovered candidates are never expanded themselves.
    source_expansion_max_depth: int = 1
    source_expansion_max_parents: int = 3
    # Link-discovery fetch is NOT document acquisition: small and short by design.
    link_discovery_timeout_s: float = 10.0
    link_discovery_max_bytes: int = 512_000

    # Document acquisition (services/fetch.py). This IS the full download path:
    # streamed, SSRF-validated per hop, hard byte cap, stored by SHA-256.
    fetch_max_document_bytes: int = 15_728_640     # 15 MB
    fetch_connect_timeout_s: float = 10.0
    fetch_read_timeout_s: float = 30.0
    fetch_max_redirects: int = 4                   # 3-5 per spec; one documented value
    fetch_contact: str | None = None               # appended to the User-Agent if set
    blob_dir: str = "data/blobs"                   # content-addressed store, git-ignored
    # Parsing (parsing/). Parsers run in a bounded subprocess by default.
    parse_timeout_s: float = 60.0
    parse_in_subprocess: bool = True

    # Video input (inputs/video.py). Probe and frame extraction stay bounded.
    # These are demo-sized caps, not a media-platform limit.
    video_max_bytes: int = 52_428_800          # 50 MB
    video_max_duration_s: float = 180.0        # 3 minutes
    video_max_keyframes: int = 5
    video_probe_timeout_s: float = 15.0
    video_frame_timeout_s: float = 20.0

    # HTTP transport (api/). The API does not choose providers. Bind to localhost
    # unless a host is set. CORS is closed until origins are listed. `*` is rejected.
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    cors_allowed_origins: tuple[str, ...] = ()
    api_max_upload_bytes: int = 15_728_640

    # Persistence and queue. The API process does not open these connections
    # unless a caller builds the Postgres store or the Redis queue.
    database_url: str = "postgresql+psycopg://trustlens:changeme@localhost:5432/trustlens"
    redis_url: str = "redis://localhost:6379/0"
    redis_queue_name: str = "trustlens"
    worker_max_retries: int = 2
    cache_pipeline_version: str = "1"
    investigation_cache_ttl_seconds: int = 604_800
    investigation_lock_ttl_seconds: int = 3_600
    investigation_rate_limit_per_minute: int = 30

    @property
    def user_agent(self) -> str:
        base = "SourceRoot/0.1 academic-capstone"
        return f"{base} (+{self.fetch_contact})" if self.fetch_contact else base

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

    per_query = _get_int(e, "RETRIEVAL_PER_QUERY_LIMIT", 8)
    if not 1 <= per_query <= 25:
        raise ConfigError("RETRIEVAL_PER_QUERY_LIMIT must be between 1 and 25 (v1 never pages)")
    max_queries = _get_int(e, "RETRIEVAL_MAX_QUERIES", 5)
    if not 1 <= max_queries <= 8:
        raise ConfigError("RETRIEVAL_MAX_QUERIES must be between 1 and 8")

    web_provider = e.get("WEB_SEARCH_PROVIDER", "searxng").strip().lower() or "searxng"
    if web_provider not in SUPPORTED_WEB_SEARCH_PROVIDERS:
        raise ConfigError(
            f"WEB_SEARCH_PROVIDER={web_provider!r} is not supported. "
            f"Supported: {', '.join(SUPPORTED_WEB_SEARCH_PROVIDERS)}. "
            "SourceRoot does not fall back to a paid search API."
        )
    web_per_query = _get_int(e, "WEB_SEARCH_RESULTS_PER_QUERY", 8)
    if not 1 <= web_per_query <= 25:
        raise ConfigError("WEB_SEARCH_RESULTS_PER_QUERY must be between 1 and 25")
    web_max_queries = _get_int(e, "WEB_SEARCH_MAX_QUERIES", 5)
    if not 1 <= web_max_queries <= 8:
        raise ConfigError("WEB_SEARCH_MAX_QUERIES must be between 1 and 8")
    expansion_depth = _get_int(e, "SOURCE_EXPANSION_MAX_DEPTH", 1)
    if expansion_depth not in (0, 1):
        raise ConfigError("SOURCE_EXPANSION_MAX_DEPTH must be 0 or 1 (no recursive crawling)")
    expansion_parents = _get_int(e, "SOURCE_EXPANSION_MAX_PARENTS", 3)
    if not 1 <= expansion_parents <= 10:
        raise ConfigError("SOURCE_EXPANSION_MAX_PARENTS must be between 1 and 10")
    link_max_bytes = _get_int(e, "LINK_DISCOVERY_MAX_BYTES", 512_000)
    if not 10_000 <= link_max_bytes <= 2_000_000:
        raise ConfigError("LINK_DISCOVERY_MAX_BYTES must be between 10000 and 2000000")

    max_doc_bytes = _get_int(e, "MAX_DOCUMENT_BYTES", 15_728_640)
    if not 100_000 <= max_doc_bytes <= 104_857_600:
        raise ConfigError("MAX_DOCUMENT_BYTES must be between 100000 and 104857600 (100 MB)")
    max_redirects = _get_int(e, "FETCH_MAX_REDIRECTS", 4)
    if not 0 <= max_redirects <= 5:
        raise ConfigError("FETCH_MAX_REDIRECTS must be between 0 and 5")
    parse_timeout = _get_float(e, "PARSE_TIMEOUT_S", 60.0)
    if not 1.0 <= parse_timeout <= 600.0:
        raise ConfigError("PARSE_TIMEOUT_S must be between 1 and 600")
    parse_subprocess_raw = e.get("PARSE_IN_SUBPROCESS", "true").strip().lower()
    if parse_subprocess_raw not in ("true", "false", "1", "0", "yes", "no", ""):
        raise ConfigError("PARSE_IN_SUBPROCESS must be true or false")

    video_max_bytes = _get_int(e, "VIDEO_MAX_BYTES", 52_428_800)
    if not 1_000_000 <= video_max_bytes <= 209_715_200:
        raise ConfigError("VIDEO_MAX_BYTES must be between 1000000 and 209715200 (200 MB)")
    video_max_duration = _get_float(e, "VIDEO_MAX_DURATION_S", 180.0)
    if not 1.0 <= video_max_duration <= 3600.0:
        raise ConfigError("VIDEO_MAX_DURATION_S must be between 1 and 3600")
    video_max_keyframes = _get_int(e, "VIDEO_MAX_KEYFRAMES", 5)
    if not 1 <= video_max_keyframes <= 8:
        raise ConfigError("VIDEO_MAX_KEYFRAMES must be between 1 and 8")
    video_probe_timeout = _get_float(e, "VIDEO_PROBE_TIMEOUT_S", 15.0)
    video_frame_timeout = _get_float(e, "VIDEO_FRAME_TIMEOUT_S", 20.0)
    if not 1.0 <= video_probe_timeout <= 120.0:
        raise ConfigError("VIDEO_PROBE_TIMEOUT_S must be between 1 and 120")
    if not 1.0 <= video_frame_timeout <= 120.0:
        raise ConfigError("VIDEO_FRAME_TIMEOUT_S must be between 1 and 120")

    api_port = _get_int(e, "API_PORT", 8000)
    if not 1 <= api_port <= 65535:
        raise ConfigError("API_PORT must be between 1 and 65535")
    api_host = e.get("API_HOST", "127.0.0.1").strip() or "127.0.0.1"
    api_max_upload = _get_int(e, "API_MAX_UPLOAD_BYTES", 15_728_640)
    if not 1_000 <= api_max_upload <= 104_857_600:
        raise ConfigError("API_MAX_UPLOAD_BYTES must be between 1000 and 104857600")
    cors_raw = e.get("CORS_ALLOWED_ORIGINS", "")
    cors_origins = tuple(part.strip().rstrip("/") for part in cors_raw.split(",") if part.strip())
    if any(origin == "*" for origin in cors_origins):
        raise ConfigError("CORS_ALLOWED_ORIGINS must list explicit origins; '*' is not allowed")
    database_url = e.get(
        "DATABASE_URL",
        "postgresql+psycopg://trustlens:changeme@localhost:5432/trustlens",
    ).strip()
    if not database_url:
        raise ConfigError("DATABASE_URL must not be empty")
    redis_url = e.get("REDIS_URL", "redis://localhost:6379/0").strip() or "redis://localhost:6379/0"
    redis_queue_name = e.get("REDIS_QUEUE_NAME", "trustlens").strip() or "trustlens"
    worker_max_retries = _get_int(e, "WORKER_MAX_RETRIES", 2)
    if not 0 <= worker_max_retries <= 5:
        raise ConfigError("WORKER_MAX_RETRIES must be between 0 and 5")
    cache_pipeline_version = e.get("CACHE_PIPELINE_VERSION", "1").strip() or "1"
    cache_ttl = _get_int(e, "INVESTIGATION_CACHE_TTL_SECONDS", 604_800)
    if cache_ttl < 60:
        raise ConfigError("INVESTIGATION_CACHE_TTL_SECONDS must be at least 60")
    lock_ttl = _get_int(e, "INVESTIGATION_LOCK_TTL_SECONDS", 3_600)
    if lock_ttl < 30:
        raise ConfigError("INVESTIGATION_LOCK_TTL_SECONDS must be at least 30")
    submit_limit = _get_int(e, "INVESTIGATION_RATE_LIMIT_PER_MINUTE", 30)
    if not 0 <= submit_limit <= 600:
        raise ConfigError("INVESTIGATION_RATE_LIMIT_PER_MINUTE must be between 0 and 600")

    crossref_timeout = _get_float(e, "CROSSREF_TIMEOUT", 20.0)
    if not 1.0 <= crossref_timeout <= 120.0:
        raise ConfigError("CROSSREF_TIMEOUT must be between 1 and 120")
    crossref_max_results = _get_int(e, "CROSSREF_MAX_RESULTS", 20)
    if not 1 <= crossref_max_results <= 100:
        raise ConfigError("CROSSREF_MAX_RESULTS must be between 1 and 100")

    return Settings(
        llm_backend=backend,
        ollama_base_url=e.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/"),
        ollama_model=e.get("OLLAMA_MODEL", "qwen3:8b").strip() or "qwen3:8b",
        ollama_timeout_s=_get_float(e, "OLLAMA_TIMEOUT_S", 120.0),
        llm_temperature=_get_float(e, "LLM_TEMPERATURE", 0.0),
        llm_seed=_get_int(e, "LLM_SEED", 7),
        llm_num_predict=_get_int(e, "LLM_NUM_PREDICT", 400),
        llm_max_attempts=max_attempts,
        openalex_base_url=e.get("OPENALEX_BASE_URL", "https://api.openalex.org").strip().rstrip("/")
        or "https://api.openalex.org",
        openalex_api_key=e.get("OPENALEX_API_KEY", "").strip() or None,
        openalex_mailto=e.get("OPENALEX_MAILTO", "").strip() or None,
        openalex_timeout_s=_get_float(e, "OPENALEX_TIMEOUT_S", 20.0),
        crossref_base_url=e.get("CROSSREF_BASE_URL", "https://api.crossref.org").strip().rstrip("/")
        or "https://api.crossref.org",
        crossref_timeout_s=crossref_timeout,
        crossref_max_results=crossref_max_results,
        crossref_contact_email=e.get("CROSSREF_CONTACT_EMAIL", "").strip() or None,
        retrieval_per_query_limit=per_query,
        retrieval_max_queries=max_queries,
        web_search_provider=web_provider,
        searxng_base_url=e.get("SEARXNG_BASE_URL", "http://localhost:8080").strip().rstrip("/")
        or "http://localhost:8080",
        web_search_timeout_s=_get_float(e, "WEB_SEARCH_TIMEOUT_S", 20.0),
        web_search_results_per_query=web_per_query,
        web_search_max_queries=web_max_queries,
        source_expansion_max_depth=expansion_depth,
        source_expansion_max_parents=expansion_parents,
        link_discovery_timeout_s=_get_float(e, "LINK_DISCOVERY_TIMEOUT_S", 10.0),
        link_discovery_max_bytes=link_max_bytes,
        fetch_max_document_bytes=max_doc_bytes,
        fetch_connect_timeout_s=_get_float(e, "FETCH_CONNECT_TIMEOUT_S", 10.0),
        fetch_read_timeout_s=_get_float(e, "FETCH_READ_TIMEOUT_S", 30.0),
        fetch_max_redirects=max_redirects,
        fetch_contact=(e.get("FETCH_CONTACT") or e.get("OPENALEX_MAILTO") or "").strip() or None,
        blob_dir=e.get("BLOB_DIR", "data/blobs").strip() or "data/blobs",
        parse_timeout_s=parse_timeout,
        parse_in_subprocess=parse_subprocess_raw in ("true", "1", "yes", ""),
        video_max_bytes=video_max_bytes,
        video_max_duration_s=video_max_duration,
        video_max_keyframes=video_max_keyframes,
        video_probe_timeout_s=video_probe_timeout,
        video_frame_timeout_s=video_frame_timeout,
        api_host=api_host,
        api_port=api_port,
        cors_allowed_origins=cors_origins,
        api_max_upload_bytes=api_max_upload,
        database_url=database_url,
        redis_url=redis_url,
        redis_queue_name=redis_queue_name,
        worker_max_retries=worker_max_retries,
        cache_pipeline_version=cache_pipeline_version,
        investigation_cache_ttl_seconds=cache_ttl,
        investigation_lock_ttl_seconds=lock_ttl,
        investigation_rate_limit_per_minute=submit_limit,
    )
