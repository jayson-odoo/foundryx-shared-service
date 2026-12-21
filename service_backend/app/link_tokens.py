"""Bearer link tokens stored hashed (FOSS-27).

A link token (password reset, invite, email change, document share, feedback
board / share / status page) IS the credential: whoever holds the URL acts.
So the database never stores the URL value:

- ``token_hash`` = sha256 hex of the token. Every lookup compares hashes, so a
  leaked database or backup yields no working link.
- ``token_enc`` (only for links shown again later, such as a share dialog or a
  re-sent board link) = the token sealed with Fernet (``app/secrets.py``). The
  key lives outside the database, so a dump alone still yields nothing.
- the old plaintext column stays readable (links issued before the migration
  were backfilled with their hash and keep working) and is never written
  again. Nulling it is a follow-up release (plan
  ``documentation/plans/security/foss-27-token-hardening.md``).

``LinkToken`` is the one descriptor every model uses, so call sites keep their
attribute name (``row.token``, ``idea.status_token``):

    token_legacy = Column("token", String, nullable=True, unique=True)
    token_hash = Column(String(64), nullable=True, unique=True, index=True)
    token_enc = Column(Text, nullable=True)
    token = LinkToken("token_hash", "token_legacy", enc_attr="token_enc")

    row.token = raw                         # writes the hash (+ sealed copy)
    row.token                               # raw of this request, else unsealed, else legacy
    db.query(M).filter(M.token.matches(raw))  # lookup by hash
"""
from __future__ import annotations

import hashlib
import re
import secrets
from typing import Any, Optional

from cryptography.fernet import InvalidToken
from sqlalchemy import false

from app.config import settings
from app.secrets import decrypt_secret, encrypt_secret

_SEAL_KEY = "t"


def new_token(nbytes: int = 32) -> str:
    """A fresh URL-safe link token (256 bits by default)."""
    return secrets.token_urlsafe(nbytes)


_TOKEN_PARAM = re.compile(r"(token=)[^&#\s]+")


def mask_link_token(link: str) -> str:
    """``link`` with any ``token=`` value replaced by ``***`` (for logs)."""
    return _TOKEN_PARAM.sub(r"\1***", link or "")


# The stored copy of a mail (``email_outbox``) never holds a link token: the
# token is replaced by this placeholder and kept sealed in ``link_enc`` until
# the dispatcher has sent it. Same text as the migration's mask of old rows.
OUTBOX_TOKEN_PLACEHOLDER = "link-token-hidden"
# A link token is ``secrets.token_urlsafe``: only these characters. Strict, so
# masking a body never eats the HTML around the link.
_TOKEN_VALUE = re.compile(r"(?<![A-Za-z0-9_])token=([A-Za-z0-9_\-]+)")


def link_token_of(link: str) -> Optional[str]:
    """The ``token=`` value of ``link``, or None."""
    m = _TOKEN_VALUE.search(link or "")
    return m.group(1) if m else None


def hide_token(body: str, raw: str) -> str:
    """``body`` with every occurrence of ``raw`` replaced by the placeholder."""
    return (body or "").replace(raw, OUTBOX_TOKEN_PLACEHOLDER) if raw else body


def show_token(body: str, raw: str) -> str:
    """Inverse of ``hide_token``: put ``raw`` back for the send only."""
    return (body or "").replace(OUTBOX_TOKEN_PLACEHOLDER, raw)


def mask_body_tokens(body: str) -> str:
    """Every ``token=`` value in ``body`` replaced by the placeholder (stored
    copies written before FOSS-27, which kept the raw token)."""
    return _TOKEN_VALUE.sub("token=" + OUTBOX_TOKEN_PLACEHOLDER, body or "")


def hash_token(raw: str) -> str:
    """sha256 hex of a link token: what is stored and looked up."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class LinkTokenError(Exception):
    """A link that must be shown again cannot be sealed or read back: fail
    closed (never a plaintext write, never a silently broken link). Mapped to a
    503 with ``message`` by ``app/main.py``."""

    message = "Links cannot be created or shown right now: the link encryption key is not configured."


class LinkTokenKeyMissing(LinkTokenError):
    pass


class LinkTokenUnreadable(LinkTokenError):
    message = (
        "This link can no longer be shown: the link encryption key changed. "
        "The link itself still works; create a new link to share it again."
    )


def seal(raw: str) -> str:
    """Fernet-seal a link token that must be shown again later. Refuses
    without a configured ``FERNET_KEY``: an ephemeral per-process key would
    make every sealed link unreadable after a restart."""
    if not settings.fernet_key:
        raise LinkTokenKeyMissing()
    return encrypt_secret({_SEAL_KEY: raw})


def unseal(sealed: Optional[str]) -> Optional[str]:
    """The sealed token; ``None`` when nothing is sealed. Raises
    ``LinkTokenUnreadable`` when a sealed copy exists but cannot be read
    (wrong or missing key): never falls back to anything else."""
    if not sealed:
        return None
    if not settings.fernet_key:
        raise LinkTokenUnreadable()
    try:
        value = decrypt_secret(sealed).get(_SEAL_KEY)
    except (InvalidToken, ValueError, TypeError, AttributeError):
        raise LinkTokenUnreadable() from None
    if not isinstance(value, str) or not value:
        raise LinkTokenUnreadable()
    return value


class LinkToken:
    """Model descriptor for a hashed-at-rest link token (see module docstring)."""

    def __init__(self, hash_attr: str, legacy_attr: str, *, enc_attr: Optional[str] = None):
        self.hash_attr = hash_attr
        self.legacy_attr = legacy_attr
        self.enc_attr = enc_attr
        self.owner: Any = None
        self.cache = ""

    def __set_name__(self, owner: Any, name: str) -> None:
        self.owner = owner
        self.cache = f"_{name}_raw"

    def __get__(self, obj: Any, owner: Any = None) -> Any:
        if obj is None:
            return self
        raw = obj.__dict__.get(self.cache)
        if raw:
            return raw
        if self.enc_attr:
            sealed = getattr(obj, self.enc_attr)
            if sealed:
                return unseal(sealed)  # raises LinkTokenUnreadable, never falls back
        return getattr(obj, self.legacy_attr)

    def __set__(self, obj: Any, raw: Optional[str]) -> None:
        # Seal first: a missing key raises before anything is written.
        sealed = seal(raw) if (raw and self.enc_attr) else None
        obj.__dict__[self.cache] = raw or None
        setattr(obj, self.hash_attr, hash_token(raw) if raw else None)
        if self.enc_attr:
            setattr(obj, self.enc_attr, sealed)
        setattr(obj, self.legacy_attr, None)

    def matches(self, raw: Optional[str]) -> Any:
        """SQL filter: the row whose stored hash is the hash of ``raw``.

        An equality lookup on the hash is not a timing oracle for the token:
        the attacker controls the preimage, never the compared digest."""
        column = getattr(self.owner, self.hash_attr)
        if not raw:
            return false()
        return column == hash_token(raw)
