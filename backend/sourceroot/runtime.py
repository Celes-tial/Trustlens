"""Composition root for the worker. Routes do not import this module.

Clients are constructed here, when a job runs, not when the API module is imported.
"""

from __future__ import annotations

from sourceroot.authenticity.factory import build_media_authenticity_service
from sourceroot.cache.artifacts import build_artifact_cache
from sourceroot.cache.wrappers import CachedFetcher, CachedSearchProvider
from sourceroot.claims import DeterministicClaimSegmenter
from sourceroot.config import Settings, load_settings
from sourceroot.inputs.ocr_engine import LocalOCRService, build_ocr_service
from sourceroot.inputs.transcription import build_transcription_service
from sourceroot.inputs.vision_ocr import VisionOCRService, engine_cross_check, tesseract_text
from sourceroot.inputs.whisper_cpp import WhisperCppTranscriptionService
from sourceroot.investigation.runner import InvestigationRunner
from sourceroot.pipeline.router import SearchRouter
from sourceroot.security.assess import SecurityGateway
from sourceroot.security.evidence import SecurityEvidenceSearch
from sourceroot.security.qr_decoder import build_qr_decoder
from sourceroot.services.crossref import CrossrefClient
from sourceroot.services.fetch import Fetcher
from sourceroot.services.llm import OllamaClient
from sourceroot.services.openalex import OpenAlexClient
from sourceroot.services.searxng import SearXNGClient
from sourceroot.services.segmenter import LLMClaimSegmenter
from sourceroot.social.factory import build_social_adapter


def build_runner(settings: Settings | None = None) -> InvestigationRunner:
    """Wire the existing pipeline. A missing provider stays out of the registry."""
    configured = settings if settings is not None else load_settings()
    openalex = OpenAlexClient(configured)
    providers: dict = {"openalex": openalex, "crossref": CrossrefClient(configured)}
    if configured.web_search_provider != "none":
        providers["searxng"] = SearXNGClient(configured)
    # One Fetcher serves both stages: URL input and evidence acquisition. Both go
    # through the same SSRF validation, byte cap, and blob store.
    fetcher = Fetcher(configured)
    llm = OllamaClient(configured)
    # Text in images and video frames: the local vision model ("vision") or the RapidOCR engine. It is read as
    # language only; independence and the verdict stay deterministic.
    # The vision model's reading is checked by a second reader: RapidOCR when OCR_PYTHON names an interpreter that
    # has it (far better on camera photos), else Tesseract.
    cross_check = engine_cross_check(LocalOCRService(configured)) if configured.ocr_python else tesseract_text
    ocr = (
        VisionOCRService(llm, cross_check=cross_check, screen_adult=True)
        if configured.ocr_provider == "vision" else build_ocr_service(configured)
    )
    # Speech in a video: whisper.cpp on this machine ("whisper_cpp") or faster-whisper. The transcript is data.
    transcription = (
        WhisperCppTranscriptionService(configured)
        if configured.transcription_provider == "whisper_cpp"
        else build_transcription_service(configured)
    )
    segmenter = LLMClaimSegmenter(llm) if configured.claim_segmenter == "llm" else DeterministicClaimSegmenter()
    # The shared PUBLIC artifact cache wraps only the evidence-side services. The input fetcher (the URL a user
    # submitted) stays uncached, and no user, investigation or upload ever reaches the cache.
    cache = build_artifact_cache(configured)
    # Shared social URLs are recovered by the input adapter. It uses the UNCACHED input fetcher and the raw web
    # search provider (a post is looked up fresh; it keeps its own short-lived social cache). None when
    # SOCIAL_RESOLUTION_ENABLED=false.
    social = build_social_adapter(configured, fetcher=fetcher, web_search=providers.get("searxng"))
    # Security and scam intelligence. Its evidence search (authoritative warnings about a scam PATTERN) uses the raw web
    # provider and its own short-lived public cache; it is separate from claim search and never feeds a verdict.
    security = SecurityGateway(
        configured,
        evidence=SecurityEvidenceSearch(
            providers.get("searxng"), max_queries=configured.security_evidence_max_queries, cache=cache,
            ttl_s=configured.security_cache_ttl_s,
        ),
    )
    evidence_fetcher: object = fetcher
    if cache.enabled:
        providers = {name: CachedSearchProvider(provider, cache) for name, provider in providers.items()}
        evidence_fetcher = CachedFetcher(fetcher, cache)
    return InvestigationRunner(
        segmenter=segmenter,
        router=SearchRouter(
            providers,
            provider_concurrency=configured.search_provider_concurrency,
            query_concurrency=configured.search_query_concurrency,
            adaptive=configured.search_adaptive,
            neutral_queries=configured.search_neutral_queries,
        ),
        fetcher=evidence_fetcher,
        input_fetcher=fetcher,
        artifact_cache=cache,
        stance_client=llm,
        reference_provider=openalex,
        # Local speech-to-text. It loads nothing until a video with audio arrives, and it never
        # downloads a model: a missing model is TRANSCRIPTION_UNAVAILABLE, not a silent fetch.
        transcription=transcription,
        # Local on-screen-text reading (images and video frames), same shape: nothing loads until the first
        # picture, nothing is downloaded, and a missing engine is OCR_UNAVAILABLE, never invented text.
        ocr=ocr,
        # Media authenticity (a paid AI-or-Not check on the image / video / voice). None unless
        # MEDIA_AUTHENTICITY_ENABLED=true. Independent of claim verification; its failure never fails a run.
        authenticity=build_media_authenticity_service(configured),
        social=social,
        security=security,
        # Reads QR codes in an isolated child process (optional OpenCV); otherwise QR is reported as not configured.
        qr=build_qr_decoder(configured),
        settings=configured,
    )
