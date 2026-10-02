"""Investigation storage used by the API.

``InMemoryInvestigationStore`` is the unit-test store. PostgreSQL lives in
``sourceroot.persistence`` and implements the same operations. Neither store
chooses a verdict.
"""

from __future__ import annotations

from datetime import datetime
from threading import Lock
from typing import Protocol

from sourceroot.cache.policy import reusable_result
from sourceroot.investigation.models import InvestigationResult, StageEvent
from sourceroot.persistence.codec import apply_event, apply_report, apply_status
from sourceroot.pipeline.report import TrustLensReport


class InvestigationStore(Protocol):
    def put(self, result: InvestigationResult) -> None: ...

    def get(self, investigation_id: str) -> InvestigationResult | None: ...


class InMemoryInvestigationStore:
    """Process-local map. Not shared across processes and not written to disk."""

    def __init__(self) -> None:
        self._items: dict[str, InvestigationResult] = {}
        self._lock = Lock()

    def ping(self) -> None:
        return None

    def put(self, result: InvestigationResult) -> None:
        with self._lock:
            self._items[result.investigation_id] = result

    def get(self, investigation_id: str) -> InvestigationResult | None:
        with self._lock:
            return self._items.get(investigation_id)

    def update_status(self, investigation_id: str, status: str, current_stage: str | None = None) -> None:
        self._replace(investigation_id, lambda current: apply_status(current, status=status, current_stage=current_stage))

    def append_event(self, investigation_id: str, event: StageEvent) -> None:
        self._replace(investigation_id, lambda current: apply_event(current, event))

    def load_events(self, investigation_id: str) -> list[StageEvent]:
        current = self.get(investigation_id)
        if current is None:
            return []
        return sorted(current.stage_events, key=lambda item: item.sequence)

    def save_report(self, investigation_id: str, report: TrustLensReport) -> None:
        self._replace(investigation_id, lambda current: apply_report(current, report))

    def load_reports(self, investigation_id: str) -> list[TrustLensReport]:
        current = self.get(investigation_id)
        if current is None:
            return []
        return list(current.reports)

    def find_by_idempotency(self, key_digest: str) -> InvestigationResult | None:
        with self._lock:
            for item in self._items.values():
                if item.idempotency_key == key_digest:
                    return item
        return None

    def find_fresh_completed(
        self,
        fingerprint: str,
        *,
        pipeline_version: str,
        ttl_seconds: int,
        now: datetime,
    ) -> InvestigationResult | None:
        with self._lock:
            candidates = [
                item for item in self._items.values()
                if reusable_result(
                    item, fingerprint=fingerprint, pipeline_version=pipeline_version,
                    ttl_seconds=ttl_seconds, now=now,
                )
            ]
        if not candidates:
            return None
        return max(candidates, key=lambda item: item.completed_at or now)

    def _replace(self, investigation_id: str, change) -> None:
        with self._lock:
            current = self._items.get(investigation_id)
            if current is None:
                raise KeyError(investigation_id)
            self._items[investigation_id] = change(current)
