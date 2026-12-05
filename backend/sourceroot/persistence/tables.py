"""PostgreSQL tables for one investigation. Nested sections stay JSONB."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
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
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Owner: the Supabase user id (token ``sub``). Set once when the row is inserted and never
    # rewritten. NULL means "created before authentication existed": no user can read such a row.
    user_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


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


class ChatConversationRow(Base):
    """One chat. Owned by one user for its whole life: ``user_id`` is set on insert and never rewritten.

    ``active_investigation_id`` and ``last_results`` are the only conversation state: which investigation "it" means,
    and the ids behind the last numbered list shown ("open the second one"). Both only ever hold ids the owner was
    already shown. No model output is stored here.
    """

    __tablename__ = "chat_conversations"
    __table_args__ = (Index("ix_chat_conversations_user_updated", "user_id", "updated_at"),)

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    active_investigation_id: Mapped[str | None] = mapped_column(String(80))
    last_results: Mapped[list] = mapped_column(JSONB, nullable=False)
    title: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ChatMessageRow(Base):
    """One message. ``blocks`` is what the assistant showed (structured cards); ``intent`` is the backend's decision,
    never the model's reasoning. ``attachments`` is reserved for references to existing ingestion inputs."""

    __tablename__ = "chat_messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "position"),
        UniqueConstraint("conversation_id", "idempotency_key"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("chat_conversations.id", ondelete="CASCADE"), nullable=False, index=True,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    intent: Mapped[str | None] = mapped_column(String(40))
    investigation_id: Mapped[str | None] = mapped_column(String(80))
    blocks: Mapped[list] = mapped_column(JSONB, nullable=False)
    attachments: Mapped[list] = mapped_column(JSONB, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
