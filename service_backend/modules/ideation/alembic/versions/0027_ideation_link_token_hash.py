"""ideation - FOSS-27: hash stored feedback link tokens

Adds ``*_hash`` (unique) and ``*_enc`` (Fernet-sealed copy: these links are
shown or re-sent again) to ``ideas.status_token`` (the /public/feedback status
page), ``idea_contact_links.token`` (personal board link) and
``idea_share_links.token`` (item share link); makes the plaintext nullable,
backfills the hash in keyset batches so every link already sent keeps working,
and installs triggers that hash anything the old code still writes during a
blue/green deploy. Steps live in ``app/link_tokens_migration.py`` (frozen).

Follow-up release (tracked, not here): seal the legacy plaintext into
``*_enc``, then drop the plaintext columns and the triggers.

Revision ID: 0027_ideation_link_token_hash
Revises: 0026_ideation_merge_heads
Create Date: 2026-12-21
"""
import logging

from alembic import op

revision = "0027_ideation_link_token_hash"
down_revision = "0026_ideation_merge_heads"
branch_labels = None
depends_on = None

SCHEMA = "app_ideation"
logger = logging.getLogger("alembic.foss27")


def _cols():
    from app.link_tokens_migration import TokenColumn

    return [
        TokenColumn("ideas", "status_token", True, False, "ix_app_ideation_ideas_status_token_hash"),
        TokenColumn("idea_contact_links", "token", True, False, "ix_app_ideation_idea_contact_links_token_hash"),
        TokenColumn("idea_share_links", "token", True, False, "ix_app_ideation_idea_share_links_token_hash"),
    ]


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    from app.link_tokens_migration import set_lock_timeout, add_columns, add_indexes, backfill, install_triggers

    set_lock_timeout(bind)  # fail fast instead of queueing requests behind a held lock

    cols = _cols()
    add_columns(bind, SCHEMA, cols)
    done = backfill(bind, SCHEMA, cols)
    add_indexes(bind, SCHEMA, cols)
    install_triggers(bind, SCHEMA, cols)
    logger.info("foss27 ideation backfill (rows, seconds): %s", done)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    from app.link_tokens_migration import downgrade as _down

    _down(bind, SCHEMA, _cols())
