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

from sourceroot.api.errors import internal_error_response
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
) -> FastAPI:
    """Build the API. Pass a runner, store, and queue in tests; none is contacted here."""
    from sourceroot.cache.memory import MemoryCoordinator
    from sourceroot.queue.redis_queue import RedisJobQueue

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
    )
    application.state.coordinator = coordinator if coordinator is not None else MemoryCoordinator()
    application.state.settings = configured
    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(configured.cors_allowed_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Idempotency-Key"],
    )
    application.include_router(router)
    application.add_exception_handler(Exception, _unhandled)
    _mount_frontend(application)
    return application


def _mount_frontend(application: FastAPI) -> None:
    """Serve the TrustLens web app from the same origin. API routes stay first."""
    static = Path(__file__).resolve().parents[3] / "TrustLens" / "app" / "static"
    if (static / "index.html").is_file():
        application.mount("/", StaticFiles(directory=static, html=True), name="frontend")


async def _unhandled(request, exc: Exception):  # noqa: ARG001
    if isinstance(exc, (HTTPException, StarletteHTTPException)):
        raise exc
    return internal_error_response()


app = create_app()
