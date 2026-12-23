"""User-management admin guards (FOSS-25, REG5-R20 pen test).

Two rules, ONE place, used by every path that blocks, trashes or re-roles a
user (``UserService.update`` / ``trash``, ``RoleService.remove_user``, the user
importer and the deferred ``users.trash`` handler):

1. **Target ceiling** - a caller may only block / trash / change the roles of a
   user whose permission set is a subset of the caller's own. Same subset rule
   as ``grant_ceiling.ensure_within`` (impersonation, role grants): a user
   manager must not be able to lock out or strip someone stronger.
2. **Last active Admin** - a tenant keeps at least one ACTIVE, untrashed user
   holding its system Admin role (``Platform Admin`` on the platform tenant).
   An action that would leave none is refused, whoever asks.

``caller_keys=None`` = a trusted in-process call (seed, tests), as in
``grant_ceiling``; the last-Admin rule applies regardless.
"""
from typing import Iterable, Optional, Set

from sqlalchemy.orm import Session

from app.models.role import Role
from app.models.tenant import PLATFORM_TENANT_ID
from app.models.user import User, UserStatus
from app.services.grant_ceiling import GrantExceedsCaller, role_keys


class TargetOutranksCaller(GrantExceedsCaller):
    """The target user holds permissions the caller does not."""


TARGET_OUTRANKS_CALLER_DETAIL = (
    "You can only change users whose permissions you also have."
)


class LastAdminRemoval(Exception):
    """The change would leave the tenant without an active Admin."""


LAST_ADMIN_DETAIL = "A tenant needs at least one active Admin."

# Seeded system roles that administer a tenant (``seed.ROLES`` / ``seed.PLATFORM_ADMIN_ROLE``).
TENANT_ADMIN_ROLE_NAME = "Admin"
PLATFORM_ADMIN_ROLE_NAME = "Platform Admin"


def admin_role_name(tenant_id: str) -> str:
    return PLATFORM_ADMIN_ROLE_NAME if tenant_id == PLATFORM_TENANT_ID else TENANT_ADMIN_ROLE_NAME


def is_admin_role(role: Role) -> bool:
    return bool(role.is_system) and role.name == admin_role_name(role.tenant_id)


def holds_active_admin(user: User) -> bool:
    return (
        user.status == UserStatus.ACTIVE.value
        and not user.is_trashed
        and any(is_admin_role(r) for r in user.roles)
    )


def ensure_target_within(caller_keys: Optional[Set[str]], target: User) -> None:
    """Raise :class:`TargetOutranksCaller` unless the target's keys ⊆ the caller's."""
    if caller_keys is None:
        return
    if not role_keys(target.roles) <= caller_keys:
        raise TargetOutranksCaller()


def ensure_role_change_within(
    caller_keys: Optional[Set[str]],
    role: Role,
    holders: Iterable[User],
    new_keys: Optional[Set[str]],
) -> None:
    """A role edit (``new_keys``) or delete (``new_keys=None``) takes keys away
    from every holder at once. Refuse it when a holder who actually LOSES a key
    holds permissions the caller does not (same subset rule, applied per
    holder). A holder who keeps every key through another role is untouched."""
    if caller_keys is None:
        return
    for user in holders:
        before = role_keys(user.roles)
        others = role_keys([r for r in user.roles if r.id != role.id])
        after = others | (new_keys or set())
        if (before - after) and not before <= caller_keys:
            raise TargetOutranksCaller()


def ensure_admin_remains(db: Session, tenant_id: str, losing: Iterable[str]) -> None:
    """Raise :class:`LastAdminRemoval` when every active Admin of the tenant
    is in ``losing`` (the ids that stop being an active Admin)."""
    from app.repositories.user_repository import UserRepository

    losing_ids = set(losing)
    if not losing_ids:
        return
    admins = UserRepository(db).active_admin_ids(tenant_id, admin_role_name(tenant_id))
    if admins and admins <= losing_ids:
        raise LastAdminRemoval()
