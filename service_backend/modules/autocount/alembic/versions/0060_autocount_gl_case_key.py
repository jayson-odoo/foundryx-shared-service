"""GL line query uses no TRY_ functions (SS-GL-JOURNALS-FEED prod fix 2)

0059's ``TRY_CONVERT(date, CONCAT(:doc_key, '-01'), 23)`` raised SQL Server
error 195 on an AutoCount database below compatibility level 110. The preset
month bounds are now
``CASE WHEN :doc_key IS NULL THEN NULL ELSE CAST(CONCAT(:doc_key, '-01') AS date) END``.
This migration runs ``backfill_gl_journal_case_key_line_query``
(``modules/autocount/backfill.py``) for every ``gl_journal_lines`` task across
every tenant: a ``lineQuery`` byte-identical to the frozen 0059 text is
rewritten; a hand-edited query is left untouched with one WARNING.

Pure DATA, no column added; does not commit (Alembic's transaction owns that).

Revision ID: 0060_autocount_gl_case_key   (26 chars <= 32)
Revises: 0059_autocount_gl_null_key
Create Date: 2026-12-07
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_gl_journal_case_key_line_query

revision: str = "0060_autocount_gl_case_key"
down_revision: Union[str, Sequence[str], None] = "0059_autocount_gl_null_key"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_gl_journal_case_key_line_query(bind, schema="app_autocount")


def downgrade() -> None:
    # A rewritten query is ordinary operator-editable state once written.
    pass
