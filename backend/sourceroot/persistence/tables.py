"""PostgreSQL tables for one investigation. Nested sections stay JSONB."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class InvestigationRow(Base):
    __tablename__ = "investigations"

    investigation_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    current_stage: Mapped[str] = mapped_column(String(64), nullable=False)
    terminal_code: Mapped[str | None] = mapped_column(String(80))
    input_type: Mapped[str] = mapped_column(String(32), nullable=False)
    warnings: Mapped[list] = mapped_column(JSONB, nullable=False)
    failures: Mapped[list] = mapped_column(JSONB, nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    fingerprint: Mapped[str | None] = mapped_column(String(64))
    idempotency_key: Mapped[str | None] = mapped_column(String(64))
    pipeline_version: Mapped[str | None] = mapped_column(String(32))
    cache_hit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ClaimInvestigationRow(Base):
    __tablename__ = "claim_investigations"
    __table_args__ = (UniqueConstraint("investigation_id", "claim_run_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    investigation_id: Mapped[str] = mapped_column(ForeignKey("investigations.investigation_id"), nullable=False)
    claim_run_id: Mapped[str] = mapped_column(String(160), nullable=False)
    claim_id: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    source_text: Mapped[str] = mapped_column(String, nullable=False)
    verdict_label: Mapped[str | None] = mapped_column(String(64))
    reason_codes: Mapped[list] = mapped_column(JSONB, nullable=False)
    warnings: Mapped[list] = mapped_column(JSONB, nullable=False)
    failures: Mapped[list] = mapped_column(JSONB, nullable=False)


class ProgressEventRow(Base):
    __tablename__ = "progress_events"

    investigation_id: Mapped[str] = mapped_column(ForeignKey("investigations.investigation_id"), primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_id: Mapped[str | None] = mapped_column(String(160))
    stage: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    message: Mapped[str] = mapped_column(String(400), nullable=False)
    event_metadata: Mapped[dict] = mapped_column("metadata", JSONB, nullable=False)


class ReportRow(Base):
    __tablename__ = "reports"

    investigation_id: Mapped[str] = mapped_column(ForeignKey("investigations.investigation_id"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_id: Mapped[str] = mapped_column(String(120), nullable=False)
    claim_id: Mapped[str] = mapped_column(String(80), nullable=False)
    body: Mapped[dict] = mapped_column(JSONB, nullable=False)
