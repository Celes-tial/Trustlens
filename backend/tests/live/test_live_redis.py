"""Opt-in Redis ping. Not part of the default suite."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.live_redis


def _client():
    pytest.importorskip("redis")
    from redis import Redis

    from sourceroot.config import load_settings

    client = Redis.from_url(load_settings().redis_url, protocol=2, socket_connect_timeout=1)
    try:
        client.ping()
    except Exception as exc:
        pytest.skip(f"Redis is not reachable: {exc}")
    return client


def test_redis_accepts_a_ping():
    assert _client().ping() is True


def test_redis_lock_is_set_if_absent():
    from sourceroot.cache.redis_coord import RedisCoordinator

    client = _client()
    coordinator = RedisCoordinator("redis://unused", client=client)
    fingerprint = "live-lock-fingerprint"
    client.delete(f"tl:active:{fingerprint}")
    assert coordinator.claim_active(fingerprint, "job-a", 30) is None
    assert coordinator.claim_active(fingerprint, "job-b", 30) == "job-a"
    client.delete(f"tl:active:{fingerprint}")


def test_redis_queue_enqueues_and_a_burst_worker_runs_the_job():
    pytest.importorskip("rq")
    from rq import Queue, SimpleWorker

    client = _client()
    name = "trustlens-live"
    client.delete(f"rq:queue:{name}")
    queue = Queue(name, connection=client)
    job = queue.enqueue("sourceroot.queue.probe.echo", "live-token")
    worker = SimpleWorker([queue], connection=client)
    worker.work(burst=True)
    finished = queue.fetch_job(job.id)
    assert finished is not None
    assert finished.return_value() == "live-token"
