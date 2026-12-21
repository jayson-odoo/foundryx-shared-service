"""FOSS-27: the stored copy of a mail holds no link token

Adds ``email_outbox.link_enc`` (the link token of a mail still to be sent,
sealed with Fernet) and masks the token in every sent reset / invite / email
change mail, in keyset batches. Failed or cancelled mails (an operator can
retry them) are sealed by the app's housekeeping sweep, which runs on the
dispatcher's first pass and has the key. Steps live in
``app/link_tokens_migration.py`` (frozen). Postgres only.

Revision ID: foss27_outbox_link_mask
Revises: foss27_link_token_hash
Create Date: 2026-12-21
"""
import logging

from alembic import op

# <= 32 chars (alembic_version.version_num is VARCHAR(32)).
revision = "foss27_outbox_link_mask"
down_revision = "foss27_link_token_hash"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.foss27")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    from app.link_tokens_migration import set_lock_timeout, add_outbox_link_column, mask_sent_outbox

    set_lock_timeout(bind)  # fail fast instead of queueing requests behind a held lock

    add_outbox_link_column(bind)
    logger.info("foss27 outbox mask (rows, seconds): %s", mask_sent_outbox(bind))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    from app.link_tokens_migration import drop_outbox_link_column

    drop_outbox_link_column(bind)
