"""Opt-in PostgreSQL round trip. Not part of the default suite."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.live_postgres


def test_postgres_store_round_trip():
    from sqlalchemy import create_engine, text

    from sourceroot.config import load_settings
    from sourceroot.persistence.postgres import PostgresInvestigationStore
    from tests.test_persistence import _result

    url = load_settings().database_url
    if "+pg8000" in url:
        pytest.importorskip("pg8000")
    else:
        try:
            import psycopg  # noqa: F401
        except Exception as exc:
            pytest.skip(f"psycopg is not usable on this interpreter: {exc}")
    try:
        engine = create_engine(url, pool_pre_ping=True)
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:
        pytest.skip(f"PostgreSQL is not reachable: {exc}")
    store = PostgresInvestigationStore(url)
    original = _result()
    original.investigation_id = "live-postgres-round-trip"
    original.investigation.investigation_id = original.investigation_id
    store.put(original)
    restored = store.get(original.investigation_id)
    assert restored is not None
    assert restored.status is original.status
    assert restored.reports[0].evidence_items[0].exact_text == original.reports[0].evidence_items[0].exact_text
    assert [event.sequence for event in store.load_events(original.investigation_id)] == [1, 2]
    store.update_status(original.investigation_id, "RUNNING", "SEARCHING_SOURCES")
    updated = store.get(original.investigation_id)
    assert updated is not None
    assert updated.status.value == "RUNNING"
    assert updated.investigation.current_stage.value == "SEARCHING_SOURCES"
    assert store.load_reports(original.investigation_id)[0].evidence_items[0].exact_text == (
        original.reports[0].evidence_items[0].exact_text
    )
