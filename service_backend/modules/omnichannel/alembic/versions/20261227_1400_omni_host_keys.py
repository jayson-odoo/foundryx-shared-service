"""omnichannel - host connections registered by one workspace API key.

Adds `host_key_connections`: the address a test server registers for the
automations made with its own key (ecohub-nextjs #1471). The table is new, so
there is nothing to backfill and an existing workspace keeps calling its
`host_connections` address. Idempotent guard (inspector check).

Revision ID: 20261227_1400_omni_host_keys
Revises: 20261222_1258_omni_merge_heads
Create Date: 2026-12-27
"""
from alembic import op
import sqlalchemy as sa

revision = "20261227_1400_omni_host_keys"
down_revision = "20261222_1258_omni_merge_heads"
branch_labels = None
depends_on = None

SCHEMA = "app_omnichannel"
TABLE = "host_key_connections"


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
            sa.ForeignKey(f"{SCHEMA}.workspaces.id", name="fk_host_key_connections_workspace_id"),
            nullable=False,
        ),
        sa.Column("api_key_id", sa.String(), nullable=False),
        sa.Column("url", sa.String(), nullable=True),
        sa.Column("secret_encrypted", sa.Text(), nullable=True),
        sa.Column("actions_json", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("api_key_id", name="uq_host_key_connections_key"),
        schema=SCHEMA,
    )
    op.create_index("ix_host_key_connections_tenant_id", TABLE, ["tenant_id"], schema=SCHEMA)
    op.create_index("ix_host_key_connections_workspace_id", TABLE, ["workspace_id"], schema=SCHEMA)


def downgrade() -> None:
    op.drop_table(TABLE, schema=SCHEMA)
