"""Investigation storage used by the API.

``InMemoryInvestigationStore`` is the unit-test store. PostgreSQL lives in
``sourceroot.persistence`` and implements the same operations. Neither store
chooses a verdict.
"""

from __future__ import annotations

from datetime import datetime, timezone
from threading import Lock
from typing import Protocol

from sourceroot.persistence.history import HistoryRecord, SearchFilter, SearchRecord, aware, make_preview
from sourceroot.cache.policy import reusable_result
from sourceroot.investigation.models import InvestigationResult, InvestigationStatus, StageEvent
from sourceroot.persistence.codec import apply_event, apply_report, apply_status, mark_failed
from sourceroot.persistence.lease import (
    CLAIMED,
    MISSING,
    WORKER_LOST,
    WORKER_LOST_DETAIL,
    WORKER_LOST_MESSAGE,
    decide_claim,
    is_stale,
)
from sourceroot.pipeline.report import TrustLensReport


_ACTIVE = frozenset({InvestigationStatus.QUEUED, InvestigationStatus.RUNNING})


class InvestigationStore(Protocol):
    def put(self, result: InvestigationResult) -> None: ...

    def get(self, investigation_id: str) -> InvestigationResult | None: ...

    def get_owned(self, investigation_id: str, owner_id: str, *, with_graphs: bool = True) -> InvestigationResult | None: ...

    def list_for_user(
        self, owner_id: str, *, limit: int, before: tuple[datetime, str] | None = None,
    ) -> list[HistoryRecord]: ...

    def search_for_user(self, owner_id: str, query: SearchFilter) -> list[SearchRecord]: ...

    def delete_owned(self, investigation_id: str, owner_id: str) -> str: ...

    def delete_all_for_user(self, owner_id: str) -> tuple[int, int]: ...

    def count_active(self, owner_id: str) -> int: ...


class InMemoryInvestigationStore:
    """Process-local map. Not shared across processes and not written to disk.

    Ownership lives beside the result, not in it: the worker replaces whole results with
    ``put``, and that must never change who owns an investigation.
    """

    def __init__(self) -> None:
        self._items: dict[str, InvestigationResult] = {}
        self._owners: dict[str, str | None] = {}
        self._created: dict[str, datetime] = {}
        self._lock = Lock()
        # Owner given to a row first created by ``put`` (tests seeding results directly). The
        # API itself only ever creates rows with ``put_new`` and an owner. None, the default,
        # makes a seeded row look like a pre-authentication row that nobody can read.
        self.seed_owner: str | None = None

    def ping(self) -> None:
        return None

    def put(self, result: InvestigationResult) -> None:
        now = datetime.now(timezone.utc)
        result.updated_at = now
        with self._lock:
            self._items[result.investigation_id] = result
            self._owners.setdefault(result.investigation_id, self.seed_owner)
            self._created.setdefault(result.investigation_id, now)

    def get(self, investigation_id: str) -> InvestigationResult | None:
        with self._lock:
            return self._items.get(investigation_id)

    def get_owned(self, investigation_id: str, owner_id: str, *, with_graphs: bool = True) -> InvestigationResult | None:
        """The investigation only if ``owner_id`` owns it. Unknown, foreign and unowned look the same."""
        if not owner_id:
            return None
        with self._lock:
            if self._owners.get(investigation_id) != owner_id:
                return None
            return self._items.get(investigation_id)

    def list_for_user(
        self, owner_id: str, *, limit: int, before: tuple[datetime, str] | None = None,
    ) -> list[HistoryRecord]:
        if not owner_id:
            return []
        with self._lock:
            rows = [
                (aware(self._created[key]), key, item)
                for key, item in self._items.items() if self._owners.get(key) == owner_id
            ]
        rows.sort(key=lambda row: (row[0], row[1]), reverse=True)
        if before is not None:
            rows = [row for row in rows if (row[0], row[1]) < (aware(before[0]), before[1])]
        return [
            HistoryRecord(
                id=key,
                status=item.status.value,
                input_type=item.input_summary.input_type,
                terminal_code=item.terminal_code,
                preview=make_preview(
                    item.input_summary.filename, item.input_summary.source_url, item.input_summary.text,
                ),
                claim_count=item.claim_count,
                report_available=any(run.report is not None for run in item.claims) or bool(item.reports),
                created_at=created,
                completed_at=item.completed_at,
            )
            for created, key, item in rows[:limit]
        ]

    def search_for_user(self, owner_id: str, query: SearchFilter) -> list[SearchRecord]:
        """The caller's own investigations that match every filter, newest first. Same semantics as PostgreSQL."""
        if not owner_id:
            return []
        with self._lock:
            rows = [
                (aware(self._created[key]), key, item)
                for key, item in self._items.items() if self._owners.get(key) == owner_id
            ]
        rows.sort(key=lambda row: (row[0], row[1]), reverse=True)
        found: list[SearchRecord] = []
        for created, key, item in rows:
            if query.date_from is not None and created < aware(query.date_from):
                continue
            if query.date_to is not None and created >= aware(query.date_to):
                continue
            if query.statuses and item.status.value not in query.statuses:
                continue
            if query.verdict is not None and not any(
                run.verdict is not None and run.verdict.verdict == query.verdict for run in item.claims
            ):
                continue
            if query.terms:
                summary = item.input_summary
                haystack = " ".join(
                    [summary.text or "", summary.source_url or "", summary.filename or "", summary.title or ""]
                    + [run.claim.source_text for run in item.claims]
                    + [report.original_claim for report in item.reports]
                ).lower()
                if not all(term in haystack for term in query.terms):
                    continue
            first = item.claims[0] if item.claims else None
            found.append(SearchRecord(
                id=key,
                status=item.status.value,
                input_type=item.input_summary.input_type,
                terminal_code=item.terminal_code,
                preview=make_preview(
                    item.input_summary.filename, item.input_summary.source_url, item.input_summary.text,
                ),
                claim_text=first.claim.source_text if first is not None else None,
                verdict_label=first.verdict.verdict if first is not None and first.verdict is not None else None,
                claim_count=item.claim_count,
                report_available=any(run.report is not None for run in item.claims) or bool(item.reports),
                created_at=created,
                completed_at=item.completed_at,
            ))
            if len(found) >= query.limit:
                break
        return found

    def delete_owned(self, investigation_id: str, owner_id: str) -> str:
        """Remove one of the owner's investigations: "deleted", "missing" (unknown or not theirs) or "active" (still running)."""
        if not owner_id:
            return "missing"
        with self._lock:
            if self._owners.get(investigation_id) != owner_id or investigation_id not in self._items:
                return "missing"
            if self._items[investigation_id].status in _ACTIVE:
                return "active"
            self._forget(investigation_id)
            return "deleted"

    def delete_all_for_user(self, owner_id: str) -> tuple[int, int]:
        """Remove every finished investigation the owner has. Returns (deleted, still running and kept)."""
        if not owner_id:
            return 0, 0
        deleted = running = 0
        with self._lock:
            for key in [k for k, owner in self._owners.items() if owner == owner_id and k in self._items]:
                if self._items[key].status in _ACTIVE:
                    running += 1
                else:
                    self._forget(key)
                    deleted += 1
        return deleted, running

    def count_active(self, owner_id: str) -> int:
        """How many of the owner's investigations are queued or running."""
        with self._lock:
            return sum(1 for key, owner in self._owners.items()
                       if owner == owner_id and key in self._items and self._items[key].status in _ACTIVE)

    def _forget(self, investigation_id: str) -> None:
        self._items.pop(investigation_id, None)
        self._owners.pop(investigation_id, None)
        self._created.pop(investigation_id, None)

    def put_new(self, result: InvestigationResult, *, owner_id: str | None = None) -> InvestigationResult | None:
        """Insert only. Returns the existing investigation (and stores nothing) if the id is taken."""
        with self._lock:
            existing = self._items.get(result.investigation_id)
            if existing is not None:
                return existing
            now = datetime.now(timezone.utc)
            result.updated_at = now
            self._items[result.investigation_id] = result
            self._owners[result.investigation_id] = owner_id
            self._created[result.investigation_id] = now
            return None

    def claim_for_run(
        self, investigation_id: str, *, stale_after_seconds: float, now: datetime | None = None,
    ) -> tuple[str, InvestigationResult | None]:
        """Atomically move QUEUED to RUNNING; anything else is reported, not changed."""
        moment = now or datetime.now(timezone.utc)
        with self._lock:
            current = self._items.get(investigation_id)
            if current is None:
                return MISSING, None
            outcome = decide_claim(current, stale_after_seconds=stale_after_seconds, now=moment)
            if outcome != CLAIMED:
                return outcome, current
            claimed = apply_status(
                current, status=InvestigationStatus.RUNNING.value,
                current_stage=current.investigation.current_stage.value,
            )
            claimed.updated_at = moment
            self._items[investigation_id] = claimed
            return CLAIMED, claimed

    def fail_if_stale(
        self, investigation_id: str, *, stale_after_seconds: float, now: datetime | None = None,
    ) -> InvestigationResult | None:
        moment = now or datetime.now(timezone.utc)
        with self._lock:
            current = self._items.get(investigation_id)
            if current is None or not is_stale(current, stale_after_seconds=stale_after_seconds, now=moment):
                return None
            failed = mark_failed(
                current, code=WORKER_LOST, message=WORKER_LOST_MESSAGE, detail=WORKER_LOST_DETAIL,
            )
            failed.updated_at = moment
            self._items[investigation_id] = failed
            return failed

    def find_running_ids(self) -> list[str]:
        with self._lock:
            return [
                key for key, item in self._items.items() if item.status is InvestigationStatus.RUNNING
            ]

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
            updated = change(current)
            updated.updated_at = datetime.now(timezone.utc)
            self._items[investigation_id] = updated
