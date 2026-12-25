"""ideation - the trace a Feedback uninstall leaves (FOSS-24 backfill)

Create ``app_ideation.feedback_uninstalls`` (one row per tenant that
uninstalled Feedback). Bootstrap's backfill never reinstalls Feedback for a
tenant listed here; installing Feedback again removes the row. Idempotent
(``CREATE TABLE IF NOT EXISTS``); the same table lands via ``create_all`` in
the module's install. Postgres-only DDL, a no-op on the SQLite test engine.

Uninstalls done before this revision left no trace.

Revision ID: 0028_ideation_uninstall_trace
Revises: 0027_ideation_link_token_hash
Create Date: 2026-12-22
"""
from alembic import op
from sqlalchemy import text

revision = "0028_ideation_uninstall_trace"
down_revision = "0027_ideation_link_token_hash"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    from modules.ideation.db import IDEATION_SCHEMA

    bind.execute(
        text(
            f'CREATE TABLE IF NOT EXISTS "{IDEATION_SCHEMA}".feedback_uninstalls ('
            "  tenant_id VARCHAR PRIMARY KEY,"
            "  uninstalled_at TIMESTAMPTZ NOT NULL"
            ")"
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    from modules.ideation.db import IDEATION_SCHEMA

    bind.execute(text(f'DROP TABLE IF EXISTS "{IDEATION_SCHEMA}".feedback_uninstalls'))
