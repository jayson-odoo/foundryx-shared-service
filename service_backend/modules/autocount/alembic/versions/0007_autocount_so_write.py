"""autocount SO write - per-company write switch + the SO write ledger (plan 19)

* ``ac_company.so_write_enabled`` - admin switch, OFF for every existing row
  (``server_default false`` populates them on ADD).
* ``ac_so_write`` - the idempotency ledger, one row per consumer order number.

Additive only. Existence-checked for the same reason as 0004:
``bootstrap_modules`` runs ``create_all`` BEFORE module migrations, so on a fresh
host the table/column already exist when this runs.

Revision ID: 0007_autocount_so_write
Revises: 0006_autocount_entity_backfill
Create Date: 2026-12-10
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# <= 32 chars (alembic_version.version_num is VARCHAR(32)); this one is 23.
revision: str = "0007_autocount_so_write"
down_revision: Union[str, Sequence[str], None] = "0006_autocount_entity_backfill"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "app_autocount"


def _tables() -> set:
    return set(sa.inspect(op.get_bind()).get_table_names(schema=SCHEMA))


def _columns(table: str) -> set:
    if table not in _tables():
        return set()
    inspector = sa.inspect(op.get_bind())
    return {col["name"] for col in inspector.get_columns(table, schema=SCHEMA)}


def upgrade() -> None:
    if "ac_company" in _tables() and "so_write_enabled" not in _columns("ac_company"):
        op.add_column(
            "ac_company",
            sa.Column(
                "so_write_enabled",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
            schema=SCHEMA,
        )

    if "ac_so_write" not in _tables():
        op.create_table(
            "ac_so_write",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("tenant_id", sa.String(), nullable=False),
            sa.Column("company_id", sa.String(), nullable=False),
            sa.Column("order_ref", sa.String(), nullable=False),
            sa.Column("status", sa.String(), nullable=False),
            sa.Column("doc_key", sa.String(), nullable=True),
            sa.Column("doc_no", sa.String(), nullable=True),
            sa.Column("payload_hash", sa.String(), nullable=True),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("claim_token", sa.String(), nullable=True),
            sa.Column("first_attempt_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("cancel_reason", sa.Text(), nullable=True),
            sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()
            ),
            sa.UniqueConstraint(
                "tenant_id", "company_id", "order_ref", name="uq_ac_so_write_order"
            ),
            schema=SCHEMA,
        )
        op.create_index(
            "ix_ac_so_write_scope",
            "ac_so_write",
            ["tenant_id", "company_id", "status"],
            schema=SCHEMA,
        )
        op.create_index(
            "ix_ac_so_write_tenant_id", "ac_so_write", ["tenant_id"], schema=SCHEMA
        )
        op.create_index(
            "ix_ac_so_write_company_id", "ac_so_write", ["company_id"], schema=SCHEMA
        )


def downgrade() -> None:
    if "ac_so_write" in _tables():
        op.drop_table("ac_so_write", schema=SCHEMA)
    if "so_write_enabled" in _columns("ac_company"):
        op.drop_column("ac_company", "so_write_enabled", schema=SCHEMA)
