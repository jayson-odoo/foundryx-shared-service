"""GL line query survives a NULL :doc_key (SS-GL-JOURNALS-FEED urgent fix)

"Test line query" and saving the Source tab bind ``:doc_key`` NULL, and SQL
Server raises error 241 on ``CAST(CONCAT(NULL, '-01') AS date)``. The preset
month bounds are now ``TRY_CONVERT(date, CONCAT(:doc_key, '-01'), 23)``.
Existing tasks keep a STORED ``lineQuery``, so this migration runs
``backfill_gl_journal_null_safe_line_query`` (``modules/autocount/backfill.py``)
for every ``gl_journal_lines`` ``ac_entity_config`` row across every tenant: a
``lineQuery`` byte-identical to the frozen 0058-era text is rewritten; a
customised query is left untouched with one WARNING naming the task.

Pure DATA, no column added; does not commit (Alembic's transaction owns that).

Revision ID: 0059_autocount_gl_null_key   (27 chars <= 32)
Revises: 0058_autocount_gl_prefixes
Create Date: 2026-12-07
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_gl_journal_null_safe_line_query

revision: str = "0059_autocount_gl_null_key"
down_revision: Union[str, Sequence[str], None] = "0058_autocount_gl_prefixes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_gl_journal_null_safe_line_query(bind, schema="app_autocount")


def downgrade() -> None:
    # A rewritten query is ordinary operator-editable state once written.
    pass
