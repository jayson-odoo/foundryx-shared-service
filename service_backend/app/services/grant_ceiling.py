"""Grant ceiling - the ONE rule for "you can't hand out access you don't hold".

Same subset rule the impersonation guard applies
(``impersonation_service.start``: target keys ⊆ caller keys), reused by every
path that grants or redirects access:

- role create/update: keys ADDED to a role must be held by the caller,
- role assign / user create+update roleIds: a role newly given to a user must
  carry only keys the caller holds,
- an admin email change: the target's keys must be a subset of the caller's
  (re-pointing the mailbox of a stronger account hands its reset link away).

``caller_keys=None`` means a trusted in-process call (seed, tests) with no HTTP
caller - every router passes the effective user's keys explicitly.
"""
from typing import Iterable, Optional, Set

from app.models.role import Role


class GrantExceedsCaller(Exception):
    """The requested grant would give access the caller does not hold."""


GRANT_EXCEEDS_CALLER_DETAIL = "You can only grant permissions you already have."


def role_keys(roles: Iterable[Role]) -> Set[str]:
    keys: Set[str] = set()
    for role in roles:
        for perm in role.permissions:
            keys.add(perm.key)
    return keys


def ensure_within(caller_keys: Optional[Set[str]], keys: Iterable[str]) -> None:
    """Raise :class:`GrantExceedsCaller` unless ``keys`` ⊆ ``caller_keys``."""
    if caller_keys is None:
        return
    if not set(keys) <= caller_keys:
        raise GrantExceedsCaller()
