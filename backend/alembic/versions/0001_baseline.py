"""Baseline schema: create and upgrade any PhotoCAD database to the ORM contract.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-11-30
"""

from __future__ import annotations

from alembic import op

from app.core.database import Base
from app.core.schema import apply_all_sync

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # One shared, idempotent migrator serves app startup and Alembic, so a fresh
    # database and a legacy database converge on the same schema.
    apply_all_sync(op.get_bind(), Base.metadata)


def downgrade() -> None:
    # The baseline is non-destructive: pre-Alembic databases have no earlier
    # schema to restore. Dropping tables here would destroy user CAD data.
    pass
