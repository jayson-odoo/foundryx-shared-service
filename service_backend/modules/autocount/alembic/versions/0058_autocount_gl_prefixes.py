"""GL journal account prefixes are a mapping row (SS-GL-JOURNALS-FEED B)

The sales / return account prefixes (500, 510) used to live in the three GL
preset queries. They are now the ``account_prefixes`` header mapping row and
the record keeps the matching lines in Python. Existing tasks keep STORED
queries, so this migration runs ``backfill_gl_journal_account_prefixes``
(``modules/autocount/backfill.py``) for every ``gl_journal_lines``
``ac_entity_config`` row across every tenant: queries byte-identical to the
frozen part-A texts are rewritten without the account text and the row
(default ``"500,510"``, so the net figure does not move) is added; a
customised task is left untouched with one WARNING naming it.

Pure DATA, no column added; does not commit (Alembic's transaction owns that).

Revision ID: 0058_autocount_gl_prefixes   (26 chars <= 32)
Revises: 0057_autocount_so_modified_by
Create Date: 2026-12-07
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_gl_journal_account_prefixes

revision: str = "0058_autocount_gl_prefixes"
down_revision: Union[str, Sequence[str], None] = "0057_autocount_so_modified_by"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_gl_journal_account_prefixes(bind, schema="app_autocount")


def downgrade() -> None:
    # A rewritten query and an added row are ordinary operator-editable state
    # once written - nothing to reverse (same posture as 0055).
    pass
