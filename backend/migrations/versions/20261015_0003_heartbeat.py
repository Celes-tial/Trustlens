"""Heartbeat column for stale RUNNING recovery.

``updated_at`` is stamped on every write of an investigation. Existing rows are
backfilled so an old RUNNING row ages out instead of looking fresh forever.

Revision ID: 20261015_0003
Revises: 20261002_0002
Create Date: 2026-10-15
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261015_0003"
down_revision = "20261002_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("investigations", sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE investigations SET updated_at = COALESCE(completed_at, now())")
    op.create_index("ix_investigations_status", "investigations", ["status"])


def downgrade() -> None:
    op.drop_index("ix_investigations_status", table_name="investigations")
    op.drop_column("investigations", "updated_at")
