"""In-process stand-in for the Redis lock and cache pointers. No network."""

from __future__ import annotations

from sourceroot.cache.fingerprint import idempotency_digest


class CacheUnavailable(ConnectionError):
    """Raised when cache coordination cannot be reached. Callers continue uncached."""


class MemoryCoordinator:
    """SET-if-absent maps. A second claim returns the id already stored."""

    def __init__(self, *, broken: bool = False) -> None:
        self.broken = broken
        self.idempotency: dict[str, str] = {}
        self.completed: dict[str, str] = {}
        self.active: dict[str, str] = {}

    def get_idempotency(self, key: str) -> str | None:
        self._check()
        return self.idempotency.get(idempotency_digest(key))

    def claim_idempotency(self, key: str, investigation_id: str, ttl_seconds: int) -> str | None:
        self._check()
        del ttl_seconds
        digest = idempotency_digest(key)
        current = self.idempotency.get(digest)
        if current is not None:
            return current
        self.idempotency[digest] = investigation_id
        return None

    def get_completed(self, fingerprint: str) -> str | None:
        self._check()
        return self.completed.get(fingerprint)

    def remember_completed(self, fingerprint: str, investigation_id: str, ttl_seconds: int) -> None:
        self._check()
        del ttl_seconds
        self.completed[fingerprint] = investigation_id

    def claim_active(self, fingerprint: str, investigation_id: str, ttl_seconds: int) -> str | None:
        self._check()
        del ttl_seconds
        current = self.active.get(fingerprint)
        if current is not None:
            return current
        self.active[fingerprint] = investigation_id
        return None

    def takeover_active(self, fingerprint: str, investigation_id: str, expected: str, ttl_seconds: int) -> bool:
        self._check()
        del ttl_seconds
        if self.active.get(fingerprint) != expected:
            return False
        self.active[fingerprint] = investigation_id
        return True

    def release_active(self, fingerprint: str) -> None:
        self._check()
        self.active.pop(fingerprint, None)

    def ping(self) -> None:
        return None

    def _check(self) -> None:
        if self.broken:
            raise CacheUnavailable("cache coordination is unavailable")
