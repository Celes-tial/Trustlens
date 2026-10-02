"""PostgreSQL InvestigationStore.

Tables are created by Alembic. This module does not issue CREATE TABLE.
One ``put`` writes the investigation, its claims, events, and reports in a
single transaction. ``get`` restores the domain object from the JSONB snapshot.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from sourceroot.cache.policy import reusable_result
from sourceroot.investigation.models import InvestigationResult, StageEvent
from sourceroot.persistence.codec import apply_event, apply_report, apply_status, dump_result, load_result, tabular
from sourceroot.persistence.tables import ClaimInvestigationRow, InvestigationRow, ProgressEventRow, ReportRow
from sourceroot.pipeline.report import TrustLensReport


class PostgresInvestigationStore:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url
        self._session_factory: sessionmaker[Session] | None = None

    def ping(self) -> None:
        from sqlalchemy import text

        with self._session() as session:
            session.execute(text("SELECT 1"))

    def put(self, result: InvestigationResult) -> None:
        self._write(result)

    def get(self, investigation_id: str) -> InvestigationResult | None:
        with self._session() as session:
            row = session.get(InvestigationRow, investigation_id)
            if row is None:
                return None
            return load_result(row.snapshot)

    def update_status(self, investigation_id: str, status: str, current_stage: str | None = None) -> None:
        current = self._required(investigation_id)
        self._write(apply_status(current, status=status, current_stage=current_stage))

    def append_event(self, investigation_id: str, event: StageEvent) -> None:
        current = self._required(investigation_id)
        self._write(apply_event(current, event))

    def load_events(self, investigation_id: str) -> list[StageEvent]:
        with self._session() as session:
            rows = session.scalars(
                select(ProgressEventRow)
                .where(ProgressEventRow.investigation_id == investigation_id)
                .order_by(ProgressEventRow.sequence)
            ).all()
            return [
                StageEvent(
                    stage=row.stage,  # type: ignore[arg-type]
                    claim_id=row.claim_id,
                    status=row.status,  # type: ignore[arg-type]
                    code=row.code,
                    message=row.message,
                    metadata=dict(row.event_metadata or {}),
                    sequence=row.sequence,
                )
                for row in rows
            ]

    def save_report(self, investigation_id: str, report: TrustLensReport) -> None:
        current = self._required(investigation_id)
        self._write(apply_report(current, report))

    def load_reports(self, investigation_id: str) -> list[TrustLensReport]:
        with self._session() as session:
            rows = session.scalars(
                select(ReportRow)
                .where(ReportRow.investigation_id == investigation_id)
                .order_by(ReportRow.position)
            ).all()
            return [TrustLensReport.model_validate(row.body) for row in rows]

    def find_by_idempotency(self, key_digest: str) -> InvestigationResult | None:
        with self._session() as session:
            row = session.scalars(
                select(InvestigationRow).where(InvestigationRow.idempotency_key == key_digest)
            ).first()
            if row is None:
                return None
            return load_result(row.snapshot)

    def find_fresh_completed(
        self,
        fingerprint: str,
        *,
        pipeline_version: str,
        ttl_seconds: int,
        now: datetime,
    ) -> InvestigationResult | None:
        with self._session() as session:
            rows = session.scalars(
                select(InvestigationRow)
                .where(
                    InvestigationRow.fingerprint == fingerprint,
                    InvestigationRow.pipeline_version == pipeline_version,
                    InvestigationRow.status.in_(("COMPLETE", "PARTIAL")),
                )
                .order_by(InvestigationRow.completed_at.desc())
                .limit(5)
            ).all()
            snapshots = [row.snapshot for row in rows]
        for snapshot in snapshots:
            result = load_result(snapshot)
            if reusable_result(
                result, fingerprint=fingerprint, pipeline_version=pipeline_version,
                ttl_seconds=ttl_seconds, now=now,
            ):
                return result
        return None

    def _required(self, investigation_id: str) -> InvestigationResult:
        current = self.get(investigation_id)
        if current is None:
            raise KeyError(investigation_id)
        return current

    def _write(self, result: InvestigationResult) -> None:
        payload = dump_result(result)
        rows = tabular(result)
        with self._session() as session:
            with session.begin():
                existing = session.get(InvestigationRow, result.investigation_id)
                if existing is None:
                    existing = InvestigationRow(investigation_id=result.investigation_id)
                    session.add(existing)
                existing.status = rows["status"]
                existing.current_stage = rows["current_stage"]
                existing.terminal_code = rows["terminal_code"]
                existing.input_type = rows["input_type"]
                existing.warnings = rows["warnings"]
                existing.failures = rows["failures"]
                existing.snapshot = payload
                existing.fingerprint = result.fingerprint
                existing.idempotency_key = result.idempotency_key
                existing.pipeline_version = result.pipeline_version
                existing.cache_hit = bool(result.cache_hit)
                existing.completed_at = result.completed_at
                session.flush()
                session.execute(delete(ClaimInvestigationRow).where(
                    ClaimInvestigationRow.investigation_id == result.investigation_id
                ))
                session.execute(delete(ProgressEventRow).where(
                    ProgressEventRow.investigation_id == result.investigation_id
                ))
                session.execute(delete(ReportRow).where(
                    ReportRow.investigation_id == result.investigation_id
                ))
                for claim in rows["claims"]:
                    session.add(ClaimInvestigationRow(
                        investigation_id=result.investigation_id, **claim,
                    ))
                for event in rows["events"]:
                    session.add(ProgressEventRow(
                        investigation_id=result.investigation_id,
                        sequence=event["sequence"],
                        claim_id=event["claim_id"],
                        stage=event["stage"],
                        status=event["status"],
                        code=event["code"],
                        message=event["message"][:400],
                        event_metadata=event["metadata"],
                    ))
                for report in rows["reports"]:
                    session.add(ReportRow(
                        investigation_id=result.investigation_id,
                        position=report["position"],
                        report_id=report["report_id"],
                        claim_id=report["claim_id"],
                        body=report["body"],
                    ))

    def _session(self) -> Session:
        if self._session_factory is None:
            engine = create_engine(self._database_url, pool_pre_ping=True)
            self._session_factory = sessionmaker(engine)
        return self._session_factory()
