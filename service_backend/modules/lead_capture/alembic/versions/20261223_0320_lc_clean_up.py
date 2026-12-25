"""Lead clean-up: the per-company switch and days, the due query's index, the
setting's history and the daily run's last run per company.

Additive only. The switch is off for every company, so nothing is cleaned until
someone turns it on. Idempotent; Postgres-only.

Revision ID: 20261223_0320_lc_clean_up
Revises: 0007_lc_api_key_scope
Create Date: 2026-12-23
"""

from __future__ import annotations
from alembic import op

revision = "20261223_0320_lc_clean_up"
down_revision = "0007_lc_api_key_scope"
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
    bind.exec_driver_sql(
        f"CREATE INDEX IF NOT EXISTS ix_lc_lead_tenant_kept ON {_SCHEMA}.lc_lead (tenant_id, received_at, id) "
        "WHERE purged_at IS NULL"
    )
    bind.exec_driver_sql(
        f"CREATE TABLE IF NOT EXISTS {_SCHEMA}.lc_clean_up_event ("
        "id VARCHAR PRIMARY KEY, tenant_id VARCHAR NOT NULL, action VARCHAR(32) NOT NULL, "
        "actor_id VARCHAR, on_behalf_of_id VARCHAR, from_value VARCHAR(100), to_value VARCHAR(100), "
        "created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now())"
    )
    bind.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_lc_clean_up_event_tenant "
        f"ON {_SCHEMA}.lc_clean_up_event (tenant_id, created_at)"
    )
    bind.exec_driver_sql(
        f"CREATE TABLE IF NOT EXISTS {_SCHEMA}.lc_job_run ("
        "tenant_id VARCHAR NOT NULL, job VARCHAR(64) NOT NULL, "
        "last_run_at TIMESTAMP WITH TIME ZONE NOT NULL, last_error VARCHAR(500), PRIMARY KEY (tenant_id, job))"
    )


def downgrade() -> None:
    bind = op.get_bind()
    bind.exec_driver_sql(f"DROP TABLE IF EXISTS {_SCHEMA}.lc_job_run")
    bind.exec_driver_sql(f"DROP TABLE IF EXISTS {_SCHEMA}.lc_clean_up_event")
    bind.exec_driver_sql(f"DROP INDEX IF EXISTS {_SCHEMA}.ix_lc_lead_tenant_kept")
    bind.exec_driver_sql(
        f"ALTER TABLE {_SCHEMA}.lc_settings DROP COLUMN IF EXISTS clean_up_enabled, DROP COLUMN IF EXISTS clean_up_days"
    )
