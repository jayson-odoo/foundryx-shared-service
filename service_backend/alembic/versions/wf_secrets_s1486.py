"""Workflow secret headers (ecohub-nextjs #1486): `workflow_secrets`.

A new table, so nothing to backfill. Guarded by an inspector check.

Revision ID: wf_secrets_s1486
Revises: foss27_outbox_link_mask
Create Date: 2026-12-28
"""
from alembic import op
import sqlalchemy as sa

revision = "wf_secrets_s1486"
down_revision = "foss27_outbox_link_mask"
branch_labels = None
depends_on = None

TABLE = "workflow_secrets"


def upgrade() -> None:
    if TABLE in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("scope_id", sa.String(), nullable=True),
        sa.Column("value_encrypted", sa.Text(), nullable=False),
        sa.Column("host", sa.String(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_workflow_secrets_tenant_id", TABLE, ["tenant_id"])
    op.create_index("ix_workflow_secrets_scope_id", TABLE, ["scope_id"])


def downgrade() -> None:
    op.drop_table(TABLE)
