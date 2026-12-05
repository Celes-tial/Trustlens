"""Shared PUBLIC artifact cache: expensive, reusable, owner-free work products.

What may be stored here (and nothing else):

* ``search``       a provider's normalized candidates for one query
* ``fetch``        the outcome of fetching one public URL (the bytes stay in the content-addressed BlobStore)
* ``parse``        the parsed text of one document, keyed by the SHA-256 of its bytes
* ``localization`` the passages located for one claim signature in one document
* ``stance``       one passage's stance for one claim signature under one model/prompt version
* ``scope``        one text's scope facts under one model/prompt version
* ``access``       how often a public domain refused us (accessibility ordering only)
* ``authenticity`` a media-authenticity provider's report for one file's SHA-256 (no filename, no user)
* ``social``       the recovered wording of one PUBLIC social post, keyed by platform + post id + resolver version
                   (short, freshness-aware TTL; never a private post, never media bytes; see sourceroot/social)

Everything is keyed by hashes of PUBLIC inputs (a query, a URL, document bytes, claim wording, passage text).
No key or value carries a user id, an investigation id, a filename or a private upload. A user's own
investigation record, report and verdict are NOT cached here; the user-owned result cache in
``cache/fingerprint.py`` stays as it was. Content-addressed namespaces are pure functions of their key, so a
hit is exactly what a fresh run would have produced.

Every entry has an expiry. Entries whose freshness matters (search results, fetched pages for fast-moving
claims) get a short one; see ``pipeline/claim_signature.py::freshness_class``. A hit never bypasses a
version change: the pipeline/model/prompt versions are part of the key.

The cache is an optimisation only: any read or write error behaves as a miss, never as a failure.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

# "authenticity": media-authenticity provider reports, keyed by the media's SHA-256 (see sourceroot/authenticity).
# "social": recovered public social-post content, keyed by platform + post id (see sourceroot/social).
# "security": raw public search results for a security-evidence query, keyed by query text (see sourceroot/security).
NAMESPACES = ("search", "fetch", "parse", "localization", "stance", "scope", "access", "authenticity", "social", "security")

# Bumped when the shape or meaning of a namespace's values changes. Part of every key.
SEARCH_CACHE_VERSION = "1"
FETCH_CACHE_VERSION = "1"
PARSE_CACHE_VERSION = "1"
LOCALIZATION_CACHE_VERSION = "1"
STANCE_CACHE_VERSION = "1"
SCOPE_CACHE_VERSION = "1"

CONTENT_TTL_S = 30 * 24 * 3600          # content-addressed values never go stale; this is hygiene only
NEGATIVE_FETCH_TTL_S = 1800             # a refused URL is not retried for half an hour
ACCESS_TTL_S = 24 * 3600


def stable_key(*parts: object) -> str:
    """SHA-256 over the parts, unambiguously joined. Parts are stringified; None is distinct from ''."""
    digest = hashlib.sha256()
    for part in parts:
        text = "\x00" if part is None else str(part)
        digest.update(len(text).to_bytes(4, "big"))
        digest.update(text.encode("utf-8", "replace"))
    return digest.hexdigest()


_FINGERPRINTS: dict[tuple[str, ...], str] = {}
_FINGERPRINT_LOCK = threading.Lock()


def code_fingerprint(*modules: str) -> str:
    """SHA-256 over the source files of ``modules``. Part of every key whose value is computed by that code,
    so editing the localizer, chunker, quality gate or a parser invalidates what it produced, with no
    version number to remember to bump."""
    import importlib.util

    names = tuple(sorted(modules))
    with _FINGERPRINT_LOCK:
        cached = _FINGERPRINTS.get(names)
    if cached is not None:
        return cached
    digest = hashlib.sha256()
    for name in names:
        try:
            spec = importlib.util.find_spec(name)
            origin = spec.origin if spec is not None else None
            data = Path(origin).read_bytes() if origin and origin.endswith(".py") else b""
        except Exception:                                   # noqa: BLE001
            data = b""
        digest.update(name.encode())
        digest.update(hashlib.sha256(data).digest())
    value = digest.hexdigest()[:16]
    with _FINGERPRINT_LOCK:
        _FINGERPRINTS[names] = value
    return value


class ArtifactStore(Protocol):
    def read(self, namespace: str, key: str) -> dict[str, Any] | None: ...

    def write(self, namespace: str, key: str, entry: dict[str, Any]) -> None: ...


class MemoryArtifactStore:
    """In-process store (tests, and a stand-in when no directory is configured)."""

    def __init__(self) -> None:
        self._data: dict[tuple[str, str], dict[str, Any]] = {}
        self._lock = threading.Lock()

    def read(self, namespace: str, key: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._data.get((namespace, key))
            return json.loads(json.dumps(entry)) if entry is not None else None

    def write(self, namespace: str, key: str, entry: dict[str, Any]) -> None:
        with self._lock:
            self._data[(namespace, key)] = json.loads(json.dumps(entry))

    def __len__(self) -> int:
        return len(self._data)


class FileArtifactStore:
    """One small JSON file per entry under ``root/<namespace>/<key[:2]>/<key>.json``.

    Writes are atomic (temp file + replace), so a worker killed mid-write never leaves a torn entry and
    several workers can share the directory.
    """

    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = Path(root)

    def _path(self, namespace: str, key: str) -> Path:
        if namespace not in NAMESPACES or not key.isalnum():
            raise ValueError("invalid artifact address")
        return self.root / namespace / key[:2] / f"{key}.json"

    def read(self, namespace: str, key: str) -> dict[str, Any] | None:
        try:
            with open(self._path(namespace, key), "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def write(self, namespace: str, key: str, entry: dict[str, Any]) -> None:
        path = self._path(namespace, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(entry, handle, ensure_ascii=False)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


class ArtifactCache:
    """Typed access to the store: expiry, hit/miss counters, and error isolation.

    ``freshness`` is the freshness class of the claim being investigated ("dynamic", "standard", "stable",
    "historical"); the runner sets it per claim, and TTL-bearing namespaces read it when they write. It
    changes how long an entry lives, never what a key means.
    """

    def __init__(
        self,
        store: ArtifactStore | None = None,
        *,
        enabled: bool = True,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.store: ArtifactStore = store if store is not None else MemoryArtifactStore()
        self.enabled = bool(enabled)
        self._clock = clock or time.time
        self.freshness = "standard"
        self._hits: Counter[str] = Counter()
        self._misses: Counter[str] = Counter()
        self._lock = threading.Lock()

    # -- counters --------------------------------------------------------------------------

    def hits(self, namespace: str) -> int:
        return self._hits[namespace]

    def misses(self, namespace: str) -> int:
        return self._misses[namespace]

    def snapshot(self) -> dict[str, int]:
        """``{"search_hit": n, "search_miss": n, ...}`` for the namespaces that were used."""
        with self._lock:
            out: dict[str, int] = {}
            for name in NAMESPACES:
                if self._hits[name] or self._misses[name]:
                    out[f"{name}_hit"] = self._hits[name]
                    out[f"{name}_miss"] = self._misses[name]
            return out

    def _count(self, counter: Counter[str], namespace: str) -> None:
        with self._lock:
            counter[namespace] += 1

    # -- access ----------------------------------------------------------------------------

    def get(self, namespace: str, key: str) -> Any | None:
        """The stored value, or None when absent, expired, unreadable or the cache is off."""
        if not self.enabled:
            return None
        try:
            entry = self.store.read(namespace, key)
        except Exception:                                   # noqa: BLE001 - a cache never fails a run
            entry = None
        if entry is None or float(entry.get("expires_at", 0)) <= self._clock() or "value" not in entry:
            self._count(self._misses, namespace)
            return None
        self._count(self._hits, namespace)
        return entry["value"]

    def put(self, namespace: str, key: str, value: Any, *, ttl_s: float) -> None:
        if not self.enabled or ttl_s <= 0:
            return
        now = self._clock()
        try:
            self.store.write(namespace, key, {"stored_at": now, "expires_at": now + float(ttl_s), "value": value})
        except Exception:                                   # noqa: BLE001
            return

    # -- accessibility memory (ordering only; never trust) ----------------------------------

    def record_refusal(self, domain: str) -> None:
        """A public domain answered 401/403/paywall. Counted per domain with a day-long memory."""
        if not self.enabled or not domain:
            return
        key = stable_key("access", domain.lower())
        try:
            entry = self.store.read("access", key) or {}
        except Exception:                                   # noqa: BLE001
            entry = {}
        now = self._clock()
        value = entry.get("value") if float(entry.get("expires_at", 0)) > now else None
        count = int((value or {}).get("refusals", 0)) + 1
        self.put("access", key, {"domain": domain.lower(), "refusals": count}, ttl_s=ACCESS_TTL_S)

    def refusal_count(self, domain: str) -> int:
        """How many times ``domain`` refused us recently (does not count as a cache hit or miss)."""
        if not self.enabled or not domain:
            return 0
        key = stable_key("access", domain.lower())
        try:
            entry = self.store.read("access", key)
        except Exception:                                   # noqa: BLE001
            return 0
        if entry is None or float(entry.get("expires_at", 0)) <= self._clock():
            return 0
        return int((entry.get("value") or {}).get("refusals", 0))


def build_artifact_cache(settings: Any) -> ArtifactCache:
    """The cache the settings ask for: file-backed when enabled, a disabled one otherwise."""
    if not getattr(settings, "artifact_cache_enabled", False):
        return ArtifactCache(enabled=False)
    return ArtifactCache(FileArtifactStore(getattr(settings, "artifact_cache_dir", "data/artifacts")))
