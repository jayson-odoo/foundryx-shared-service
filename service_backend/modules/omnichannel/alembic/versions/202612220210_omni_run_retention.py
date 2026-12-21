"""omnichannel - run retention per workspace.

Adds `workspace_workflow_settings`: one row per workspace holding the number of
days its workflow runs are kept (set through the workspace API key). The core
`workflow_settings` row is per tenant, and one tenant can hold several
workspaces, so a key's value is stored here and applies only to the workflows
that workspace owns. No row keeps the tenant-wide window. The table is new, so
there is nothing to backfill, and creating it takes no lock on an existing table
beyond the foreign-key reference (online-safe). Idempotent guard (inspector
check), same style as `0033_omni_connect_sessions`. Revision id <= 32 chars.

Revision ID: 202612220210_omni_run_retention
Revises: 0033_omni_connect_sessions
Create Date: 2026-12-22
"""
from alembic import op
import sqlalchemy as sa

revision = "202612220210_omni_run_retention"
down_revision = "0033_omni_connect_sessions"
branch_labels = None
depends_on = None

SCHEMA = "app_omnichannel"
TABLE = "workspace_workflow_settings"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE in set(inspector.get_table_names(schema=SCHEMA)):
        return
    op.create_table(
        TABLE,
        sa.Column(
            "workspace_id",
            sa.String(),
            sa.ForeignKey(
                f"{SCHEMA}.workspaces.id", name="fk_workspace_workflow_settings_workspace_id"
            ),
            primary_key=True,
        ),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("run_retention_days", sa.Integer(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_workspace_workflow_settings_tenant_id",
        TABLE,
        ["tenant_id"],
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table(TABLE, schema=SCHEMA)
