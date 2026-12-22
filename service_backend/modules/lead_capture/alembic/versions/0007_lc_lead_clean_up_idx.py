"""Index for the daily lead clean-up's due query.

Additive only: one partial index on leads whose personal data is still stored.
No backfill: nothing has set ``purged_at`` before. Idempotent; Postgres-only.

Revision ID: 0007_lc_lead_clean_up_idx
Revises: 0006_lc_google_login
Create Date: 2026-12-22
"""

from __future__ import annotations
from alembic import op

revision = "0007_lc_lead_clean_up_idx"
down_revision = "0006_lc_google_login"
branch_labels = None
depends_on = None

_SCHEMA = '"app_lead_capture"'


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        f"CREATE INDEX IF NOT EXISTS ix_lc_lead_clean_up_due ON {_SCHEMA}.lc_lead (received_at, id) "
        "WHERE purged_at IS NULL"
    )


def downgrade() -> None:
    op.get_bind().exec_driver_sql(f"DROP INDEX IF EXISTS {_SCHEMA}.ix_lc_lead_clean_up_due")
