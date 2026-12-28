"""Gateway key scope (FOSS-28, REG5-R20 pen test).

Additive only: ``lc_api_key.scope`` ("manage" | "leads"). Backfill: every
existing key becomes "manage", so every product keeps owner ruling D13 (keys
and settings through its key) with no change. Idempotent; Postgres-only.

Revision ID: 0007_lc_api_key_scope
Revises: 0006_lc_google_login
Create Date: 2026-12-21
"""

from __future__ import annotations
from alembic import op

revision = "0007_lc_api_key_scope"
down_revision = "0006_lc_google_login"
branch_labels = None
depends_on = None

_SCHEMA = '"app_lead_capture"'


def upgrade() -> None:
    bind = op.get_bind()
    bind.exec_driver_sql(
        f"ALTER TABLE {_SCHEMA}.lc_api_key ADD COLUMN IF NOT EXISTS scope VARCHAR(16) DEFAULT 'manage'"
    )
    bind.exec_driver_sql(f"UPDATE {_SCHEMA}.lc_api_key SET scope = 'manage' WHERE scope IS NULL")


def downgrade() -> None:
    bind = op.get_bind()
    bind.exec_driver_sql(f"ALTER TABLE {_SCHEMA}.lc_api_key DROP COLUMN IF EXISTS scope")
