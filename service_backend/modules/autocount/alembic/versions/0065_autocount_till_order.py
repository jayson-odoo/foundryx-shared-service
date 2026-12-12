"""autocount till-order ledger (SS-AUTOCOUNT-SO-WRITE)

New table ``ac_till_order``: one row per (tenant, company, consumer order number), the
EW-keyed ledger over the write gateway (``write_back/till_orders.py``). Additive: no
existing row or table changes, so nothing to backfill. Existence-checked, never commits.

Revision ID: 0065_autocount_till_order   (25 chars <= 32)
Revises: 0064_autocount_ko_null_key
Create Date: 2026-12-10
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0065_autocount_till_order"
down_revision: Union[str, Sequence[str], None] = "0064_autocount_ko_null_key"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "app_autocount"


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {SCHEMA}.ac_till_order (
            id VARCHAR PRIMARY KEY,
            tenant_id VARCHAR NOT NULL,
            company_id VARCHAR NOT NULL,
            order_ref VARCHAR NOT NULL,
            status VARCHAR NOT NULL,
            doc_key BIGINT NULL,
            doc_no VARCHAR NULL,
            doc_date VARCHAR NULL,
            sent_json JSON NULL,
            payload_hash VARCHAR NULL,
            create_operation_id VARCHAR NULL,
            cancel_operation_id VARCHAR NULL,
            error_code VARCHAR NULL,
            message TEXT NULL,
            cancel_reason TEXT NULL,
            cancelled_at TIMESTAMP WITH TIME ZONE NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at TIMESTAMP WITH TIME ZONE NULL DEFAULT now(),
            CONSTRAINT uq_ac_till_order_ref UNIQUE (tenant_id, company_id, order_ref)
        )
        """
    )
    op.execute(f"CREATE INDEX IF NOT EXISTS ix_app_autocount_ac_till_order_tenant_id ON {SCHEMA}.ac_till_order (tenant_id)")
    op.execute(f"CREATE INDEX IF NOT EXISTS ix_app_autocount_ac_till_order_company_id ON {SCHEMA}.ac_till_order (company_id)")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(f"DROP TABLE IF EXISTS {SCHEMA}.ac_till_order")
