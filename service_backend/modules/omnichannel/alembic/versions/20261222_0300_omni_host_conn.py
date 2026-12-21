"""omnichannel - host connections for the signed host workflow step.

Adds `host_connections`: one row per workspace holding the host app's https
endpoint, the Fernet-encrypted per-workspace signing secret and the typed
actions the host declares. The table is new, so there is nothing to backfill,
and creating it takes no lock on an existing table beyond the foreign key to
`workspaces`. Idempotent guard (inspector check), same style as
`0033_omni_connect_sessions`. Revision id <= 32 chars.

Revision ID: 20261222_0300_omni_host_conn
Revises: 0033_omni_connect_sessions
Create Date: 2026-12-22
"""
from alembic import op
import sqlalchemy as sa

revision = "20261222_0300_omni_host_conn"
down_revision = "0033_omni_connect_sessions"
branch_labels = None
depends_on = None

SCHEMA = "app_omnichannel"
TABLE = "host_connections"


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
            sa.ForeignKey(f"{SCHEMA}.workspaces.id", name="fk_host_connections_workspace_id"),
            nullable=False,
        ),
        sa.Column("url", sa.String(), nullable=False),
        sa.Column("secret_encrypted", sa.Text(), nullable=False),
        sa.Column("actions_json", sa.JSON(none_as_null=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("workspace_id", name="uq_host_connections_workspace"),
        schema=SCHEMA,
    )
    op.create_index("ix_host_connections_tenant_id", TABLE, ["tenant_id"], schema=SCHEMA)


def downgrade() -> None:
    op.drop_table(TABLE, schema=SCHEMA)
