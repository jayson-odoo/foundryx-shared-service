"""Change-email ceremony requests (plan sprint-2/04 - dual confirmation).

One row per attempt: the OLD mailbox approves (old_token), then the NEW
mailbox proves deliverability (new_token, generated only at approve time);
``users.email`` flips only on the new-side verify. A new request for the
same user cancels prior non-terminal rows.

Tokens are stored like the invite/reset tokens: only the sha256 hash of the
256-bit capability (FOSS-27, ``app/link_tokens.py``); the plaintext columns
hold links issued before the migration only.
"""
import uuid

from sqlalchemy import Column, ForeignKey, String
from sqlalchemy.sql import func
from app.models.utc_datetime import UTCDateTime

from app.database import Base
from app.link_tokens import LinkToken

# Request lifecycle (EXPIRED is implicit - ``expires_at`` is checked at every
# read/redeem; terminal states are written explicitly).
CHANGE_PENDING_OLD = "PENDING_OLD"
CHANGE_PENDING_NEW = "PENDING_NEW"
CHANGE_COMPLETED = "COMPLETED"
CHANGE_CANCELLED = "CANCELLED"


class EmailChangeRequest(Base):
    __tablename__ = "email_change_requests"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    tenant_id = Column(String, nullable=False, index=True)
    user_id = Column(
        String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    # Normalized lowercase at save time.
    new_email = Column(String, nullable=False)

    old_token_legacy = Column("old_token", String, nullable=True, unique=True, index=True)
    old_token_hash = Column(String(64), nullable=True, unique=True, index=True)
    old_token = LinkToken("old_token_hash", "old_token_legacy")
    # Generated only when the old side approves (plan 04 data model).
    new_token_legacy = Column("new_token", String, nullable=True, unique=True, index=True)
    new_token_hash = Column(String(64), nullable=True, unique=True, index=True)
    new_token = LinkToken("new_token_hash", "new_token_legacy")

    status = Column(String, nullable=False, default=CHANGE_PENDING_OLD)

    # The WHOLE request expires (both links share the window).
    expires_at = Column(UTCDateTime(), nullable=False)
    completed_at = Column(UTCDateTime(), nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
