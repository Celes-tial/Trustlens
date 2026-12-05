"""Investigation ownership and creation time.

``user_id`` is the Supabase user id (the token's ``sub``). It is nullable on purpose:
every investigation created before authentication keeps ``user_id = NULL``. Nothing assigns
those rows to a real user, and no API call can read a row whose owner is not the caller,
so they are unreachable until an operator deliberately claims them with SQL.

``created_at`` gives the history list a stable order. Existing rows get the best time we
have (completed, else last written); new rows get ``now()``.

There is no foreign key: Supabase users do not live in this database.

Revision ID: 20261016_0004
Revises: 20261015_0003
Create Date: 2026-10-16
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261016_0004"
down_revision = "20261015_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("investigations", sa.Column("user_id", sa.String(length=64), nullable=True))
    op.add_column("investigations", sa.Column("created_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE investigations SET created_at = COALESCE(completed_at, updated_at, now())")
    op.alter_column(
        "investigations", "created_at",
        existing_type=sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(),
    )
    op.create_index("ix_investigations_user_created", "investigations", ["user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_investigations_user_created", table_name="investigations")
    op.drop_column("investigations", "created_at")
    op.drop_column("investigations", "user_id")
