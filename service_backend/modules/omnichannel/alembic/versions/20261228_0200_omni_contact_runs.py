"""omnichannel - which chat a run belongs to (ecohub-nextjs #1479).

Adds `contact_runs`. Runs created before this revision have no row, so they are
never listed or stopped: no saved definition has "Stop when" yet, and there is
nothing to backfill. Idempotent guard (inspector check).

Revision ID: 20261228_0200_omni_contact_runs
Revises: 20261228_0100_omni_host_events
Create Date: 2026-12-28
"""
from alembic import op
import sqlalchemy as sa

revision = "20261228_0200_omni_contact_runs"
down_revision = "20261228_0100_omni_host_events"
branch_labels = None
depends_on = None

SCHEMA = "app_omnichannel"
TABLE = "contact_runs"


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
            sa.ForeignKey(f"{SCHEMA}.workspaces.id", name="fk_contact_runs_workspace_id"),
            nullable=False,
        ),
        sa.Column("contact_id", sa.String(), nullable=False),
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("workflow_id", sa.String(), nullable=False),
        sa.Column("stop_reason", sa.Text(), nullable=True),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("run_id", name="uq_contact_runs_run_id"),
        sa.UniqueConstraint("tenant_id", "workflow_id", "request_id", name="uq_contact_runs_request"),
        schema=SCHEMA,
    )
    op.create_index("ix_contact_runs_contact", TABLE, ["tenant_id", "contact_id"], schema=SCHEMA)


def downgrade() -> None:
    op.drop_table(TABLE, schema=SCHEMA)
