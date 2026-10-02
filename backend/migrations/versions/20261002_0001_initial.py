"""Initial investigation tables.

Revision ID: 20261002_0001
Revises:
Create Date: 2026-10-02
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261002_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "investigations",
        sa.Column("investigation_id", sa.String(length=80), primary_key=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("current_stage", sa.String(length=64), nullable=False),
        sa.Column("terminal_code", sa.String(length=80), nullable=True),
        sa.Column("input_type", sa.String(length=32), nullable=False),
        sa.Column("warnings", postgresql.JSONB(), nullable=False),
        sa.Column("failures", postgresql.JSONB(), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(), nullable=False),
    )
    op.create_table(
        "claim_investigations",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("investigation_id", sa.String(length=80), sa.ForeignKey("investigations.investigation_id"), nullable=False),
        sa.Column("claim_run_id", sa.String(length=160), nullable=False),
        sa.Column("claim_id", sa.String(length=80), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("source_text", sa.String(), nullable=False),
        sa.Column("verdict_label", sa.String(length=64), nullable=True),
        sa.Column("reason_codes", postgresql.JSONB(), nullable=False),
        sa.Column("warnings", postgresql.JSONB(), nullable=False),
        sa.Column("failures", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("investigation_id", "claim_run_id"),
    )
    op.create_table(
        "progress_events",
        sa.Column("investigation_id", sa.String(length=80), sa.ForeignKey("investigations.investigation_id"), primary_key=True),
        sa.Column("sequence", sa.Integer(), primary_key=True),
        sa.Column("claim_id", sa.String(length=160), nullable=True),
        sa.Column("stage", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("code", sa.String(length=80), nullable=False),
        sa.Column("message", sa.String(length=400), nullable=False),
        sa.Column("metadata", postgresql.JSONB(), nullable=False),
    )
    op.create_table(
        "reports",
        sa.Column("investigation_id", sa.String(length=80), sa.ForeignKey("investigations.investigation_id"), primary_key=True),
        sa.Column("position", sa.Integer(), primary_key=True),
        sa.Column("report_id", sa.String(length=120), nullable=False),
        sa.Column("claim_id", sa.String(length=80), nullable=False),
        sa.Column("body", postgresql.JSONB(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("reports")
    op.drop_table("progress_events")
    op.drop_table("claim_investigations")
    op.drop_table("investigations")
