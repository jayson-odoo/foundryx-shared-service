"""GL journal lines feed carries 520 from A/R credit / debit notes (SS-GL-FEED-520)

AutoCount posts 520 Discount Allowed only on standalone A/R credit notes
(``GLDTL.SourceType = 'RC'``; debit notes ``RD``), which the JE-only feed never
read. This migration runs ``backfill_gl_journal_ar_notes``
(``modules/autocount/backfill.py``) for every ``gl_journal_lines`` task across
every tenant: stored queries still on the stock 0.32.0 texts move onto the
JE + RC + RD preset, and every task gets the ``note_account_prefixes`` header
row (``"520"``) and the ``source_type`` line row. A hand-edited task keeps its
queries with one WARNING.

Pure DATA, no column added; does not commit (Alembic's transaction owns that).

Revision ID: 0062_autocount_gl_ar_notes   (26 chars <= 32)
Revises: 0061_autocount_spo_shipinfo
Create Date: 2026-12-08
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_gl_journal_ar_notes

revision: str = "0062_autocount_gl_ar_notes"
down_revision: Union[str, Sequence[str], None] = "0061_autocount_spo_shipinfo"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_gl_journal_ar_notes(bind, schema="app_autocount")


def downgrade() -> None:
    # A rewritten query / added row is ordinary operator-editable state once written.
    pass
