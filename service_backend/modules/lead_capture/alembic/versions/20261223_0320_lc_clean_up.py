"""Lead clean-up: the per-company switch and days, when a delivery last
changed, and the due query's index.

Additive only. The switch is off for every company, so nothing is cleaned until
someone turns it on. Idempotent; Postgres-only.

Revision ID: 20261223_0320_lc_clean_up
Revises: 0006_lc_google_login
Create Date: 2026-12-23
"""

from __future__ import annotations
from alembic import op

revision = "20261223_0320_lc_clean_up"
down_revision = "0006_lc_google_login"
branch_labels = None
depends_on = None

_SCHEMA = '"app_lead_capture"'


def upgrade() -> None:
    bind = op.get_bind()
    bind.exec_driver_sql(
        f"ALTER TABLE {_SCHEMA}.lc_settings "
        "ADD COLUMN IF NOT EXISTS clean_up_enabled BOOLEAN NOT NULL DEFAULT false, "
        "ADD COLUMN IF NOT EXISTS clean_up_days INTEGER NOT NULL DEFAULT 90"
    )
    bind.exec_driver_sql(f"ALTER TABLE {_SCHEMA}.lc_delivery ADD COLUMN IF NOT EXISTS changed_at TIMESTAMPTZ")
    bind.exec_driver_sql(
        f"CREATE INDEX IF NOT EXISTS ix_lc_lead_tenant_kept ON {_SCHEMA}.lc_lead (tenant_id, received_at, id) "
        "WHERE purged_at IS NULL"
    )


def downgrade() -> None:
    bind = op.get_bind()
    bind.exec_driver_sql(f"DROP INDEX IF EXISTS {_SCHEMA}.ix_lc_lead_tenant_kept")
    bind.exec_driver_sql(f"ALTER TABLE {_SCHEMA}.lc_delivery DROP COLUMN IF EXISTS changed_at")
    bind.exec_driver_sql(
        f"ALTER TABLE {_SCHEMA}.lc_settings DROP COLUMN IF EXISTS clean_up_enabled, DROP COLUMN IF EXISTS clean_up_days"
    )
