"""Idempotent seed: statuses + tenants (default + platform) + permission
catalog + roles (+ demo users, non-prod opt-in only).

Shared by scripts/bootstrap_db.py (canonical) and scripts/init_db.py. Safe to
run repeatedly - every step checks for existing rows first. The permission
catalog is synced from the core + platform CSVs (core = "module zero",
plan 03 §4; platform = operator keys, plan 07 §5).

Grant model (plan 08 §5): a tenant Admin holds the core keys + the keys of
modules INSTALLED for that tenant (AppStoreService grants/revokes on
install/uninstall); the platform tenant's Platform Admin holds the full
catalog including platform keys.
"""
import secrets
from typing import Dict, List, Optional, Tuple

from sqlalchemy.orm import Session
from sqlalchemy.sql import func

from app.config import settings
from app.models import (
    DEFAULT_TENANT_ID,
    DEFAULT_TENANT_NAME,
    DEFAULT_TENANT_SLUG,
    PLATFORM_TENANT_ID,
    PLATFORM_TENANT_NAME,
    PLATFORM_TENANT_SLUG,
    Role,
    Status,
    StatusTransition,
    Tenant,
    TENANT_ENTITY,
    TENANT_STATUS_ACTIVE,
    TENANT_STATUS_IDS,
    TENANT_STATUS_SEED,
    TENANT_TRANSITION_SEED,
    User,
    UserStatus,
)
from app.repositories.permission_repository import PermissionRepository
from app.security import hash_password
from app.services.permission_service import PLATFORM_MODULE, PermissionService

# (name, description) - all seeded roles are system (protected from deletion).
SEED_ROLES: List[Tuple[str, str]] = [
    ("Admin", "Full system access with all permissions"),
    ("Event Manager", "Plan and run events end to end"),
    ("Coordinator", "Coordinate event logistics and schedules"),
    ("Vendor Manager", "Manage vendors and procurement"),
    ("Finance", "Manage billing, invoicing and financial reports"),
    ("Member", "Standard member access"),
    ("Viewer", "Read-only access to dashboards and reports"),
]

# (email, name, [role names]) - all ACTIVE under the default tenant. Created
# only when demo seeding is enabled (``demo_user_seeding_enabled``); there are
# deliberately no passwords here - see ``_resolve_seed_password``.
SEED_USERS = [
    ("demo@example.com", "Demo User", ["Admin"]),
    ("demo@kt.com", "KT Demo", ["Member"]),
    ("admin@foundryx.com", "Admin User", ["Admin"]),
    ("manager@foundryx.com", "Event Manager", ["Event Manager"]),
    ("staff@foundryx.com", "Event Staff", ["Coordinator", "Member"]),
]

# The dev operator login (non-prod opt-in only, like SEED_USERS).
PLATFORM_ADMIN_EMAIL = "platform@example.com"
PLATFORM_ADMIN_NAME = "Platform Operator"
PLATFORM_ADMIN_ROLE = "Platform Admin"


def seed_statuses(db: Session) -> None:
    """Tenant lifecycle system rows - platform defaults (tenant NULL).

    Behavior = trait flags (sprint-2/01 D2); ``category`` stays populated as
    the cosmetic uppercase-key mirror the wire/filters still display. Flags
    are re-asserted on every seed (idempotent backfill for create_all DBs).
    """
    existing = {
        s.id: s for s in db.query(Status).filter(Status.entity_type == TENANT_ENTITY).all()
    }
    for status_id, key, label, color, sort_order, flags in TENANT_STATUS_SEED:
        row = existing.get(status_id)
        if row is None:
            row = Status(
                id=status_id,
                entity_type=TENANT_ENTITY,
                key=key,
                category=key.upper(),
                label=label,
                color=color,
                sort_order=sort_order,
                is_system=True,
                tenant_id=None,
            )
            db.add(row)
        # Trait flags are the machine semantics - always converge them.
        for flag, value in flags.items():
            setattr(row, flag, value)
    db.flush()


def seed_tenant_transitions(db: Session) -> None:
    """Default tenant lifecycle edge graph (sprint-2/01) - platform-owned.

    active→suspended (Suspend), suspended→active (Reactivate),
    active/suspended→archived (Archive), archived→active (Restore -
    sprint-2/02 revision; hard purge stays BL-035, not a transition).
    """
    existing = {
        t.id
        for t in db.query(StatusTransition)
        .filter(StatusTransition.entity_type == TENANT_ENTITY)
        .all()
    }
    for transition_id, from_cat, to_cat, label, sort_order in TENANT_TRANSITION_SEED:
        if transition_id in existing:
            continue
        db.add(
            StatusTransition(
                id=transition_id,
                entity_type=TENANT_ENTITY,
                tenant_id=None,
                from_status_id=TENANT_STATUS_IDS[from_cat],
                to_status_id=TENANT_STATUS_IDS[to_cat],
                label=label,
                sort_order=sort_order,
            )
        )
    db.flush()


def _ensure_tenant(db: Session, tenant_id: str, name: str, slug: str, is_platform: bool) -> None:
    if db.query(Tenant).filter(Tenant.id == tenant_id).first():
        return
    db.add(
        Tenant(
            id=tenant_id,
            name=name,
            slug=slug,
            status_id=TENANT_STATUS_IDS[TENANT_STATUS_ACTIVE],
            is_platform=is_platform,
        )
    )
    db.flush()


def seed_default_tenant(db: Session) -> None:
    _ensure_tenant(db, DEFAULT_TENANT_ID, DEFAULT_TENANT_NAME, DEFAULT_TENANT_SLUG, False)


def seed_platform_tenant(db: Session) -> None:
    _ensure_tenant(db, PLATFORM_TENANT_ID, PLATFORM_TENANT_NAME, PLATFORM_TENANT_SLUG, True)


def seed_permissions(db: Session) -> None:
    """Sync the core + platform permission catalogs from the bundled CSVs."""
    service = PermissionService(db)
    service.sync_core()
    service.sync_platform()


def tenant_admin_grant(db: Session, tenant_id: str):
    """What a tenant Admin holds (plan 08 §5): core keys + keys of modules
    INSTALLED for that tenant. Platform keys stay operator-only (plan 07 §5);
    uninstalled modules' keys are granted by AppStoreService on install."""
    from app.repositories.module_repository import ModuleRepository
    from app.services.permission_service import CORE_MODULE

    allowed_modules = {CORE_MODULE} | ModuleRepository(db).installed_module_names(tenant_id)
    return [
        p
        for p in PermissionRepository(db).list_all()
        if p.module != PLATFORM_MODULE and p.module in allowed_modules
    ]


def seed_tenant_roles(db: Session, tenant_id: str) -> Dict[str, Role]:
    """Seed the standard system roles for ONE tenant (idempotent).

    Reused by provisioning (plan 07 §7) - a new tenant gets the same role set
    the default tenant does, with Admin granted core + installed-module keys
    (a fresh tenant has no modules installed → core only, plan 08 §5).
    """
    existing = {
        r.name: r for r in db.query(Role).filter(Role.tenant_id == tenant_id).all()
    }
    for name, description in SEED_ROLES:
        role = existing.get(name)
        if role is None:
            role = Role(
                tenant_id=tenant_id,
                name=name,
                description=description,
                is_system=True,
            )
            db.add(role)
            existing[name] = role
        else:
            # Backfill on re-seed (e.g. after the RBAC migration added columns).
            if role.description is None:
                role.description = description
            role.is_system = True
    db.flush()

    # Admin holds the core keys + installed-module keys (plan 08 §5).
    existing["Admin"].permissions = tenant_admin_grant(db, tenant_id)
    db.flush()
    return existing


def seed_roles(db: Session) -> Dict[str, Role]:
    return seed_tenant_roles(db, DEFAULT_TENANT_ID)


def sweep_tenant_admin_grants(db: Session) -> None:
    """Re-compute the Admin grant for EVERY non-platform tenant (DoD #4).

    ``seed_roles`` only re-grants DEFAULT, so a new core permission (e.g.
    ``numbering.read/manage``) never reaches the Admin role of tenants
    provisioned BEFORE the slice that added it. This idempotent sweep - run on
    every bootstrap/init, AFTER the permission catalog is synced - closes that
    gap. Platform tenant excluded (its Platform Admin holds the full catalog via
    ``seed_platform_admin``)."""
    tenants = db.query(Tenant).filter(Tenant.is_platform.is_(False)).all()
    for tenant in tenants:
        admin = (
            db.query(Role)
            .filter(Role.tenant_id == tenant.id, Role.name == "Admin")
            .first()
        )
        if admin is None:
            continue
        admin.permissions = tenant_admin_grant(db, tenant.id)
    db.flush()


# Environments where demo seeding may run (allowlist - an unknown/misspelt
# environment such as "staging" or "prd" never seeds users).
DEMO_SEED_ENVIRONMENTS = frozenset({"development", "dev", "local", "test"})


def demo_user_seeding_enabled() -> bool:
    """Login accounts are seeded only on explicit non-prod opt-in.

    ``SEED_DEMO_USERS`` must be set AND the environment must be a known
    non-prod one - a production boot never creates users."""
    return bool(settings.seed_demo_users) and (
        (settings.environment or "").strip().lower() in DEMO_SEED_ENVIRONMENTS
    )


def _resolve_seed_password(configured: str, email: str) -> str:
    """Env-provided password, else a random one printed once to the dev
    console (only reached on the non-prod opt-in path)."""
    if configured:
        return configured
    generated = secrets.token_urlsafe(16)
    print(f"seed: generated password for {email}: {generated}")
    return generated


def _platform_admin_role(db: Session) -> Role:
    role = (
        db.query(Role)
        .filter(Role.tenant_id == PLATFORM_TENANT_ID, Role.name == PLATFORM_ADMIN_ROLE)
        .first()
    )
    if role is None:
        role = Role(
            tenant_id=PLATFORM_TENANT_ID,
            name=PLATFORM_ADMIN_ROLE,
            description="Operate the platform - tenants, app store, support",
            is_system=True,
        )
        db.add(role)
        db.flush()
    return role


def seed_platform_admin(db: Session) -> None:
    """Platform Admin role (full catalog incl. platform keys) - reference data,
    seeded on every boot. Creates NO user (see ``seed_platform_operator``)."""
    role = _platform_admin_role(db)
    role.permissions = PermissionRepository(db).list_all()
    db.flush()


class PlatformOperatorExists(Exception):
    """The platform tenant already has a user - the first-operator bootstrap
    refuses rather than adding a second account or touching the existing one."""


def create_platform_operator(db: Session, *, email: str, password: str, name: str) -> User:
    """Create a Platform Admin user on the platform tenant (flushes, caller
    commits). Shared by the dev seed and ``scripts.create_platform_operator``.
    Refuses (``PlatformOperatorExists``) when the platform tenant has any user."""
    if db.query(User).filter(User.tenant_id == PLATFORM_TENANT_ID).first():
        raise PlatformOperatorExists()
    operator = User(
        tenant_id=PLATFORM_TENANT_ID,
        email=email.strip().lower(),
        password=hash_password(password),
        name=name,
        status=UserStatus.ACTIVE.value,
        email_verified_at=func.now(),
    )
    operator.roles = [_platform_admin_role(db)]
    db.add(operator)
    db.flush()
    return operator


def seed_platform_operator(db: Session, password: Optional[str] = None) -> None:
    """The dev operator login on the platform tenant. Skips if it exists
    (an existing account is never modified). Callers gate this - ``seed_all``
    only reaches it when ``demo_user_seeding_enabled()``."""
    if (
        db.query(User)
        .filter(User.email == PLATFORM_ADMIN_EMAIL, User.tenant_id == PLATFORM_TENANT_ID)
        .first()
    ):
        return
    if password is None:
        password = _resolve_seed_password(
            settings.seed_platform_admin_password, PLATFORM_ADMIN_EMAIL
        )
    try:
        create_platform_operator(
            db, email=PLATFORM_ADMIN_EMAIL, password=password, name=PLATFORM_ADMIN_NAME
        )
    except PlatformOperatorExists:
        # Another operator already exists (e.g. created via the CLI) - the dev
        # seed never adds a second one.
        return


def seed_users(db: Session, roles_by_name: Dict[str, Role]) -> None:
    """Default-tenant demo users. Existing accounts are never modified.
    Callers gate this - ``seed_all`` only reaches it on non-prod opt-in."""
    shared_password: Optional[str] = settings.seed_demo_password or None
    for email, name, role_names in SEED_USERS:
        if (
            db.query(User)
            .filter(User.email == email, User.tenant_id == DEFAULT_TENANT_ID)
            .first()
        ):
            continue
        password = shared_password or _resolve_seed_password("", email)
        user = User(
            tenant_id=DEFAULT_TENANT_ID,
            email=email,
            password=hash_password(password),
            name=name,
            status=UserStatus.ACTIVE.value,
            email_verified_at=func.now(),
        )
        user.roles = [roles_by_name[n] for n in role_names if n in roles_by_name]
        db.add(user)


def seed_platform_smtp_connection(db: Session) -> None:
    """Env-seed the PLATFORM tenant's default SMTP connection (plan 09 D3).

    Zero-touch on-prem: set PLATFORM_SMTP_* and bootstrap upserts the row the
    platform UI later edits. Unset host = no row = dev-log email fallback.
    Credentials refresh from env on every bootstrap (idempotent).
    """
    from app.config import settings
    from app.models.connection import CONNECTION_STATUS_UNVERIFIED, Connection
    from app.secrets import encrypt_secret

    if not settings.platform_smtp_host:
        return
    if not settings.fernet_key:
        # Seeding encrypts with THIS process's ephemeral key; uvicorn is a
        # DIFFERENT process with a different ephemeral key - the dispatcher
        # could never decrypt the password. Refuse loudly instead.
        print(
            "WARNING: PLATFORM_SMTP_HOST is set but FERNET_KEY is not - "
            "skipping the platform SMTP seed (the encrypted password would be "
            "unreadable by the API process). Set a stable FERNET_KEY and re-run."
        )
        return
    config = {
        "host": settings.platform_smtp_host,
        "port": str(settings.platform_smtp_port),
        "security": settings.platform_smtp_security,
        "username": settings.platform_smtp_username,
        "fromEmail": settings.platform_smtp_from_email or settings.platform_smtp_username,
        "fromName": settings.platform_smtp_from_name,
    }
    row = (
        db.query(Connection)
        .filter(Connection.tenant_id == PLATFORM_TENANT_ID, Connection.provider == "smtp")
        .first()
    )
    if row is None:
        row = Connection(
            tenant_id=PLATFORM_TENANT_ID,
            provider="smtp",
            type="email",
            name="Platform SMTP",
            status=CONNECTION_STATUS_UNVERIFIED,
        )
        db.add(row)
    row.config_json = config
    row.credentials_json = encrypt_secret({"password": settings.platform_smtp_password})


def seed_platform_storage_connection(db: Session) -> None:
    """Env-seed the PLATFORM tenant's default storage connection (plan 06 D10).

    Mirrors `seed_platform_smtp_connection`: set PLATFORM_STORAGE_* and
    bootstrap upserts the row. Unset provider = no row = local-disk fallback.
    Credentials refresh from env on every bootstrap (idempotent).
    """
    from app.config import settings
    from app.models.connection import CONNECTION_STATUS_UNVERIFIED, Connection
    from app.secrets import encrypt_secret

    provider = settings.platform_storage_provider.strip().lower()
    if not provider:
        return
    if provider not in ("s3", "r2"):
        print(
            f"WARNING: PLATFORM_STORAGE_PROVIDER={provider!r} is not one of s3|r2 - "
            "skipping the platform storage seed."
        )
        return
    if not settings.fernet_key:
        # Same rule as the SMTP seed: an ephemeral key here is unreadable by
        # the API process. Refuse loudly instead.
        print(
            "WARNING: PLATFORM_STORAGE_PROVIDER is set but FERNET_KEY is not - "
            "skipping the platform storage seed (the encrypted credentials "
            "would be unreadable by the API process). Set a stable FERNET_KEY "
            "and re-run."
        )
        return
    config = {
        "bucket": settings.platform_storage_bucket,
        "cdnBaseUrl": settings.platform_storage_cdn_base_url,
    }
    if provider == "s3":
        config["region"] = settings.platform_storage_region
        config["endpointUrl"] = settings.platform_storage_endpoint_url
    else:
        config["accountId"] = settings.platform_storage_account_id
    row = (
        db.query(Connection)
        .filter(Connection.tenant_id == PLATFORM_TENANT_ID, Connection.type == "storage")
        .first()
    )
    if row is None:
        row = Connection(
            tenant_id=PLATFORM_TENANT_ID,
            provider=provider,
            type="storage",
            name="Platform storage",
            status=CONNECTION_STATUS_UNVERIFIED,
        )
        db.add(row)
    row.provider = provider
    row.config_json = config
    row.credentials_json = encrypt_secret(
        {
            "accessKeyId": settings.platform_storage_access_key_id,
            "secretAccessKey": settings.platform_storage_secret_access_key,
        }
    )


def seed_platform_llm_connection(db: Session) -> None:
    """Env-seed the PLATFORM tenant's default LLM connection (Phase B-i, Bi-D18).

    Mirrors `seed_platform_smtp_connection` / `seed_platform_storage_connection`:
    set PLATFORM_LLM_API_KEY (or the legacy `GRILL_API_KEY` alias) and bootstrap
    upserts the row a tenant without its own key falls back to. Unset = no row =
    the deterministic stub adapter answers (AC-BI-12), so dev stays zero-config.

    Idempotent: matched on (platform tenant, provider), credentials refreshed
    from env each bootstrap. This is a bootstrap convenience only - at run time
    credentials always come from `connections.credentials_json`.
    """
    from app.config import settings
    from app.integrations import get_provider
    from app.models.connection import CONNECTION_STATUS_UNVERIFIED, Connection
    from app.secrets import encrypt_secret

    api_key = settings.resolved_platform_llm_api_key
    if not api_key:
        return

    provider_key = (settings.platform_llm_provider or "").strip().lower()
    provider = get_provider(provider_key)
    if provider is None or getattr(provider, "type", "") != "llm":
        print(
            f"WARNING: PLATFORM_LLM_PROVIDER={provider_key!r} is not a registered "
            "LLM provider (anthropic|openai|gemini) - skipping the platform LLM seed."
        )
        return
    if not settings.fernet_key:
        # Same rule as the SMTP/storage seeds: seeding would encrypt with THIS
        # process's ephemeral key, which the API process could never decrypt.
        # Refuse loudly rather than write an unreadable secret.
        print(
            "WARNING: PLATFORM_LLM_API_KEY is set but FERNET_KEY is not - "
            "skipping the platform LLM seed (the encrypted key would be "
            "unreadable by the API process). Set a stable FERNET_KEY and re-run."
        )
        return

    row = (
        db.query(Connection)
        .filter(
            Connection.tenant_id == PLATFORM_TENANT_ID,
            Connection.provider == provider_key,
        )
        .first()
    )
    if row is None:
        row = Connection(
            tenant_id=PLATFORM_TENANT_ID,
            provider=provider_key,
            type="llm",
            name=f"Platform {provider.title}",
            status=CONNECTION_STATUS_UNVERIFIED,
        )
        db.add(row)
    # `defaultModel` is config, not a credential - it seeds the agent form's
    # model picker; the pinned model still lives on each agent row.
    row.config_json = {"defaultModel": (settings.platform_llm_model or "").strip()}
    row.credentials_json = encrypt_secret({"apiKey": api_key})


def seed_all(db: Session) -> None:
    seed_statuses(db)
    seed_tenant_transitions(db)
    seed_default_tenant(db)
    seed_platform_tenant(db)
    seed_permissions(db)
    roles_by_name = seed_roles(db)
    seed_platform_admin(db)
    # Login accounts: explicit non-prod opt-in only (never on a prod boot).
    if demo_user_seeding_enabled():
        seed_users(db, roles_by_name)
        seed_platform_operator(db)
    # DoD #4: reach Admin roles of tenants provisioned before a new core perm.
    sweep_tenant_admin_grants(db)
    seed_platform_smtp_connection(db)
    seed_platform_storage_connection(db)
    # Phase B-i: the deployment-default LLM key (env → platform tenant row).
    seed_platform_llm_connection(db)
    # Template engine (plan 07 D7): platform-tier system email templates.
    from app.template_engine.seed_templates import seed_platform_templates

    seed_platform_templates(db)
    db.commit()
