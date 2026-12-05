"""Make free text safe to persist and return to API clients.

Failure and warning messages are sometimes built from exception text. That text
can carry local file paths, internal service addresses, connection strings or
credentials. Typed codes stay as they are; only the free text is cleaned. The
raw text is still logged server-side by the caller.
"""

from __future__ import annotations

import re
from typing import Any

MAX_LENGTH = 300

_TRACEBACK = re.compile(r"Traceback \(most recent call last\)|^\s*File \".*\", line \d+", re.MULTILINE)
_URL = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s'\"<>)\]]+")
_SECRET = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|apikey|authorization|access[_-]?key)\b(\s*[=:]\s*)"
    r"(?:Bearer\s+)?[^\s,;&'\"]+"
)
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=\-]{8,}")
_WIN_PATH = re.compile(r"(?:\b[A-Za-z]:[\\/]|\\\\[\w.$-]+\\)[^\s'\"<>|:*?]*")
_POSIX_PATH = re.compile(
    r"(?<![\w:/.])/(?:Users|home|var|tmp|etc|opt|usr|srv|mnt|root|app|data|proc|private)(?:/[^\s'\"<>:]*)?"
)
_INTERNAL_HOST = re.compile(
    r"^(localhost|127\.\d+\.\d+\.\d+|0\.0\.0\.0|\[?::1\]?|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+"
    r"|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+|169\.254\.\d+\.\d+|[^.]+|.*\.(local|internal|lan|corp|home))$",
    re.IGNORECASE,
)


def safe_text(value: object, *, limit: int = MAX_LENGTH) -> str:
    """Return ``value`` as short text without paths, credentials or internal addresses."""
    text = str(value)
    if _TRACEBACK.search(text):
        text = text.split("Traceback", 1)[0].strip() or "internal error"
    text = _URL.sub(_url_replacement, text)
    text = _SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}<redacted>", text)
    text = _BEARER.sub("Bearer <redacted>", text)
    text = _WIN_PATH.sub("<path>", text)
    text = _POSIX_PATH.sub("<path>", text)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def safe_json(value: Any) -> Any:
    """Apply :func:`safe_text` to every string inside a JSON-like value."""
    if isinstance(value, str):
        return safe_text(value, limit=1000)
    if isinstance(value, dict):
        return {key: safe_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe_json(item) for item in value]
    return value


def _url_replacement(match: re.Match[str]) -> str:
    raw = match.group(0).rstrip(".,;")
    scheme, _, rest = raw.partition("://")
    authority = rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    host = authority.rsplit("@", 1)[-1]
    hostname = host.split(":", 1)[0] if not host.startswith("[") else host.split("]", 1)[0] + "]"
    if "@" in authority or _INTERNAL_HOST.match(hostname):
        return "<internal-address>"
    path = rest[len(authority):].split("?", 1)[0].split("#", 1)[0]
    return f"{scheme}://{host}{path}"
