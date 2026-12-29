"""omnichannel - incoming webhook addresses (ecohub-nextjs #1483).

Adds `incoming_webhooks`, one row per workflow that has an address. The table
is new, so there is nothing to backfill. Idempotent guard (inspector check).

Revision ID: 20261228_0300_omni_hooks_in
Revises: 20261228_0200_omni_contact_runs
Create Date: 2026-12-28
"""
from alembic import op
import sqlalchemy as sa

revision = "20261228_0300_omni_hooks_in"
down_revision = "20261228_0200_omni_contact_runs"
branch_labels = None
depends_on = None

SCHEMA = "app_omnichannel"
TABLE = "incoming_webhooks"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE in set(inspector.get_table_names(schema=SCHEMA)):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column(
            "workspace_id",
            sa.String(),
            sa.ForeignKey(f"{SCHEMA}.workspaces.id", name="fk_incoming_webhooks_workspace_id"),
            nullable=False,
        ),
        sa.Column("workflow_id", sa.String(), nullable=False),
        sa.Column("hook_id", sa.String(64), nullable=False),
        sa.Column("secret_encrypted", sa.Text(), nullable=False),
        sa.Column("last_received_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_outcome", sa.String(32), nullable=True),
        sa.Column("last_body_json", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("last_run_id", sa.String(), nullable=True),
        sa.Column("last_contact_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("hook_id", name="uq_incoming_webhooks_hook_id"),
        sa.UniqueConstraint("tenant_id", "workflow_id", name="uq_incoming_webhooks_workflow"),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table(TABLE, schema=SCHEMA)
