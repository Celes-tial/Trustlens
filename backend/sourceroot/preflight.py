"""Check the local services TrustLens needs, using the same settings the API and worker load.

    python -m sourceroot.preflight

Read-only. It does not start, install, or reconfigure anything, and it never
prints a password. Exit code 0 when every required service answers, 1 otherwise.
Ollama and the API are reported but are not required for the exit code.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlsplit, urlunsplit

from sourceroot.config import ConfigError, Settings, load_settings

OK, MISSING, FAILED, SKIPPED = "OK", "MISSING", "FAILED", "SKIPPED"
_REQUIRED_TABLES = ("investigations", "claim_investigations", "progress_events", "reports")


@dataclass
class Check:
    name: str
    status: str
    detail: str
    required: bool = True


def redact(url: str) -> str:
    """Drop the password from a URL. Host, port, user and path stay visible."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<unparseable url>"
    if parts.password is None:
        return url
    host = parts.hostname or ""
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    user = parts.username or ""
    return urlunsplit((parts.scheme, f"{user}:***@{host}", parts.path, parts.query, parts.fragment))


def _endpoint(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.hostname or '?'}:{parts.port or ''}".rstrip(":")


def check_postgres(settings: Settings) -> Check:
    target = _endpoint(settings.database_url)
    try:
        from sqlalchemy import create_engine, inspect

        engine = create_engine(settings.database_url, pool_pre_ping=True, connect_args=_connect_timeout(settings.database_url))
        try:
            with engine.connect():
                pass
            missing = [name for name in _REQUIRED_TABLES if name not in set(inspect(engine).get_table_names())]
        finally:
            engine.dispose()
    except ModuleNotFoundError as exc:
        return Check("PostgreSQL", FAILED, f"database driver not installed ({exc.name}) for {redact(settings.database_url)}")
    except Exception as exc:  # connection refused, auth, unknown database
        return Check("PostgreSQL", MISSING, f"not reachable at {target} ({type(exc).__name__})")
    if missing:
        return Check("PostgreSQL", FAILED, f"reachable at {target} but tables missing: {', '.join(missing)} (run: alembic upgrade head)")
    return Check("PostgreSQL", OK, f"{target}, schema present")


def _connect_timeout(database_url: str) -> dict:
    scheme = urlsplit(database_url).scheme
    if "pg8000" in scheme:
        return {"timeout": 3}
    if "psycopg" in scheme or scheme in {"postgresql", "postgres"}:
        return {"connect_timeout": 3}
    return {}


def check_redis(settings: Settings, client_factory: Callable | None = None) -> tuple[Check, object | None]:
    target = _endpoint(settings.redis_url)
    try:
        if client_factory is None:
            from redis import Redis

            client = Redis.from_url(settings.redis_url, protocol=2, socket_connect_timeout=2, socket_timeout=2)
        else:
            client = client_factory(settings.redis_url)
        if client.ping() is not True:
            raise ConnectionError("no PONG")
    except ModuleNotFoundError as exc:
        return Check("Redis", FAILED, f"python package missing ({exc.name})"), None
    except Exception as exc:
        return Check("Redis", MISSING, f"expected at {target} ({type(exc).__name__}); investigations cannot be queued"), None
    return Check("Redis", OK, f"{target}, PING answered"), client


def check_worker(settings: Settings, client) -> Check:
    if client is None:
        return Check("Worker", SKIPPED, "needs Redis first")
    try:
        from rq import Queue, Worker

        queue = Queue(settings.redis_queue_name, connection=client)
        listening = [w for w in Worker.all(connection=client) if settings.redis_queue_name in w.queue_names()]
        waiting = queue.count
    except Exception as exc:
        return Check("Worker", FAILED, f"could not read queue '{settings.redis_queue_name}' ({type(exc).__name__})")
    if not listening:
        return Check(
            "Worker", MISSING,
            f"no worker registered on queue '{settings.redis_queue_name}' ({waiting} job(s) waiting); "
            "start: python -m sourceroot.worker (a worker started before Redis was restarted must be restarted too)",
        )
    return Check("Worker", OK, f"{len(listening)} worker(s) on queue '{settings.redis_queue_name}', {waiting} job(s) waiting")


def check_http(name: str, url: str, *, required: bool) -> Check:
    try:
        import httpx

        response = httpx.get(url, timeout=2.0)
    except Exception as exc:
        return Check(name, MISSING, f"not reachable at {url} ({type(exc).__name__})", required)
    if response.status_code >= 400:
        return Check(name, FAILED, f"{url} answered HTTP {response.status_code}", required)
    return Check(name, OK, url, required)


def check_auth(settings: Settings) -> Check:
    """Is sign-in verifiable? Without it every investigation route answers 503 (fail closed)."""
    if not settings.supabase_url:
        return Check(
            "Auth", MISSING,
            "SUPABASE_URL is not set: investigation routes answer 503 'authentication unavailable' until it is",
            required=False,
        )
    try:
        import jwt  # noqa: F401
    except ModuleNotFoundError:
        return Check("Auth", FAILED, "PyJWT is not installed (pip install PyJWT)", required=False)
    if settings.supabase_jwt_secret:
        mode = "legacy HS256 secret"
    else:
        try:
            import cryptography  # noqa: F401
        except ModuleNotFoundError:
            return Check(
                "Auth", FAILED,
                "no SUPABASE_JWT_SECRET and 'cryptography' is not installed, so ES256/RS256 tokens cannot be "
                "verified (32-bit Windows Python has no cryptography wheel: use Docker or 64-bit Python)",
                required=False,
            )
        mode = "JWKS (asymmetric keys)"
    return Check("Auth", OK, f"{settings.supabase_url}, {mode}", required=False)


def check_transcription(settings: Settings) -> Check:
    """Can a video's speech be transcribed? Loads no model and downloads nothing."""
    if settings.transcription_provider == "none":
        return Check("Speech", MISSING, "TRANSCRIPTION_PROVIDER=none: videos with audio report TRANSCRIPTION_UNAVAILABLE",
                     required=False)
    from sourceroot.inputs.transcription import FasterWhisperTranscription, local_model_present

    status = FasterWhisperTranscription(settings).check()
    if not status.get("ok"):
        return Check(
            "Speech", MISSING,
            f"faster-whisper unavailable ({status.get('message', status.get('code'))}); set WHISPER_PYTHON to a "
            "64-bit interpreter that has it. Videos with audio report TRANSCRIPTION_UNAVAILABLE",
            required=False,
        )
    present = local_model_present(settings)
    if present is False and not settings.whisper_allow_download:
        return Check(
            "Speech", MISSING,
            f"engine ok (faster-whisper {status.get('faster_whisper', '?')}) but model {settings.whisper_model!r} is "
            "not downloaded; fetch it with: whisper_worker.py fetch " + settings.whisper_model,
            required=False,
        )
    return Check(
        "Speech", OK,
        f"faster-whisper {status.get('faster_whisper', '?')}, model {settings.whisper_model!r}, device "
        f"{settings.whisper_device}, compute {settings.whisper_compute_type}",
        required=False,
    )


def check_ocr_engine(settings: Settings) -> Check:
    """Can on-screen text be read (images, video frames)? Loads no model; nothing is downloaded."""
    if settings.ocr_provider == "none":
        return Check("OCR", MISSING, "OCR_PROVIDER=none: images and on-screen text report OCR_UNAVAILABLE",
                     required=False)
    from sourceroot.inputs.ocr_engine import check_ocr

    status = check_ocr(settings)
    if not status.get("ok"):
        return Check(
            "OCR", MISSING,
            f"RapidOCR unavailable ({status.get('message', status.get('code'))}); set OCR_PYTHON (or WHISPER_PYTHON) "
            "to a 64-bit interpreter that has rapidocr and onnxruntime. Images and on-screen text report OCR_UNAVAILABLE",
            required=False,
        )
    return Check("OCR", OK, f"RapidOCR {status.get('rapidocr', '?')} (models bundled, runs locally)", required=False)


def run_checks(settings: Settings, *, include_http: bool = True) -> list[Check]:
    checks = [check_postgres(settings)]
    redis_check, client = check_redis(settings)
    checks += [redis_check, check_worker(settings, client), check_auth(settings), check_transcription(settings),
               check_ocr_engine(settings)]
    if include_http:
        host = "127.0.0.1" if settings.api_host in {"0.0.0.0", "::", ""} else settings.api_host
        checks.append(check_http("API", f"http://{host}:{settings.api_port}/api/health", required=False))
        checks.append(check_http("Ollama", f"{settings.ollama_base_url.rstrip('/')}/api/tags", required=False))
    return checks


def render(settings: Settings, checks: list[Check]) -> str:
    lines = [
        "TrustLens development services",
        "",
        f"  DATABASE_URL  {redact(settings.database_url)}",
        f"  REDIS_URL     {redact(settings.redis_url)}",
        f"  Queue         {settings.redis_queue_name}",
        "",
    ]
    for check in checks:
        optional = "" if check.required else "  (optional)"
        lines.append(f"  {check.name:<11} {check.status:<8} {check.detail}{optional}")
    lines.append("")
    lines.append("The API and the worker read these same environment variables.")
    lines.append("Start them from shells that have the same DATABASE_URL and REDIS_URL set.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    del argv
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"TrustLens configuration error: {exc}")
        return 2
    checks = run_checks(settings)
    print(render(settings, checks))
    return 0 if all(c.status == OK for c in checks if c.required) else 1


if __name__ == "__main__":
    sys.exit(main())
