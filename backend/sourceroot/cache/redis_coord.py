"""Redis pointers for active jobs, completed ids, and idempotency.

Values are investigation ids. The report stays in PostgreSQL.
Connections are opened on the first call, not at import.
"""

from __future__ import annotations

from sourceroot.cache.fingerprint import idempotency_digest


class RedisCoordinator:
    def __init__(self, redis_url: str, *, client=None) -> None:
        self.redis_url = redis_url
        self._client = client

    def get_idempotency(self, key: str) -> str | None:
        return self._read(f"tl:idem:{idempotency_digest(key)}")

    def claim_idempotency(self, key: str, investigation_id: str, ttl_seconds: int) -> str | None:
        return self._claim(f"tl:idem:{idempotency_digest(key)}", investigation_id, ttl_seconds)

    def get_completed(self, fingerprint: str) -> str | None:
        return self._read(f"tl:done:{fingerprint}")

    def remember_completed(self, fingerprint: str, investigation_id: str, ttl_seconds: int) -> None:
        self._redis().set(f"tl:done:{fingerprint}", investigation_id, ex=ttl_seconds)

    def claim_active(self, fingerprint: str, investigation_id: str, ttl_seconds: int) -> str | None:
        return self._claim(f"tl:active:{fingerprint}", investigation_id, ttl_seconds)

    def takeover_active(self, fingerprint: str, investigation_id: str, expected: str, ttl_seconds: int) -> bool:
        key = f"tl:active:{fingerprint}"
        if self._read(key) != expected:
            return False
        self._redis().set(key, investigation_id, ex=ttl_seconds)
        return True

    def release_active(self, fingerprint: str) -> None:
        self._redis().delete(f"tl:active:{fingerprint}")

    def _claim(self, key: str, investigation_id: str, ttl_seconds: int) -> str | None:
        if self._redis().set(key, investigation_id, nx=True, ex=ttl_seconds):
            return None
        return self._read(key)

    def _read(self, key: str) -> str | None:
        raw = self._redis().get(key)
        if raw is None:
            return None
        if isinstance(raw, bytes):
            return raw.decode("utf-8")
        return str(raw)

    def ping(self) -> None:
        if self._redis().ping() is not True:
            raise ConnectionError("redis did not answer")

    def _redis(self):
        if self._client is None:
            from redis import Redis

            self._client = Redis.from_url(self.redis_url, protocol=2, socket_connect_timeout=1)
        return self._client
