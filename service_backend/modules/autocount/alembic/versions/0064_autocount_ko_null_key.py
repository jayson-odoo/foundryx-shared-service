"""AR knock-off line query survives a NULL :doc_key (SS-KNOCKOFFS-NULL-KEY)

"Test line query" and the Source-tab Save bind ``:doc_key`` NULL; pymssql
inlines it, so the #397 preset's ``SUBSTRING(:doc_key, 4, 20)`` reached SQL
Server as ``SUBSTRING(NULL, 4, 20)`` and raised Msg 8116. The preset key is now
``CAST(:doc_key AS nvarchar(40))`` inside LEFT and SUBSTRING, and TRY_CAST is
CAST. This migration runs ``backfill_ar_knockoffs_null_key_line_query``
(``modules/autocount/backfill.py``) for every ``ar_knockoffs`` task across every
tenant: a ``lineQuery`` byte-identical to the frozen #397 text is rewritten; a
hand-edited query is left untouched with one WARNING.

Pure DATA, no column added; does not commit (Alembic's transaction owns that).

Revision ID: 0064_autocount_ko_null_key   (26 chars <= 32)
Revises: 0063_autocount_gl_ar_notes
Create Date: 2026-12-09
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_ar_knockoffs_null_key_line_query

revision: str = "0064_autocount_ko_null_key"
down_revision: Union[str, Sequence[str], None] = "0063_autocount_gl_ar_notes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_ar_knockoffs_null_key_line_query(bind, schema="app_autocount")


def downgrade() -> None:
    # A rewritten query is ordinary operator-editable state once written.
    pass
