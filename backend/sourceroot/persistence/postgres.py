"""PostgreSQL InvestigationStore.

Tables are created by Alembic. This module does not issue CREATE TABLE.
One ``put`` writes the investigation, its claims, events, and reports in a
single transaction. ``get`` restores the domain object from the JSONB snapshot.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import create_engine, delete, exists, func, or_, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from sourceroot.persistence.history import HistoryRecord, SearchFilter, SearchRecord, like_pattern, make_preview
from sourceroot.cache.policy import reusable_result
from sourceroot.investigation.models import InvestigationResult, InvestigationStatus, StageEvent
from sourceroot.persistence.codec import (
    apply_event,
    apply_report,
    apply_status,
    dump_result,
    load_result,
    mark_failed,
    tabular,
)
from sourceroot.persistence.lease import (
    CLAIMED,
    MISSING,
    WORKER_LOST,
    WORKER_LOST_DETAIL,
    WORKER_LOST_MESSAGE,
    decide_claim,
    is_stale,
)
from sourceroot.persistence.tables import ClaimInvestigationRow, InvestigationRow, ProgressEventRow, ReportRow
from sourceroot.pipeline.report import TrustLensReport


_ACTIVE_STATUSES = frozenset({InvestigationStatus.QUEUED.value, InvestigationStatus.RUNNING.value})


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
            result = load_result(row.snapshot)
            result.updated_at = row.updated_at or result.updated_at
            return result

    def get_owned(self, investigation_id: str, owner_id: str, *, with_graphs: bool = True) -> InvestigationResult | None:
        """The investigation only if ``owner_id`` owns it. Unknown, foreign and unowned look the same.

        ``with_graphs=False`` is for views that only show status and reports: it is much faster and the result must not be saved."""
        if not owner_id:
            return None
        with self._session() as session:
            row = session.get(InvestigationRow, investigation_id)
            if row is None or row.user_id != owner_id:
                return None
            result = load_result(row.snapshot, graphs=with_graphs)
            result.updated_at = row.updated_at or result.updated_at
            return result

    def delete_owned(self, investigation_id: str, owner_id: str) -> str:
        """Remove one of the owner's investigations and everything under it: "deleted", "missing" or "active"."""
        if not owner_id:
            return "missing"
        with self._session() as session:
            with session.begin():
                row = session.get(InvestigationRow, investigation_id, with_for_update=True)
                if row is None or row.user_id != owner_id:
                    return "missing"
                if row.status in _ACTIVE_STATUSES:
                    return "active"
                self._delete_rows(session, [investigation_id])
                return "deleted"

    def delete_all_for_user(self, owner_id: str) -> tuple[int, int]:
        """Remove every finished investigation the owner has. Returns (deleted, still running and kept)."""
        if not owner_id:
            return 0, 0
        with self._session() as session:
            with session.begin():
                rows = session.execute(
                    select(InvestigationRow.investigation_id, InvestigationRow.status)
                    .where(InvestigationRow.user_id == owner_id).with_for_update()
                ).all()
                finished = [row.investigation_id for row in rows if row.status not in _ACTIVE_STATUSES]
                self._delete_rows(session, finished)
                return len(finished), len(rows) - len(finished)

    def count_active(self, owner_id: str) -> int:
        """How many of the owner's investigations are queued or running."""
        if not owner_id:
            return 0
        with self._session() as session:
            return session.execute(
                select(func.count()).select_from(InvestigationRow)
                .where(InvestigationRow.user_id == owner_id, InvestigationRow.status.in_(_ACTIVE_STATUSES))
            ).scalar_one()

    @staticmethod
    def _delete_rows(session: Session, ids: list[str]) -> None:
        """Children first, then the investigation, in the caller's transaction."""
        if not ids:
            return
        for table in (ReportRow, ProgressEventRow, ClaimInvestigationRow):
            session.execute(delete(table).where(table.investigation_id.in_(ids)))
        session.execute(delete(InvestigationRow).where(InvestigationRow.investigation_id.in_(ids)))

    def list_for_user(
        self, owner_id: str, *, limit: int, before: tuple[datetime, str] | None = None,
    ) -> list[HistoryRecord]:
        """Newest first. Reads columns and a few JSON fields; never the whole snapshot."""
        if not owner_id:
            return []
        summary = InvestigationRow.snapshot["input_summary"]
        preview = func.left(
            func.coalesce(
                func.nullif(summary["filename"].astext, ""),
                func.nullif(summary["source_url"].astext, ""),
                summary["text"].astext,
                "",
            ),
            400,
        )
        has_report = exists().where(ReportRow.investigation_id == InvestigationRow.investigation_id)
        statement = (
            select(
                InvestigationRow.investigation_id, InvestigationRow.status, InvestigationRow.input_type,
                InvestigationRow.terminal_code, InvestigationRow.created_at, InvestigationRow.completed_at,
                InvestigationRow.snapshot["claim_count"].astext.label("claim_count"),
                preview.label("preview"), has_report.label("has_report"),
            )
            .where(InvestigationRow.user_id == owner_id)
            .order_by(InvestigationRow.created_at.desc(), InvestigationRow.investigation_id.desc())
            .limit(limit)
        )
        if before is not None:
            statement = statement.where(
                tuple_(InvestigationRow.created_at, InvestigationRow.investigation_id) < tuple_(before[0], before[1])
            )
        with self._session() as session:
            rows = session.execute(statement).all()
        return [
            HistoryRecord(
                id=row.investigation_id,
                status=row.status,
                input_type=row.input_type,
                terminal_code=row.terminal_code,
                preview=make_preview(row.preview),
                claim_count=int(row.claim_count or 0),
                report_available=bool(row.has_report),
                created_at=row.created_at,
                completed_at=row.completed_at,
            )
            for row in rows
        ]

    def search_for_user(self, owner_id: str, query: SearchFilter) -> list[SearchRecord]:
        """The caller's own investigations matching every filter, newest first.

        Every value is a bound parameter and the owner is in the WHERE clause itself. A topic word has to appear in the
        input text, link, file name, title, a claim, or a report's claim. No snapshot is loaded.
        """
        if not owner_id:
            return []
        summary = InvestigationRow.snapshot["input_summary"]
        investigation_id = InvestigationRow.investigation_id
        preview = func.left(
            func.coalesce(
                func.nullif(summary["filename"].astext, ""),
                func.nullif(summary["source_url"].astext, ""),
                summary["text"].astext,
                "",
            ),
            400,
        )
        has_report = exists().where(ReportRow.investigation_id == investigation_id)
        first_claim = (
            select(ClaimInvestigationRow.source_text)
            .where(ClaimInvestigationRow.investigation_id == investigation_id)
            .order_by(ClaimInvestigationRow.id)
            .limit(1)
            .scalar_subquery()
        )
        first_verdict = (
            select(ClaimInvestigationRow.verdict_label)
            .where(ClaimInvestigationRow.investigation_id == investigation_id)
            .order_by(ClaimInvestigationRow.id)
            .limit(1)
            .scalar_subquery()
        )
        statement = select(
            investigation_id, InvestigationRow.status, InvestigationRow.input_type, InvestigationRow.terminal_code,
            InvestigationRow.created_at, InvestigationRow.completed_at,
            InvestigationRow.snapshot["claim_count"].astext.label("claim_count"),
            preview.label("preview"), has_report.label("has_report"),
            first_claim.label("claim_text"), first_verdict.label("verdict_label"),
        ).where(InvestigationRow.user_id == owner_id)
        for term in query.terms:
            pattern = like_pattern(term)
            matches = [
                func.lower(summary[field].astext).like(pattern, escape="\\")
                for field in ("text", "source_url", "filename", "title")
            ]
            matches.append(exists().where(
                ClaimInvestigationRow.investigation_id == investigation_id,
                func.lower(ClaimInvestigationRow.source_text).like(pattern, escape="\\"),
            ))
            matches.append(exists().where(
                ReportRow.investigation_id == investigation_id,
                func.lower(ReportRow.body["original_claim"].astext).like(pattern, escape="\\"),
            ))
            statement = statement.where(or_(*matches))
        if query.statuses:
            statement = statement.where(InvestigationRow.status.in_(query.statuses))
        if query.verdict is not None:
            statement = statement.where(exists().where(
                ClaimInvestigationRow.investigation_id == investigation_id,
                ClaimInvestigationRow.verdict_label == query.verdict,
            ))
        if query.date_from is not None:
            statement = statement.where(InvestigationRow.created_at >= query.date_from)
        if query.date_to is not None:
            statement = statement.where(InvestigationRow.created_at < query.date_to)
        statement = statement.order_by(InvestigationRow.created_at.desc(), investigation_id.desc()).limit(query.limit)
        with self._session() as session:
            rows = session.execute(statement).all()
        return [
            SearchRecord(
                id=row.investigation_id,
                status=row.status,
                input_type=row.input_type,
                terminal_code=row.terminal_code,
                preview=make_preview(row.preview),
                claim_text=row.claim_text,
                verdict_label=row.verdict_label,
                claim_count=int(row.claim_count or 0),
                report_available=bool(row.has_report),
                created_at=row.created_at,
                completed_at=row.completed_at,
            )
            for row in rows
        ]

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

    def put_new(self, result: InvestigationResult, *, owner_id: str | None = None) -> InvestigationResult | None:
        """Insert only. Returns the existing investigation (and writes nothing) if the id is taken.

        ``owner_id`` is stored once, here. No later write changes it.

        Two submissions carrying the same idempotency key can reach this with the same id.
        The primary key lets exactly one of them insert; the other gets the stored row.
        """
        try:
            with self._session() as session:
                with session.begin():
                    row = session.get(InvestigationRow, result.investigation_id)
                    if row is not None:
                        existing = load_result(row.snapshot)
                        existing.updated_at = row.updated_at or existing.updated_at
                        return existing
                    self._write_in(session, result, datetime.now(timezone.utc), owner_id=owner_id, insert_only=True)
            return None
        except IntegrityError:
            return self.get(result.investigation_id)

    def claim_for_run(
        self, investigation_id: str, *, stale_after_seconds: float, now: datetime | None = None,
    ) -> tuple[str, InvestigationResult | None]:
        """Atomically move QUEUED to RUNNING. The row lock makes two workers take turns."""
        moment = now or datetime.now(timezone.utc)
        with self._session() as session:
            with session.begin():
                row = session.get(InvestigationRow, investigation_id, with_for_update=True)
                if row is None:
                    return MISSING, None
                result = load_result(row.snapshot)
                result.updated_at = row.updated_at or result.updated_at
                outcome = decide_claim(result, stale_after_seconds=stale_after_seconds, now=moment)
                if outcome != CLAIMED:
                    return outcome, result
                claimed = apply_status(
                    result, status=InvestigationStatus.RUNNING.value,
                    current_stage=result.investigation.current_stage.value,
                )
                self._write_in(session, claimed, moment)
                return CLAIMED, claimed

    def fail_if_stale(
        self, investigation_id: str, *, stale_after_seconds: float, now: datetime | None = None,
    ) -> InvestigationResult | None:
        """Mark an abandoned RUNNING investigation FAILED. Returns None if it is not stale."""
        moment = now or datetime.now(timezone.utc)
        with self._session() as session:
            with session.begin():
                row = session.get(InvestigationRow, investigation_id, with_for_update=True)
                if row is None:
                    return None
                result = load_result(row.snapshot)
                result.updated_at = row.updated_at or result.updated_at
                if not is_stale(result, stale_after_seconds=stale_after_seconds, now=moment):
                    return None
                failed = mark_failed(
                    result, code=WORKER_LOST, message=WORKER_LOST_MESSAGE, detail=WORKER_LOST_DETAIL,
                )
                self._write_in(session, failed, moment)
                return failed

    def find_running_ids(self) -> list[str]:
        with self._session() as session:
            return list(session.scalars(
                select(InvestigationRow.investigation_id).where(InvestigationRow.status == "RUNNING")
            ).all())

    def _write(self, result: InvestigationResult) -> None:
        with self._session() as session:
            with session.begin():
                self._write_in(session, result, datetime.now(timezone.utc))

    def _write_in(
        self, session: Session, result: InvestigationResult, now: datetime, *,
        owner_id: str | None = None, insert_only: bool = False,
    ) -> None:
        result.updated_at = now
        payload = dump_result(result)
        rows = tabular(result)
        existing = session.get(InvestigationRow, result.investigation_id)
        if existing is not None and insert_only:
            # A concurrent insert of the same id committed after this transaction looked. Never merge into it.
            raise IntegrityError("insert", {}, Exception("investigation already exists"))
        if existing is None:
            # Owner and creation time are set here, on insert, and nowhere else.
            existing = InvestigationRow(investigation_id=result.investigation_id, user_id=owner_id, created_at=now)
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
        existing.updated_at = now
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
