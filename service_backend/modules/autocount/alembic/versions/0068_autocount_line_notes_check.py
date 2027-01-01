"""SO and PO line checks also read the line notes (PO-FURTHER-DESC)

Runs ``backfill_line_notes_fingerprint`` (``modules/autocount/backfill.py``)
across every tenant: a task still on the preset line check moves to the text that
reads ``FurtherDescription``, and its stored checks are deleted so the next run
seeds them instead of re-sending every document. A hand-edited check is left alone.

Pure DATA, no column added; does not commit (Alembic's transaction owns that).

Revision ID: 0068_autocount_line_notes_check   (31 chars <= 32)
Revises: 0067_autocount_customer_limits
Create Date: 2026-12-30
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_line_notes_fingerprint

revision: str = "0068_autocount_line_notes_check"
down_revision: Union[str, Sequence[str], None] = "0067_autocount_customer_limits"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_line_notes_fingerprint(bind, schema="app_autocount")


def downgrade() -> None:
    # A rewritten query is ordinary operator-editable state once written.
    pass
