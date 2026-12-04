"""Users: tokens_valid_after (session revocation)

A staff token issued before this instant no longer authenticates. Stamped on
password set/reset, block and logout. NULL = never revoked, so this is additive
and changes nothing for existing rows. Idempotent on Postgres.

Revision ID: users_tokens_valid_after
Revises: ss_public_link_base
Create Date: 2026-12-01
"""
from alembic import op
import sqlalchemy as sa

import app.models.utc_datetime  # noqa: F401

# <= 32 chars (alembic_version.version_num is VARCHAR(32)).
revision = "users_tokens_valid_after"
down_revision = "ss_public_link_base"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            "ALTER TABLE users "
            "ADD COLUMN IF NOT EXISTS tokens_valid_after TIMESTAMP WITH TIME ZONE NULL"
        )
    else:
        op.add_column(
            "users",
            sa.Column("tokens_valid_after", app.models.utc_datetime.UTCDateTime(), nullable=True),
        )


def downgrade() -> None:
    op.drop_column("users", "tokens_valid_after")
