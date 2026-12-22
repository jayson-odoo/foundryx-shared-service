"""autocount write mode (SS-AUTOCOUNT-SIMULATE)

New table ``ac_write_mode``: one row per company holding its AutoCount write mode
(``simulate`` | ``real``) and the simulated book's state. No row = the environment
default (simulate outside production, real in production), so existing companies
need no backfill: their behaviour in production is unchanged. Existence-checked,
never commits.

Revision ID: 0052_autocount_write_mode   (25 chars <= 32)
Revises: 0051_autocount_run_pages
Create Date: 2026-12-03
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0052_autocount_write_mode"
down_revision: Union[str, Sequence[str], None] = "0051_autocount_run_pages"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "app_autocount"


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {SCHEMA}.ac_write_mode (
            id VARCHAR PRIMARY KEY,
            tenant_id VARCHAR NOT NULL,
            company_id VARCHAR NOT NULL,
            mode VARCHAR NULL,
            state_json JSON NULL,
            updated_at TIMESTAMP WITH TIME ZONE NULL,
            updated_by VARCHAR NULL,
            CONSTRAINT uq_ac_write_mode_company UNIQUE (tenant_id, company_id)
        )
        """
    )
    op.execute(f"CREATE INDEX IF NOT EXISTS ix_app_autocount_ac_write_mode_tenant_id ON {SCHEMA}.ac_write_mode (tenant_id)")
    op.execute(f"CREATE INDEX IF NOT EXISTS ix_app_autocount_ac_write_mode_company_id ON {SCHEMA}.ac_write_mode (company_id)")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(f"DROP TABLE IF EXISTS {SCHEMA}.ac_write_mode")
