"""omnichannel - files uploaded for a workflow's Send message step.

Adds `workflow_files` (ecohub-nextjs #1477). The table is new, so there is
nothing to backfill. Idempotent guard (inspector check).

Revision ID: 20261228_0030_omni_wf_files
Revises: 20261227_1400_omni_host_keys
Create Date: 2026-12-28
"""
from alembic import op
import sqlalchemy as sa

revision = "20261228_0030_omni_wf_files"
down_revision = "20261227_1400_omni_host_keys"
branch_labels = None
depends_on = None

SCHEMA = "app_omnichannel"
TABLE = "workflow_files"


def upgrade() -> None:
    bind = op.get_bind()
    if TABLE in set(sa.inspect(bind).get_table_names(schema=SCHEMA)):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("workspace_id", sa.String(), nullable=True),
        sa.Column("storage_key", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("mime_type", sa.String(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        schema=SCHEMA,
    )
    op.create_index("ix_workflow_files_tenant_id", TABLE, ["tenant_id"], schema=SCHEMA)
    op.create_index("ix_workflow_files_workspace_id", TABLE, ["workspace_id"], schema=SCHEMA)


def downgrade() -> None:
    op.drop_table(TABLE, schema=SCHEMA)
