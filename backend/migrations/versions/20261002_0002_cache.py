"""Cache and idempotency columns. The report remains in the snapshot and reports table.

Revision ID: 20261002_0002
Revises: 20261002_0001
Create Date: 2026-10-02
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261002_0002"
down_revision = "20261002_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("investigations", sa.Column("fingerprint", sa.String(length=64), nullable=True))
    op.add_column("investigations", sa.Column("idempotency_key", sa.String(length=64), nullable=True))
    op.add_column("investigations", sa.Column("pipeline_version", sa.String(length=32), nullable=True))
    op.add_column(
        "investigations",
        sa.Column("cache_hit", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("investigations", sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_investigations_fingerprint", "investigations", ["fingerprint"])
    op.create_index("ix_investigations_idempotency_key", "investigations", ["idempotency_key"])


def downgrade() -> None:
    op.drop_index("ix_investigations_idempotency_key", table_name="investigations")
    op.drop_index("ix_investigations_fingerprint", table_name="investigations")
    op.drop_column("investigations", "completed_at")
    op.drop_column("investigations", "cache_hit")
    op.drop_column("investigations", "pipeline_version")
    op.drop_column("investigations", "idempotency_key")
    op.drop_column("investigations", "fingerprint")
