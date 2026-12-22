"""FOSS-27: hash stored link tokens (invite/reset, email change, document share)

Adds ``*_hash`` (unique) to every link-token column and ``token_enc`` to
``file_shares`` (the share dialog shows the link again), makes the plaintext
columns nullable, backfills the hash in keyset batches so every link already
sent keeps working, clears the plaintext of the mailed-once tokens
(``invite_tokens``, ``email_change_requests``), and installs triggers that hash
anything the old code still writes during a blue/green deploy. Steps live in
``app/link_tokens_migration.py`` (frozen). Postgres only (SQLite tests use
create_all).

Follow-up release (tracked, not here): seal ``file_shares.token`` into
``token_enc``, then drop the plaintext columns and the triggers.

Revision ID: foss27_link_token_hash
Revises: users_tokens_valid_after
Create Date: 2026-12-21
"""
import logging

from alembic import op

# <= 32 chars (alembic_version.version_num is VARCHAR(32)).
revision = "foss27_link_token_hash"
down_revision = "users_tokens_valid_after"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.foss27")


def _cols():
    from app.link_tokens_migration import TokenColumn

    return [
        TokenColumn("invite_tokens", "token", False, True, "ix_invite_tokens_token_hash"),
        TokenColumn("email_change_requests", "old_token", False, True, "ix_email_change_requests_old_token_hash"),
        TokenColumn("email_change_requests", "new_token", False, True, "ix_email_change_requests_new_token_hash"),
        TokenColumn("file_shares", "token", True, False, "ix_file_shares_token_hash"),
    ]


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    from app.link_tokens_migration import set_lock_timeout, add_columns, add_indexes, backfill, install_triggers

    set_lock_timeout(bind)  # fail fast instead of queueing requests behind a held lock

    cols = _cols()
    add_columns(bind, None, cols)
    done = backfill(bind, None, cols)
    add_indexes(bind, None, cols)
    install_triggers(bind, None, cols)
    logger.info("foss27 core backfill (rows, seconds): %s", done)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    from app.link_tokens_migration import downgrade as _down

    _down(bind, None, _cols())
