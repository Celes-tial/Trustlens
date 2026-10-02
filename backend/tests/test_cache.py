"""Investigation reuse. A cache hit is not another piece of evidence."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from sourceroot.cache.fingerprint import investigation_fingerprint
from sourceroot.cache.memory import MemoryCoordinator
from sourceroot.cache.redis_coord import RedisCoordinator
from sourceroot.config import Settings
from sourceroot.inputs.models import InputArtifact, InputType
from sourceroot.worker.jobs import perform
from tests.test_api import ART, FakeRunner, MemoryQueue, _client, _completed, _report


TEXT = "Livestock accounts for 14.5% of human-caused greenhouse gas emissions."


def _artifact(text: str = TEXT) -> InputArtifact:
    return InputArtifact(artifact_id=ART, input_type=InputType.TEXT, original_text=text)


def test_fingerprint_is_sha256_and_includes_the_pipeline_version():
    same = investigation_fingerprint(_artifact("Hello   world"), "1")
    collapsed = investigation_fingerprint(_artifact("Hello world"), "1")
    other = investigation_fingerprint(_artifact("Hello World"), "1")
    bumped = investigation_fingerprint(_artifact("Hello world"), "2")
    assert same == collapsed
    assert same != other
    assert same != bumped
    assert len(same) == 64

    url_a = InputArtifact(artifact_id=ART, input_type=InputType.URL, source_url="https://WWW.Example.com/a/")
    url_b = InputArtifact(artifact_id=ART, input_type=InputType.URL, source_url="https://example.com/a")
    assert investigation_fingerprint(url_a, "1") == investigation_fingerprint(url_b, "1")

    binary = InputArtifact(artifact_id=ART, input_type=InputType.DOCUMENT, payload=b"same-bytes")
    again = InputArtifact(artifact_id=ART, input_type=InputType.DOCUMENT, payload=b"same-bytes")
    changed = InputArtifact(artifact_id=ART, input_type=InputType.DOCUMENT, payload=b"other-bytes")
    assert investigation_fingerprint(binary, "1") == investigation_fingerprint(again, "1")
    assert investigation_fingerprint(binary, "1") != investigation_fingerprint(changed, "1")
    assert investigation_fingerprint(binary, "1") != investigation_fingerprint(binary, "9")
    source = Path("sourceroot/cache/fingerprint.py").read_text(encoding="utf-8")
    assert "hash(" not in source


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def set(self, key, value, nx=False, ex=None):
        del ex
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    def get(self, key):
        return self.values.get(key)

    def delete(self, key):
        self.values.pop(key, None)


def test_active_lock_is_set_if_absent():
    coordinator = RedisCoordinator("redis://unused", client=FakeRedis())
    assert coordinator.claim_active("abc", "job-1", 60) is None
    assert coordinator.claim_active("abc", "job-2", 60) == "job-1"
    assert coordinator._client.values["tl:active:abc"] == "job-1"
    assert "Livestock" not in "".join(coordinator._client.values)


def test_cache_miss_enqueues_and_a_fresh_hit_does_not_change_the_verdict():
    report = _report(TEXT)
    runner = FakeRunner(lambda investigation_id, artifact: _completed(
        investigation_id, artifact, reports=[report],
    ))
    client = _client(runner)
    first = client.post("/api/investigations", json={"input_type": "text", "text": TEXT})
    assert first.status_code == 201
    assert first.json()["status"] == "QUEUED"
    assert first.json()["cache_hit"] is False
    assert client.app.state.queue.jobs == [first.json()["id"]]
    perform(first.json()["id"], runner=runner, store=client.app.state.store)
    stored = client.app.state.store.get(first.json()["id"])
    assert stored.reports[0].verdict.label == "SUPPORTED"
    second = client.post("/api/investigations", json={"input_type": "text", "text": f"  {TEXT}  "})
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["cache_hit"] is True
    assert client.app.state.queue.jobs == [first.json()["id"]]
    fetched = client.get(f"/api/investigations/{first.json()['id']}/report")
    assert fetched.status_code == 200
    assert fetched.json()["verdict"]["label"] == "SUPPORTED"
    assert "cache_hit" not in fetched.json()
    assert client.app.state.store.get(first.json()["id"]).reports


def test_expired_cache_and_force_refresh_enqueue_again():
    report = _report(TEXT)
    runner = FakeRunner(lambda investigation_id, artifact: _completed(
        investigation_id, artifact, reports=[report],
    ))
    client = _client(runner)
    created = client.post("/api/investigations", json={"input_type": "text", "text": TEXT})
    perform(created.json()["id"], runner=runner, store=client.app.state.store)
    stored = client.app.state.store.get(created.json()["id"])
    stored.completed_at = datetime.now(timezone.utc) - timedelta(days=30)
    client.app.state.store.put(stored)
    again = client.post("/api/investigations", json={"input_type": "text", "text": TEXT})
    assert again.status_code == 201
    assert again.json()["id"] != created.json()["id"]
    assert client.app.state.queue.jobs == [created.json()["id"], again.json()["id"]]

    fresh = _client(FakeRunner(lambda investigation_id, artifact: _completed(
        investigation_id, artifact, reports=[report],
    )))
    original = fresh.post("/api/investigations", json={"input_type": "text", "text": TEXT})
    perform(original.json()["id"], runner=fresh.app.state.runner, store=fresh.app.state.store)
    forced = fresh.post("/api/investigations?force_refresh=true", json={"input_type": "text", "text": TEXT})
    assert forced.status_code == 201
    assert forced.json()["cache_hit"] is False
    assert forced.json()["id"] != original.json()["id"]
    assert fresh.app.state.queue.jobs == [original.json()["id"], forced.json()["id"]]


def test_queued_and_running_duplicates_do_not_enqueue_twice():
    runner = FakeRunner()
    client = _client(runner)
    first = client.post("/api/investigations", json={"input_type": "text", "text": TEXT})
    second = client.post("/api/investigations", json={"input_type": "text", "text": TEXT})
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["status"] == "QUEUED"
    assert client.app.state.queue.jobs == [first.json()["id"]]

    client.app.state.store.update_status(first.json()["id"], "RUNNING", "SEARCHING_SOURCES")
    third = client.post("/api/investigations", json={"input_type": "text", "text": TEXT})
    assert third.json()["id"] == first.json()["id"]
    assert third.json()["status"] == "RUNNING"
    assert client.app.state.queue.jobs == [first.json()["id"]]


def test_idempotency_key_replays_and_a_different_key_does_not_collide():
    runner = FakeRunner()
    client = _client(runner)
    headers = {"Idempotency-Key": "client-key-1"}
    first = client.post("/api/investigations", json={"input_type": "text", "text": TEXT}, headers=headers)
    second = client.post(
        "/api/investigations?force_refresh=true",
        json={"input_type": "text", "text": "A different sentence."},
        headers=headers,
    )
    assert second.json()["id"] == first.json()["id"]
    assert client.app.state.queue.jobs == [first.json()["id"]]
    other = client.post(
        "/api/investigations",
        json={"input_type": "text", "text": "The hearing was held in Geneva."},
        headers={"Idempotency-Key": "client-key-2"},
    )
    assert other.status_code == 201
    assert other.json()["id"] != first.json()["id"]
    assert client.app.state.queue.jobs == [first.json()["id"], other.json()["id"]]


def test_cache_coordination_failure_still_accepts_the_submission():
    runner = FakeRunner()
    client = _client(runner, coordinator=MemoryCoordinator(broken=True))
    response = client.post("/api/investigations", json={"input_type": "text", "text": TEXT})
    assert response.status_code == 201
    assert response.json()["status"] == "QUEUED"
    assert client.app.state.queue.jobs == [response.json()["id"]]
    assert runner.calls == []


def test_pipeline_version_keeps_completed_results_apart():
    report = _report(TEXT)
    first = _client(
        FakeRunner(lambda investigation_id, artifact: _completed(investigation_id, artifact, reports=[report])),
        settings=Settings(cache_pipeline_version="1"),
    )
    created = first.post("/api/investigations", json={"input_type": "text", "text": TEXT})
    perform(created.json()["id"], runner=first.app.state.runner, store=first.app.state.store)
    stored = first.app.state.store.get(created.json()["id"])
    second = _client(
        FakeRunner(),
        settings=Settings(cache_pipeline_version="2"),
        store=first.app.state.store,
    )
    again = second.post("/api/investigations", json={"input_type": "text", "text": TEXT})
    assert again.status_code == 201
    assert again.json()["id"] != stored.investigation_id


def test_cache_migration_adds_lookup_columns():
    text = (Path("migrations/versions/20261002_0002_cache.py")).read_text(encoding="utf-8")
    for name in ("fingerprint", "idempotency_key", "pipeline_version", "cache_hit", "completed_at"):
        assert name in text
    assert "CREATE TABLE IF NOT EXISTS" not in text
