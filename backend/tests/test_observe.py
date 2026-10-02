"""Structured logs stay correlated and omit secrets."""

from __future__ import annotations

import json
import logging

from sourceroot.observe import log_event


def test_log_event_keeps_the_investigation_id_and_drops_secrets(caplog):
    with caplog.at_level(logging.INFO, logger="trustlens"):
        log_event(
            "investigation_finished",
            investigation_id="inv-9",
            status="PARTIAL",
            duration_ms=12,
            database_url="postgresql://trustlens:changeme@localhost/trustlens",
            redis_url="redis://localhost:6379/0",
            text="full user document",
            traceback="Traceback secret",
        )
    assert caplog.records
    payload = json.loads(caplog.records[-1].message)
    assert payload["investigation_id"] == "inv-9"
    assert payload["duration_ms"] == 12
    assert payload["status"] == "PARTIAL"
    assert "changeme" not in caplog.records[-1].message
    assert "Traceback" not in caplog.records[-1].message
    assert "full user document" not in caplog.records[-1].message
