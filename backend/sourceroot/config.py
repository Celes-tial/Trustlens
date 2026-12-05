"""Centralized runtime configuration for SourceRoot services.

Only the `services` layer reads settings. Pure modules (numbers.py, contracts.py)
never touch the environment. v1 supports exactly one LLM backend — local Ollama —
and no paid provider is ever selected implicitly. OPENAI_API_KEY is deliberately
not read; it may be empty or absent.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field


class ConfigError(RuntimeError):
    """Raised for invalid or unsupported configuration."""


SUPPORTED_LLM_BACKENDS: tuple[str, ...] = ("ollama",)
SUPPORTED_CLAIM_SEGMENTERS: tuple[str, ...] = ("llm", "deterministic")
# "none" disables general-web retrieval (scholarly-only); no paid provider exists.
SUPPORTED_WEB_SEARCH_PROVIDERS: tuple[str, ...] = ("searxng", "none")
# Speech transcription is local ("whisper_cpp" runs the whisper-cli binary). "none" disables it; no cloud provider is ever selected.
SUPPORTED_TRANSCRIPTION_PROVIDERS: tuple[str, ...] = ("faster_whisper", "whisper_cpp", "none")
# OCR is local too ("vision" asks the local Ollama vision model). "none" turns it off.
SUPPORTED_OCR_PROVIDERS: tuple[str, ...] = ("rapidocr", "vision", "none")
# Media authenticity (is this picture / voice AI-generated?) is a paid third-party service and is OFF unless
# MEDIA_AUTHENTICITY_ENABLED=true. The provider sees only the media bytes; the key is read from the environment only.
SUPPORTED_MEDIA_AUTHENTICITY_PROVIDERS: tuple[str, ...] = ("aiornot",)
SUPPORTED_WHISPER_DEVICES: tuple[str, ...] = ("auto", "cpu", "cuda")
SUPPORTED_WHISPER_COMPUTE_TYPES: tuple[str, ...] = (
    "auto", "int8", "int8_float16", "int8_float32", "float16", "float32", "int16",
)
# A size name ("small", "large-v3", "distil-small.en") or a local path; no shell metacharacters.
_WHISPER_MODEL_RE = re.compile(r"^[A-Za-z0-9_./:\\\- ]+$")
_LANGUAGE_RE = re.compile(r"^[a-z]{2,3}(-[a-z]{2,4})?$")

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
    # A claim with no number is matched to passages by shared words only. Off (default): those passages are
    # never labelled, so such a claim cannot be supported or contradicted. On: the model labels the top
    # `stance_text_passages` of them per source; independence and the verdict stay deterministic.
    stance_text_evidence: bool = False
    learn_from_failures: bool = False   # keep a local log of investigations that found nothing to check (see sourceroot/learning)
    stance_text_passages: int = 2
    # Most claims one investigation checks. Each claim costs about 15 s on a local 9B model.
    max_claims: int = 20
    # Which claim segmenter the worker builds: the sentence splitter, or the local model. The sentence
    # splitter stays the default: claim selection (Phase 4) is built and validated on it, and the model
    # segmenter costs ~24 s per case on the 9B. "llm" is opt-in.
    claim_segmenter: str = "deterministic"
    # Read the scope (group, place, period) of the claim and of each supporting/contradicting/contextual
    # passage, then compare them with plain code. One bounded extra call per such passage and one per claim.
    # The bare dataclass default is off so code that builds ``Settings`` by hand (and scripts exactly
    # one model reply per passage) keeps its call count; ``load_settings`` turns it on (LLM_SCOPE_ENABLED).
    llm_scope_enabled: bool = False
    # Adaptive evidence analysis (pipeline/adaptive.py): passages are ranked first, the strongest passage of
    # the strongest source goes to the model first, and more are sent only while the evidence is not yet
    # sufficient. Off by default for hand-built ``Settings`` (tests that script every model reply keep their
    # call count); ``load_settings`` turns it on (ADAPTIVE_ANALYSIS_ENABLED).
    adaptive_analysis_enabled: bool = False
    # Per-claim model-call budgets (raw requests, repair attempts included). Reaching one is recorded as
    # LLM_CALL_BUDGET_REACHED and the verdict stays conservative; nothing is truncated silently.
    llm_max_stance_calls_per_claim: int = 8
    llm_max_scope_calls_per_claim: int = 4
    # Passages of ONE source sent to the model while that source has produced no usable stance yet.
    adaptive_passages_per_source: int = 2
    # Scope is read by the model only when plain checks find a population/place/period difference to resolve.
    scope_conditional_enabled: bool = True
    semantic_localization_enabled: bool = False
    # Two-sided search: neutral / challenge queries (no figure from the claim) per provider. 0 turns them off.
    search_neutral_queries: int = 0
    # Shared PUBLIC artifact cache (search, fetch, parsed text, localization, stance, scope). Never holds a
    # user's investigation, a private upload or an identity. Off by default for hand-built ``Settings``.
    artifact_cache_enabled: bool = False
    artifact_cache_dir: str = "data/artifacts"
    # Backward tracing of the decisive sources (pipeline/trace_back.py). 1 = the depth-1 expansion only.
    provenance_trace_max_depth: int = 1
    provenance_trace_max_parents: int = 2
    # Media authenticity (sourceroot/authenticity). A separate, paid check on an image, a video or a voice; it
    # never changes a claim's verdict and its failure never fails an investigation. Off by default.
    media_authenticity_enabled: bool = False
    media_authenticity_provider: str = "aiornot"
    # The provider key. From the environment only. ``repr=False`` keeps it out of every repr, log line and
    # traceback that prints the settings; nothing else ever reads it except the provider's request header.
    aiornot_api_key: str | None = field(default=None, repr=False)
    media_authenticity_timeout_s: float = 120.0
    media_authenticity_cache_ttl_s: int = 604_800
    # Deepfake analysis is a separate, conditional, paid report: never automatic, and only for a confirmed face.
    media_deepfake_enabled: bool = False
    # A video up to this long is analyzed whole; a longer one is cut to ``window_s`` around the claim.
    media_authenticity_full_video_max_s: float = 30.0
    media_authenticity_window_s: float = 30.0
    # How long the provider circuit stays open after quota exhaustion, a rejected key or repeated failures.
    media_authenticity_circuit_cooldown_s: float = 600.0
    # Shared social URLs (sourceroot/social). A social post URL cannot be read like a web page: the platform
    # often refuses a server-side fetch. Recovery tries, in order, a safe public fetch, the platform's public
    # embed endpoint, then search through the router's web provider. No paid API, no login, no cookies.
    social_resolution_enabled: bool = True
    social_direct_fetch_enabled: bool = True
    social_oembed_enabled: bool = True
    social_search_recovery_enabled: bool = True
    social_media_enabled: bool = True
    # How long a recovered public post is reused. Posts are edited and deleted, so nothing is permanent.
    social_cache_ttl_s: int = 21_600
    social_recovery_max_queries: int = 6
    # Security and scam intelligence (sourceroot/security): is it dangerous to INTERACT with this content? Offline and
    # deterministic by default; separate from claim verification and media authenticity. No paid reputation service.
    security_enabled: bool = True
    security_qr_enabled: bool = True
    security_qr_max_codes: int = 8
    security_qr_timeout_s: float = 15.0
    # Keyframes of a video scanned for QR codes (evenly spaced), when a QR decoder is configured.
    security_qr_max_frames: int = 4
    security_evidence_search_enabled: bool = True
    security_evidence_max_queries: int = 3
    security_cache_ttl_s: int = 21_600
    # The risk policy (sourceroot/security/aggregate.py): how many independent signal categories raise the level.
    security_high_min_strong_categories: int = 2
    security_medium_min_moderate_categories: int = 2
    security_max_image_pixels: int = 25_000_000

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
    # On-screen text. Up to `video_ocr_max_frames` frames are sampled evenly (no closer together than
    # `video_ocr_min_interval_s`), a frame that looks like the one before it is not read again, and the
    # whole job has a time budget. Never every frame.
    video_ocr_max_frames: int = 12
    video_ocr_min_interval_s: float = 1.0
    video_ocr_time_budget_s: float = 120.0     # OCR stops reading new frames after this long
    video_ocr_skip_unchanged: bool = True

    # Local OCR (inputs/ocr_engine.py). RapidOCR (PP-OCR models on onnxruntime), in its own process. It
    # runs in `ocr_python` (default: `whisper_python`); a missing library is OCR_UNAVAILABLE, never a
    # download. "none" turns OCR off.
    ocr_provider: str = "rapidocr"
    ocr_python: str | None = None
    ocr_timeout_s: float = 90.0
    ocr_queue_max: int = 8
    ocr_max_side_len: int = 1280               # frames and images are read at no more than this long side
    ocr_cpu_threads: int = 4
    ocr_min_text_score: float = 0.3            # the engine drops lines below this; the guard judges the rest
    # OCR reliability guard (inputs/ocr_text.py). Text under these is kept in the trace, not investigated.
    ocr_min_confidence: float = 0.6            # mean line confidence of an on-screen text
    ocr_min_number_confidence: float = 0.8     # lowest word confidence a numeric claim may rest on
    ocr_merge_similarity: float = 0.85         # two readings this alike are the same caption
    # Speech/screen fusion (pipeline/media_fusion.py): how far apart in time two statements may be.
    media_fusion_max_gap_s: float = 6.0

    # Speech transcription (inputs/transcription.py). Local faster-whisper only: there is no cloud
    # provider and no implicit model download. "none" turns speech transcription off, in which case a
    # video with audio reports TRANSCRIPTION_UNAVAILABLE instead of pretending it was understood.
    transcription_provider: str = "faster_whisper"
    whisper_model: str = "small"               # a size name or a local model directory
    whisper_device: str = "auto"               # auto | cpu | cuda
    whisper_compute_type: str = "auto"         # auto = float16 on cuda, int8 on cpu
    whisper_model_dir: str | None = None       # where models are cached (default: the HF cache)
    whisper_python: str | None = None          # interpreter that has faster-whisper (own process)
    whisper_cpu_threads: int = 4
    whisper_timeout_s: float = 300.0
    # whisper.cpp (transcription_provider="whisper_cpp"): path to the ggml model file; the binary is `whisper-cli`.
    whisper_model_path: str = "~/.cache/whisper-cpp/ggml-small.en.bin"
    whisper_beam_size: int = 5
    whisper_language: str | None = None        # None = detect; "en" forces English
    whisper_allow_download: bool = False       # False: a missing model is a typed failure, never a download
    whisper_prewarm: bool = False              # load the model when the worker starts, not on the first video
    whisper_queue_max: int = 8                 # transcriptions that may wait for the (single) process
    # ASR reliability guard. A segment under these is kept in the trace but not investigated.
    asr_min_confidence: float = 0.5            # mean word probability of a segment
    asr_min_number_confidence: float = 0.6     # lowest number-word probability a numeric claim may rest on
    asr_noise_no_speech_prob: float = 0.6      # Whisper's own "this is not speech" cut-off
    asr_min_language_probability: float = 0.5  # below this the detected language is a guess
    # Languages the claim pipeline can read reliably. A transcript in another language is kept and
    # labelled, but it is not turned into claims.
    transcript_claim_languages: tuple[str, ...] = ("en",)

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
    # "2": results written before capability-aware caching must not be reused.
    # "3": results written before the evidence-quality guardrail (boilerplate passages could be
    #      selected as evidence) must not be reused.
    # "4": results written before automatic main-claim discovery (a no-question long input used
    #      to investigate every sentence, now one claim) must not be reused.
    # "8": Phase 5. Stance results now carry scope changes, verified quotes and metrics, and the
    #      verdict can depend on them, so earlier cached verdicts/reports must not be reused. Raw
    #      acquisition caches (search results, fetched pages, parsed passages) are keyed separately
    #      and are not invalidated by this.
    # "9": adaptive evidence analysis (best-first stance with early stop, conditional scope, call budgets,
    #      two-sided search, a semantic path for claims without a number). A verdict may now rest on fewer
    #      analysed passages, so results cached under "8" must not be reused.
    # "13": stance prompt v2, segmenter v2.1, period/projection scope check, answer summary (merged with "9" below)
    cache_pipeline_version: str = "13"
    # Retrieval concurrency. All three are bounds, not targets; 1 means strictly sequential.
    # Providers (OpenAlex, Crossref, SearXNG) searched at the same time.
    search_provider_concurrency: int = 3
    # Queries in flight per scholarly provider (SearXNG is always one at a time).
    search_query_concurrency: int = 2
    # Different sources fetched and parsed at the same time (URL fallbacks inside one source stay in order).
    source_fetch_concurrency: int = 3
    # Progressive retrieval: more queries, the general web and extra provenance parents are used only
    # when what was already found is not strong. False restores "always run everything".
    search_adaptive: bool = True
    investigation_cache_ttl_seconds: int = 604_800
    investigation_lock_ttl_seconds: int = 3_600
    investigation_rate_limit_per_minute: int = 30
    # Most claims a question-guided investigation will send to search. Applied after the whole
    # document has been scanned, gated, deduplicated and ranked, never to "the first N".
    question_guided_max_claims: int = 3
    # Score floor: a ranked claim is searched only if it reaches max(min_score, min_relative_score *
    # the best claim's score). "Up to N strong claims", not "always N".
    question_guided_min_score: float = 0.35
    question_guided_min_relative_score: float = 0.50
    # No question: the one strongest claim of the content is investigated, and only if its
    # main-claim salience reaches this floor. Below it nothing is searched.
    auto_main_claim_min_score: float = 0.25
    # How many claims that discovery may keep. One is the product behavior; the setting exists so
    # a deployment can widen it without a code change.
    auto_main_claim_max_claims: int = 1
    # Wall-clock budget for one investigation inside the worker. RQ's hard
    # timeout is this plus a grace period; a RUNNING row with no write for
    # longer than both is considered abandoned.
    investigation_timeout_seconds: int = 1_800

    # Authentication (api/auth.py). Supabase Auth issues the tokens; this API only verifies them.
    # Nothing here weakens auth: with no SUPABASE_URL every protected route answers 503
    # "authentication unavailable". There is no "auth off" setting.
    supabase_url: str | None = None
    supabase_jwt_secret: str | None = None     # legacy HS256 projects only; server-side secret
    supabase_jwt_audience: str = "authenticated"

    # Investigation assistant (sourceroot/chat). It only routes messages to the existing investigation system and
    # explains stored results; it has no general-answer mode. ``chat_ollama_model`` lets the router/explainer use a
    # different (usually smaller) local model than the pipeline; None means the pipeline's OLLAMA_MODEL.
    chat_enabled: bool = True
    chat_ollama_model: str | None = None
    chat_rate_limit_per_minute: int = 30          # messages per user per minute; 0 = off
    chat_create_limit_per_minute: int = 5         # investigations a user can start from chat per minute; 0 = off
    chat_history_max_results: int = 5             # cards shown for one history search (hard maximum 10)
    # The longest the model may take to phrase an explanation. The stored-facts text is instant and always correct, so a slow
    # model should not hold the person up: after this long the stored text is shown. (Routing keeps OLLAMA_TIMEOUT_S: the first
    # call after the model was unloaded can take a minute to load it.)
    chat_explain_timeout_s: float = 60.0
    # After two explanation calls in a row fail or time out, the model is not asked again for this long (the stored text is
    # shown at once), then one call is tried again. 0 turns the pause off.
    chat_explain_cooldown_s: float = 300.0

    @property
    def job_timeout_seconds(self) -> int:
        """RQ hard backstop. The cooperative deadline fires first."""
        return self.investigation_timeout_seconds + 60

    @property
    def stale_after_seconds(self) -> int:
        """No heartbeat for this long means the worker is gone, not slow."""
        return self.investigation_timeout_seconds + 360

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

    segmenter = e.get("CLAIM_SEGMENTER", "deterministic").strip().lower() or "deterministic"
    if segmenter not in SUPPORTED_CLAIM_SEGMENTERS:
        raise ConfigError(
            f"CLAIM_SEGMENTER={segmenter!r} is not supported. Use one of: {', '.join(SUPPORTED_CLAIM_SEGMENTERS)}"
        )

    scope_raw = e.get("LLM_SCOPE_ENABLED", "true").strip().lower()
    if scope_raw not in ("true", "false"):
        raise ConfigError("LLM_SCOPE_ENABLED must be true or false")

    def _flag(name: str, default: str) -> bool:
        raw = e.get(name, default).strip().lower()
        if raw not in ("true", "false", "1", "0", "yes", "no"):
            raise ConfigError(f"{name} must be true or false")
        return raw in ("true", "1", "yes")

    adaptive_analysis = _flag("ADAPTIVE_ANALYSIS_ENABLED", "true")
    scope_conditional = _flag("LLM_SCOPE_CONDITIONAL", "true")
    semantic_localization = _flag("SEMANTIC_LOCALIZATION_ENABLED", "true")
    artifact_cache = _flag("ARTIFACT_CACHE_ENABLED", "true")
    max_stance_calls = _get_int(e, "LLM_MAX_STANCE_CALLS_PER_CLAIM", 8)
    if not 1 <= max_stance_calls <= 60:
        raise ConfigError("LLM_MAX_STANCE_CALLS_PER_CLAIM must be between 1 and 60")
    max_scope_calls = _get_int(e, "LLM_MAX_SCOPE_CALLS_PER_CLAIM", 4)
    if not 0 <= max_scope_calls <= 60:
        raise ConfigError("LLM_MAX_SCOPE_CALLS_PER_CLAIM must be between 0 and 60")
    passages_per_source = _get_int(e, "ADAPTIVE_PASSAGES_PER_SOURCE", 2)
    if not 1 <= passages_per_source <= 5:
        raise ConfigError("ADAPTIVE_PASSAGES_PER_SOURCE must be between 1 and 5")
    neutral_queries = _get_int(e, "SEARCH_NEUTRAL_QUERIES", 1)
    if not 0 <= neutral_queries <= 3:
        raise ConfigError("SEARCH_NEUTRAL_QUERIES must be between 0 and 3")
    trace_depth = _get_int(e, "PROVENANCE_TRACE_MAX_DEPTH", 3)
    if not 1 <= trace_depth <= 5:
        raise ConfigError("PROVENANCE_TRACE_MAX_DEPTH must be between 1 and 5")
    trace_parents = _get_int(e, "PROVENANCE_TRACE_MAX_PARENTS", 2)
    if not 1 <= trace_parents <= 3:
        raise ConfigError("PROVENANCE_TRACE_MAX_PARENTS must be between 1 and 3")

    authenticity_enabled = _flag("MEDIA_AUTHENTICITY_ENABLED", "false")
    authenticity_provider = e.get("MEDIA_AUTHENTICITY_PROVIDER", "aiornot").strip().lower() or "aiornot"
    if authenticity_provider not in SUPPORTED_MEDIA_AUTHENTICITY_PROVIDERS:
        raise ConfigError(
            f"MEDIA_AUTHENTICITY_PROVIDER={authenticity_provider!r} is not supported. "
            f"Use one of: {', '.join(SUPPORTED_MEDIA_AUTHENTICITY_PROVIDERS)}"
        )
    authenticity_timeout = _get_float(e, "MEDIA_AUTHENTICITY_TIMEOUT_S", 120.0)
    if not 5.0 <= authenticity_timeout <= 300.0:
        raise ConfigError("MEDIA_AUTHENTICITY_TIMEOUT_S must be between 5 and 300")
    authenticity_ttl = _get_int(e, "MEDIA_AUTHENTICITY_CACHE_TTL_S", 604_800)
    if not 0 <= authenticity_ttl <= 31_536_000:
        raise ConfigError("MEDIA_AUTHENTICITY_CACHE_TTL_S must be between 0 (no caching) and 31536000")
    deepfake_enabled = _flag("MEDIA_DEEPFAKE_ENABLED", "false")
    authenticity_full_max = _get_float(e, "MEDIA_AUTHENTICITY_FULL_VIDEO_MAX_S", 30.0)
    if not 1.0 <= authenticity_full_max <= 300.0:
        raise ConfigError("MEDIA_AUTHENTICITY_FULL_VIDEO_MAX_S must be between 1 and 300")
    authenticity_window = _get_float(e, "MEDIA_AUTHENTICITY_WINDOW_S", 30.0)
    if not 1.0 <= authenticity_window <= 300.0:
        raise ConfigError("MEDIA_AUTHENTICITY_WINDOW_S must be between 1 and 300")
    authenticity_cooldown = _get_float(e, "MEDIA_AUTHENTICITY_CIRCUIT_COOLDOWN_S", 600.0)
    if not 0.0 <= authenticity_cooldown <= 86_400.0:
        raise ConfigError("MEDIA_AUTHENTICITY_CIRCUIT_COOLDOWN_S must be between 0 and 86400")
    social_ttl = _get_int(e, "SOCIAL_CACHE_TTL_S", 21_600)
    if not 0 <= social_ttl <= 604_800:
        raise ConfigError("SOCIAL_CACHE_TTL_S must be between 0 (no caching) and 604800 (7 days)")
    social_max_queries = _get_int(e, "SOCIAL_RECOVERY_MAX_QUERIES", 6)
    if not 1 <= social_max_queries <= 10:
        raise ConfigError("SOCIAL_RECOVERY_MAX_QUERIES must be between 1 and 10")
    security_qr_codes = _get_int(e, "SECURITY_QR_MAX_CODES", 8)
    if not 1 <= security_qr_codes <= 32:
        raise ConfigError("SECURITY_QR_MAX_CODES must be between 1 and 32")
    security_qr_frames = _get_int(e, "SECURITY_QR_MAX_FRAMES", 4)
    if not 1 <= security_qr_frames <= 12:
        raise ConfigError("SECURITY_QR_MAX_FRAMES must be between 1 and 12")
    security_qr_timeout = _get_float(e, "SECURITY_QR_TIMEOUT_S", 15.0)
    if not 1.0 <= security_qr_timeout <= 120.0:
        raise ConfigError("SECURITY_QR_TIMEOUT_S must be between 1 and 120")
    security_queries = _get_int(e, "SECURITY_EVIDENCE_MAX_QUERIES", 3)
    if not 1 <= security_queries <= 5:
        raise ConfigError("SECURITY_EVIDENCE_MAX_QUERIES must be between 1 and 5")
    security_ttl = _get_int(e, "SECURITY_CACHE_TTL_S", 21_600)
    if not 0 <= security_ttl <= 604_800:
        raise ConfigError("SECURITY_CACHE_TTL_S must be between 0 (no caching) and 604800 (7 days)")
    security_high = _get_int(e, "SECURITY_HIGH_MIN_STRONG_CATEGORIES", 2)
    if not 1 <= security_high <= 5:
        raise ConfigError("SECURITY_HIGH_MIN_STRONG_CATEGORIES must be between 1 and 5")
    security_medium = _get_int(e, "SECURITY_MEDIUM_MIN_MODERATE_CATEGORIES", 2)
    if not 1 <= security_medium <= 5:
        raise ConfigError("SECURITY_MEDIUM_MIN_MODERATE_CATEGORIES must be between 1 and 5")
    security_pixels = _get_int(e, "SECURITY_MAX_IMAGE_PIXELS", 25_000_000)
    if not 1_000_000 <= security_pixels <= 100_000_000:
        raise ConfigError("SECURITY_MAX_IMAGE_PIXELS must be between 1000000 and 100000000")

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
    video_ocr_max_frames = _get_int(e, "VIDEO_OCR_MAX_FRAMES", 12)
    if not 1 <= video_ocr_max_frames <= 32:
        raise ConfigError("VIDEO_OCR_MAX_FRAMES must be between 1 and 32")
    video_ocr_interval = _get_float(e, "VIDEO_OCR_MIN_INTERVAL_S", 1.0)
    if not 0.1 <= video_ocr_interval <= 60.0:
        raise ConfigError("VIDEO_OCR_MIN_INTERVAL_S must be between 0.1 and 60")
    video_ocr_budget = _get_float(e, "VIDEO_OCR_TIME_BUDGET_S", 120.0)
    if not 5.0 <= video_ocr_budget <= 1800.0:
        raise ConfigError("VIDEO_OCR_TIME_BUDGET_S must be between 5 and 1800")
    video_ocr_skip_raw = e.get("VIDEO_OCR_SKIP_UNCHANGED", "true").strip().lower()
    if video_ocr_skip_raw not in ("true", "false", "1", "0", "yes", "no", ""):
        raise ConfigError("VIDEO_OCR_SKIP_UNCHANGED must be true or false")
    learn_raw = e.get("LEARN_FROM_FAILURES", "false").strip().lower()
    if learn_raw not in ("true", "false", "1", "0", "yes", "no"):
        raise ConfigError("LEARN_FROM_FAILURES must be true or false")
    text_evidence_raw = e.get("STANCE_TEXT_EVIDENCE", "false").strip().lower()
    if text_evidence_raw not in ("true", "false", "1", "0", "yes", "no", ""):
        raise ConfigError("STANCE_TEXT_EVIDENCE must be true or false")
    text_passages = _get_int(e, "STANCE_TEXT_PASSAGES", 2)
    if not 1 <= text_passages <= 5:
        raise ConfigError("STANCE_TEXT_PASSAGES must be between 1 and 5")

    ocr_provider = e.get("OCR_PROVIDER", "rapidocr").strip().lower() or "rapidocr"
    if ocr_provider not in SUPPORTED_OCR_PROVIDERS:
        raise ConfigError(
            f"OCR_PROVIDER={ocr_provider!r} is not supported. Supported: {', '.join(SUPPORTED_OCR_PROVIDERS)}. "
            "SourceRoot does not fall back to a cloud OCR service."
        )
    ocr_timeout = _get_float(e, "OCR_TIMEOUT_S", 90.0)
    if not 5.0 <= ocr_timeout <= 1800.0:
        raise ConfigError("OCR_TIMEOUT_S must be between 5 and 1800")
    ocr_queue_max = _get_int(e, "OCR_QUEUE_MAX", 8)
    if not 1 <= ocr_queue_max <= 64:
        raise ConfigError("OCR_QUEUE_MAX must be between 1 and 64")
    ocr_side = _get_int(e, "OCR_MAX_SIDE_LEN", 1280)
    if not 320 <= ocr_side <= 4096:
        raise ConfigError("OCR_MAX_SIDE_LEN must be between 320 and 4096")
    ocr_threads = _get_int(e, "OCR_CPU_THREADS", 4)
    if not 1 <= ocr_threads <= 32:
        raise ConfigError("OCR_CPU_THREADS must be between 1 and 32")
    ocr_values = {}
    for env_name, default in (
        ("OCR_MIN_TEXT_SCORE", 0.3), ("OCR_MIN_CONFIDENCE", 0.6),
        ("OCR_MIN_NUMBER_CONFIDENCE", 0.8), ("OCR_MERGE_SIMILARITY", 0.85),
    ):
        value = _get_float(e, env_name, default)
        if not 0.0 <= value <= 1.0:
            raise ConfigError(f"{env_name} must be between 0 and 1")
        ocr_values[env_name] = value
    media_fusion_gap = _get_float(e, "MEDIA_FUSION_MAX_GAP_S", 6.0)
    if not 0.0 <= media_fusion_gap <= 120.0:
        raise ConfigError("MEDIA_FUSION_MAX_GAP_S must be between 0 and 120")
    video_probe_timeout = _get_float(e, "VIDEO_PROBE_TIMEOUT_S", 15.0)
    video_frame_timeout = _get_float(e, "VIDEO_FRAME_TIMEOUT_S", 20.0)
    if not 1.0 <= video_probe_timeout <= 120.0:
        raise ConfigError("VIDEO_PROBE_TIMEOUT_S must be between 1 and 120")
    if not 1.0 <= video_frame_timeout <= 120.0:
        raise ConfigError("VIDEO_FRAME_TIMEOUT_S must be between 1 and 120")

    transcription_provider = e.get("TRANSCRIPTION_PROVIDER", "faster_whisper").strip().lower() or "faster_whisper"
    if transcription_provider not in SUPPORTED_TRANSCRIPTION_PROVIDERS:
        raise ConfigError(
            f"TRANSCRIPTION_PROVIDER={transcription_provider!r} is not supported. "
            f"Supported: {', '.join(SUPPORTED_TRANSCRIPTION_PROVIDERS)}. "
            "SourceRoot does not fall back to a cloud transcription service."
        )
    whisper_model = e.get("WHISPER_MODEL", "small").strip() or "small"
    if len(whisper_model) > 260 or not _WHISPER_MODEL_RE.match(whisper_model):
        raise ConfigError("WHISPER_MODEL must be a model size name (for example 'small') or a local directory")
    whisper_device = e.get("WHISPER_DEVICE", "auto").strip().lower() or "auto"
    if whisper_device not in SUPPORTED_WHISPER_DEVICES:
        raise ConfigError(f"WHISPER_DEVICE must be one of: {', '.join(SUPPORTED_WHISPER_DEVICES)}")
    whisper_compute = e.get("WHISPER_COMPUTE_TYPE", "auto").strip().lower() or "auto"
    if whisper_compute not in SUPPORTED_WHISPER_COMPUTE_TYPES:
        raise ConfigError(f"WHISPER_COMPUTE_TYPE must be one of: {', '.join(SUPPORTED_WHISPER_COMPUTE_TYPES)}")
    whisper_threads = _get_int(e, "WHISPER_CPU_THREADS", 4)
    if not 1 <= whisper_threads <= 32:
        raise ConfigError("WHISPER_CPU_THREADS must be between 1 and 32")
    whisper_model_path = e.get("WHISPER_MODEL_PATH", "").strip() or "~/.cache/whisper-cpp/ggml-small.en.bin"
    whisper_timeout = _get_float(e, "WHISPER_TIMEOUT_S", 300.0)
    if not 10.0 <= whisper_timeout <= 3600.0:
        raise ConfigError("WHISPER_TIMEOUT_S must be between 10 and 3600")
    whisper_beam = _get_int(e, "WHISPER_BEAM_SIZE", 5)
    if not 1 <= whisper_beam <= 10:
        raise ConfigError("WHISPER_BEAM_SIZE must be between 1 and 10")
    whisper_language = e.get("WHISPER_LANGUAGE", "").strip().lower() or None
    if whisper_language is not None and not _LANGUAGE_RE.match(whisper_language):
        raise ConfigError("WHISPER_LANGUAGE must be a language code such as 'en' (or empty to detect)")
    whisper_download_raw = e.get("WHISPER_ALLOW_DOWNLOAD", "false").strip().lower()
    if whisper_download_raw not in ("true", "false", "1", "0", "yes", "no", ""):
        raise ConfigError("WHISPER_ALLOW_DOWNLOAD must be true or false")
    whisper_prewarm_raw = e.get("WHISPER_PREWARM", "false").strip().lower()
    if whisper_prewarm_raw not in ("true", "false", "1", "0", "yes", "no", ""):
        raise ConfigError("WHISPER_PREWARM must be true or false")
    whisper_queue_max = _get_int(e, "WHISPER_QUEUE_MAX", 8)
    if not 1 <= whisper_queue_max <= 64:
        raise ConfigError("WHISPER_QUEUE_MAX must be between 1 and 64")
    asr_values = {}
    for env_name, default in (
        ("ASR_MIN_CONFIDENCE", 0.5), ("ASR_MIN_NUMBER_CONFIDENCE", 0.6),
        ("ASR_NOISE_NO_SPEECH_PROB", 0.6), ("ASR_MIN_LANGUAGE_PROBABILITY", 0.5),
    ):
        value = _get_float(e, env_name, default)
        if not 0.0 <= value <= 1.0:
            raise ConfigError(f"{env_name} must be between 0 and 1")
        asr_values[env_name] = value
    claim_languages = tuple(
        part.strip().lower() for part in e.get("TRANSCRIPT_CLAIM_LANGUAGES", "en").split(",") if part.strip()
    ) or ("en",)
    if not all(_LANGUAGE_RE.match(code) for code in claim_languages):
        raise ConfigError("TRANSCRIPT_CLAIM_LANGUAGES must be a comma-separated list of language codes")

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
    cache_pipeline_version = e.get("CACHE_PIPELINE_VERSION", "13").strip() or "13"
    investigation_timeout = _get_int(e, "INVESTIGATION_TIMEOUT_SECONDS", 1_800)
    if not 120 <= investigation_timeout <= 14_400:
        raise ConfigError("INVESTIGATION_TIMEOUT_SECONDS must be between 120 and 14400")
    question_max_claims = _get_int(e, "QUESTION_GUIDED_MAX_CLAIMS", 3)
    if not 1 <= question_max_claims <= 5:
        raise ConfigError("QUESTION_GUIDED_MAX_CLAIMS must be between 1 and 5")
    question_min_score = _get_float(e, "QUESTION_GUIDED_MIN_SCORE", 0.35)
    if not 0.0 <= question_min_score <= 1.0:
        raise ConfigError("QUESTION_GUIDED_MIN_SCORE must be between 0 and 1")
    question_min_relative = _get_float(e, "QUESTION_GUIDED_MIN_RELATIVE_SCORE", 0.50)
    if not 0.0 <= question_min_relative <= 1.0:
        raise ConfigError("QUESTION_GUIDED_MIN_RELATIVE_SCORE must be between 0 and 1")
    auto_min_score = _get_float(e, "AUTO_MAIN_CLAIM_MIN_SCORE", 0.25)
    if not 0.0 <= auto_min_score <= 1.0:
        raise ConfigError("AUTO_MAIN_CLAIM_MIN_SCORE must be between 0 and 1")
    auto_max_claims = _get_int(e, "AUTO_MAIN_CLAIM_MAX_CLAIMS", 1)
    if not 1 <= auto_max_claims <= 3:
        raise ConfigError("AUTO_MAIN_CLAIM_MAX_CLAIMS must be between 1 and 3")
    cache_ttl = _get_int(e, "INVESTIGATION_CACHE_TTL_SECONDS", 604_800)
    if cache_ttl < 60:
        raise ConfigError("INVESTIGATION_CACHE_TTL_SECONDS must be at least 60")
    lock_ttl = _get_int(e, "INVESTIGATION_LOCK_TTL_SECONDS", 3_600)
    if lock_ttl < 30:
        raise ConfigError("INVESTIGATION_LOCK_TTL_SECONDS must be at least 30")
    submit_limit = _get_int(e, "INVESTIGATION_RATE_LIMIT_PER_MINUTE", 30)
    if not 0 <= submit_limit <= 600:
        raise ConfigError("INVESTIGATION_RATE_LIMIT_PER_MINUTE must be between 0 and 600")
    provider_concurrency = _get_int(e, "SEARCH_PROVIDER_CONCURRENCY", 3)
    if not 1 <= provider_concurrency <= 6:
        raise ConfigError("SEARCH_PROVIDER_CONCURRENCY must be between 1 and 6")
    query_concurrency = _get_int(e, "SEARCH_QUERY_CONCURRENCY", 2)
    if not 1 <= query_concurrency <= 4:
        raise ConfigError("SEARCH_QUERY_CONCURRENCY must be between 1 and 4")
    fetch_concurrency = _get_int(e, "SOURCE_FETCH_CONCURRENCY", 3)
    if not 1 <= fetch_concurrency <= 4:
        raise ConfigError("SOURCE_FETCH_CONCURRENCY must be between 1 and 4")
    adaptive_raw = e.get("SEARCH_ADAPTIVE", "true").strip().lower()
    if adaptive_raw not in ("true", "false", "1", "0", "yes", "no", ""):
        raise ConfigError("SEARCH_ADAPTIVE must be true or false")

    supabase_url = e.get("SUPABASE_URL", "").strip().rstrip("/") or None
    if supabase_url is not None and not supabase_url.lower().startswith(("https://", "http://")):
        raise ConfigError("SUPABASE_URL must start with https:// (or http:// for a local Supabase)")
    supabase_audience = e.get("SUPABASE_JWT_AUDIENCE", "").strip() or "authenticated"
    chat_rate = _get_int(e, "CHAT_RATE_LIMIT_PER_MINUTE", 30)
    if not 0 <= chat_rate <= 600:
        raise ConfigError("CHAT_RATE_LIMIT_PER_MINUTE must be between 0 and 600")
    chat_create_rate = _get_int(e, "CHAT_CREATE_LIMIT_PER_MINUTE", 5)
    if not 0 <= chat_create_rate <= 60:
        raise ConfigError("CHAT_CREATE_LIMIT_PER_MINUTE must be between 0 and 60")
    chat_history = _get_int(e, "CHAT_HISTORY_MAX_RESULTS", 5)
    chat_explain_timeout = _get_float(e, "CHAT_EXPLAIN_TIMEOUT_S", 60.0)
    if not 5.0 <= chat_explain_timeout <= 300.0:
        raise ConfigError("CHAT_EXPLAIN_TIMEOUT_S must be between 5 and 300")
    chat_explain_cooldown = _get_float(e, "CHAT_EXPLAIN_COOLDOWN_S", 300.0)
    if not 0.0 <= chat_explain_cooldown <= 3600.0:
        raise ConfigError("CHAT_EXPLAIN_COOLDOWN_S must be between 0 and 3600")
    if not 1 <= chat_history <= 10:
        raise ConfigError("CHAT_HISTORY_MAX_RESULTS must be between 1 and 10")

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
        stance_text_evidence=text_evidence_raw in ("true", "1", "yes"),
        learn_from_failures=learn_raw in ("true", "1", "yes"),
        stance_text_passages=text_passages,
        max_claims=_get_int(e, "MAX_CLAIMS", 20),
        claim_segmenter=segmenter,
        llm_scope_enabled=scope_raw == "true",
        adaptive_analysis_enabled=adaptive_analysis,
        llm_max_stance_calls_per_claim=max_stance_calls,
        llm_max_scope_calls_per_claim=max_scope_calls,
        adaptive_passages_per_source=passages_per_source,
        scope_conditional_enabled=scope_conditional,
        semantic_localization_enabled=semantic_localization,
        search_neutral_queries=neutral_queries,
        artifact_cache_enabled=artifact_cache,
        artifact_cache_dir=e.get("ARTIFACT_CACHE_DIR", "data/artifacts").strip() or "data/artifacts",
        provenance_trace_max_depth=trace_depth,
        provenance_trace_max_parents=trace_parents,
        media_authenticity_enabled=authenticity_enabled,
        media_authenticity_provider=authenticity_provider,
        aiornot_api_key=e.get("AIORNOT_API_KEY", "").strip() or None,
        media_authenticity_timeout_s=authenticity_timeout,
        media_authenticity_cache_ttl_s=authenticity_ttl,
        media_deepfake_enabled=deepfake_enabled,
        media_authenticity_full_video_max_s=authenticity_full_max,
        media_authenticity_window_s=authenticity_window,
        media_authenticity_circuit_cooldown_s=authenticity_cooldown,
        social_resolution_enabled=_flag("SOCIAL_RESOLUTION_ENABLED", "true"),
        social_direct_fetch_enabled=_flag("SOCIAL_DIRECT_FETCH_ENABLED", "true"),
        social_oembed_enabled=_flag("SOCIAL_OEMBED_ENABLED", "true"),
        social_search_recovery_enabled=_flag("SOCIAL_SEARCH_RECOVERY_ENABLED", "true"),
        social_media_enabled=_flag("SOCIAL_MEDIA_ENABLED", "true"),
        social_cache_ttl_s=social_ttl,
        social_recovery_max_queries=social_max_queries,
        security_enabled=_flag("SECURITY_ENABLED", "true"),
        security_qr_enabled=_flag("SECURITY_QR_ENABLED", "true"),
        security_qr_max_codes=security_qr_codes,
        security_qr_timeout_s=security_qr_timeout,
        security_qr_max_frames=security_qr_frames,
        security_evidence_search_enabled=_flag("SECURITY_EVIDENCE_SEARCH_ENABLED", "true"),
        security_evidence_max_queries=security_queries,
        security_cache_ttl_s=security_ttl,
        security_high_min_strong_categories=security_high,
        security_medium_min_moderate_categories=security_medium,
        security_max_image_pixels=security_pixels,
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
        video_ocr_max_frames=video_ocr_max_frames,
        video_ocr_min_interval_s=video_ocr_interval,
        video_ocr_time_budget_s=video_ocr_budget,
        video_ocr_skip_unchanged=video_ocr_skip_raw in ("true", "1", "yes", ""),
        ocr_provider=ocr_provider,
        ocr_python=e.get("OCR_PYTHON", "").strip() or None,
        ocr_timeout_s=ocr_timeout,
        ocr_queue_max=ocr_queue_max,
        ocr_max_side_len=ocr_side,
        ocr_cpu_threads=ocr_threads,
        ocr_min_text_score=ocr_values["OCR_MIN_TEXT_SCORE"],
        ocr_min_confidence=ocr_values["OCR_MIN_CONFIDENCE"],
        ocr_min_number_confidence=ocr_values["OCR_MIN_NUMBER_CONFIDENCE"],
        ocr_merge_similarity=ocr_values["OCR_MERGE_SIMILARITY"],
        media_fusion_max_gap_s=media_fusion_gap,
        transcription_provider=transcription_provider,
        whisper_model=whisper_model,
        whisper_device=whisper_device,
        whisper_compute_type=whisper_compute,
        whisper_model_dir=e.get("WHISPER_MODEL_DIR", "").strip() or None,
        whisper_python=e.get("WHISPER_PYTHON", "").strip() or None,
        whisper_cpu_threads=whisper_threads,
        whisper_timeout_s=whisper_timeout,
        whisper_model_path=whisper_model_path,
        whisper_beam_size=whisper_beam,
        whisper_language=whisper_language,
        whisper_allow_download=whisper_download_raw in ("true", "1", "yes"),
        whisper_prewarm=whisper_prewarm_raw in ("true", "1", "yes"),
        whisper_queue_max=whisper_queue_max,
        asr_min_confidence=asr_values["ASR_MIN_CONFIDENCE"],
        asr_min_number_confidence=asr_values["ASR_MIN_NUMBER_CONFIDENCE"],
        asr_noise_no_speech_prob=asr_values["ASR_NOISE_NO_SPEECH_PROB"],
        asr_min_language_probability=asr_values["ASR_MIN_LANGUAGE_PROBABILITY"],
        transcript_claim_languages=claim_languages,
        api_host=api_host,
        api_port=api_port,
        cors_allowed_origins=cors_origins,
        api_max_upload_bytes=api_max_upload,
        database_url=database_url,
        redis_url=redis_url,
        redis_queue_name=redis_queue_name,
        worker_max_retries=worker_max_retries,
        cache_pipeline_version=cache_pipeline_version,
        search_provider_concurrency=provider_concurrency,
        search_query_concurrency=query_concurrency,
        source_fetch_concurrency=fetch_concurrency,
        search_adaptive=adaptive_raw in ("true", "1", "yes", ""),
        investigation_cache_ttl_seconds=cache_ttl,
        investigation_lock_ttl_seconds=lock_ttl,
        investigation_rate_limit_per_minute=submit_limit,
        question_guided_max_claims=question_max_claims,
        question_guided_min_score=question_min_score,
        question_guided_min_relative_score=question_min_relative,
        auto_main_claim_min_score=auto_min_score,
        auto_main_claim_max_claims=auto_max_claims,
        investigation_timeout_seconds=investigation_timeout,
        supabase_url=supabase_url,
        supabase_jwt_secret=e.get("SUPABASE_JWT_SECRET", "").strip() or None,
        supabase_jwt_audience=supabase_audience,
        chat_enabled=_flag("CHAT_ENABLED", "true"),
        chat_ollama_model=e.get("CHAT_OLLAMA_MODEL", "").strip() or None,
        chat_rate_limit_per_minute=chat_rate,
        chat_create_limit_per_minute=chat_create_rate,
        chat_history_max_results=chat_history,
        chat_explain_timeout_s=chat_explain_timeout,
        chat_explain_cooldown_s=chat_explain_cooldown,
    )
