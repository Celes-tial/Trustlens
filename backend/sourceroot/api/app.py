"""FastAPI transport for one investigation.

Importing this module does not construct a provider client and does not open a
socket. ``create_app`` stores the injected runner and the in-memory store.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from sourceroot.api.auth import SupabaseTokenVerifier, TokenVerifier
from sourceroot.api.errors import internal_error_response
from sourceroot.api.chat import router as verdict_chat_router
from sourceroot.api.chat_routes import chat_router
from sourceroot.api.complaints import router as complaints_router
from sourceroot.api.news import router as news_router
from sourceroot.api.routes import router
from sourceroot.api.store import InMemoryInvestigationStore, InvestigationStore
from sourceroot.config import Settings, load_settings
from sourceroot.investigation.runner import InvestigationRunner


def create_app(
    runner: InvestigationRunner | None = None,
    store: InvestigationStore | None = None,
    settings: Settings | None = None,
    queue=None,
    coordinator=None,
    auth_verifier: TokenVerifier | None = None,
    chat_store=None,
    chat_llm=None,
) -> FastAPI:
    """Build the API. Pass a runner, store, and queue in tests; none is contacted here.

    ``chat_store`` holds the assistant's conversations (in memory unless given; ``serve`` passes PostgreSQL).
    ``chat_llm`` is the model client for the assistant's router and explainer; tests pass one with a fake transport.
    Building the assistant never contacts the model.
    """
    import dataclasses

    from sourceroot.cache.memory import MemoryCoordinator
    from sourceroot.chat.intents import IntentClassifier
    from sourceroot.chat.orchestrator import ChatOrchestrator
    from sourceroot.chat.ratelimit import SlidingWindow
    from sourceroot.chat.store import InMemoryChatStore
    from sourceroot.queue.redis_queue import RedisJobQueue
    from sourceroot.services.llm import OllamaClient

    configured = settings if settings is not None else load_settings()
    application = FastAPI(
        title="TrustLens",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
    )
    application.state.runner = runner if runner is not None else InvestigationRunner()
    application.state.store = store if store is not None else InMemoryInvestigationStore()
    application.state.queue = queue if queue is not None else RedisJobQueue(
        configured.redis_url, configured.redis_queue_name, configured.worker_max_retries,
        configured.job_timeout_seconds,
    )
    application.state.coordinator = coordinator if coordinator is not None else MemoryCoordinator()
    application.state.settings = configured
    # Production verifies Supabase tokens. Without SUPABASE_URL it fails closed (503), never open.
    # Tests pass a stub; nothing in the environment can switch verification off.
    application.state.auth = auth_verifier if auth_verifier is not None else SupabaseTokenVerifier(configured)
    # The investigation assistant: a router over the stores above, never a second pipeline.
    chat_settings = (
        dataclasses.replace(configured, ollama_model=configured.chat_ollama_model)
        if configured.chat_ollama_model else configured
    )
    llm = chat_llm if chat_llm is not None else OllamaClient(chat_settings)
    # Phrasing an explanation is optional (the stored-facts text is instant and correct), so it gets a shorter wait than routing.
    explainer = chat_llm if chat_llm is not None else OllamaClient(dataclasses.replace(
        chat_settings, ollama_timeout_s=min(chat_settings.ollama_timeout_s, configured.chat_explain_timeout_s),
    ))
    application.state.chat_store = chat_store if chat_store is not None else InMemoryChatStore()
    application.state.chat_limiter = SlidingWindow(configured.chat_rate_limit_per_minute)
    application.state.chat = ChatOrchestrator(
        chat_store=application.state.chat_store,
        store=application.state.store,
        queue=application.state.queue,
        coordinator=application.state.coordinator,
        settings=configured,
        classifier=IntentClassifier(llm),
        explainer_client=explainer,
        create_limiter=SlidingWindow(configured.chat_create_limit_per_minute),
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(configured.cors_allowed_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "Idempotency-Key", "Authorization"],
    )
    application.include_router(router)
    application.include_router(news_router)
    application.include_router(complaints_router)
    application.include_router(verdict_chat_router)
    application.include_router(chat_router)
    application.add_exception_handler(Exception, _unhandled)
    application.openapi = lambda: _openapi(application)  # type: ignore[method-assign]
    _mount_frontend(application)
    return application


def _openapi(application: FastAPI) -> dict:
    """FastAPI's schema without its default ``422 HTTPValidationError``.

    This API never returns that body. Every error is ``{"detail": "<string>"}``
    (``ErrorBody``), and 422 is declared only where it really occurs.
    """
    if application.openapi_schema is not None:
        return application.openapi_schema
    from fastapi.openapi.utils import get_openapi

    schema = get_openapi(
        title=application.title, version=application.version, routes=application.routes,
    )
    for path in schema["paths"].values():
        for operation in path.values():
            response = operation.get("responses", {}).get("422")
            if response and "HTTPValidationError" in str(response):
                del operation["responses"]["422"]
    for name in ("HTTPValidationError", "ValidationError"):
        schema.get("components", {}).get("schemas", {}).pop(name, None)
    schema.setdefault("components", {}).setdefault("securitySchemes", {})["bearerAuth"] = {
        "type": "http", "scheme": "bearer", "bearerFormat": "JWT",
        "description": "A Supabase Auth access token: `Authorization: Bearer <access token>`.",
    }
    for path, item in schema["paths"].items():
        if path.startswith("/api/investigations") or path.startswith("/api/chat"):
            for operation in item.values():
                operation["security"] = [{"bearerAuth": []}]
    application.openapi_schema = schema
    return schema


def _mount_frontend(application: FastAPI) -> None:
    """Serve the TrustLens web app from the same origin. API routes stay first."""
    root = Path(__file__).resolve().parents[3]
    # This repo keeps the web app in frontend/; the older TrustLens/app/static layout is the fallback.
    for static in (root / "frontend", root / "TrustLens" / "app" / "static"):
        if (static / "index.html").is_file():
            application.mount("/", StaticFiles(directory=static, html=True), name="frontend")
            return


async def _unhandled(request, exc: Exception):  # noqa: ARG001
    if isinstance(exc, (HTTPException, StarletteHTTPException)):
        raise exc
    return internal_error_response()


app = create_app()
