"""Opt-in Redis ping. Not part of the default suite."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.live_redis


def test_redis_accepts_a_ping():
    pytest.importorskip("redis")
    from redis import Redis

    from sourceroot.config import load_settings

    client = Redis.from_url(load_settings().redis_url, socket_connect_timeout=1)
    try:
        assert client.ping() is True
    except Exception as exc:
        pytest.skip(f"Redis is not reachable: {exc}")
