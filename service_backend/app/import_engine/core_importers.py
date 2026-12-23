"""Core importer configs (sprint-3/09). First opt-in target = ``user`` - proves
the engine end-to-end before F4 consumes it (plan 11 adds profile/participant).

Columns ⊆ the entity's workflow ``writable`` whitelist + ``email`` (a natural key
that is unique-validated but never a match key - matching is id-only, D5). The
drift-guard test asserts the subset relationship.
"""
import re
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from decimal import Decimal, InvalidOperation

from app.import_engine.registry import (
    ACTOR_CTX_KEY,
    REAL_ACTOR_CTX_KEY,
    ImportColumn,
    ImporterDef,
    register_importer,
)
from app.models.catalog import Product, ProductCategory
from app.models.user import User, UserStatus
from app.services.admin_guards import (
    LAST_ADMIN_DETAIL,
    TARGET_OUTRANKS_CALLER_DETAIL,
    LastAdminRemoval,
    TargetOutranksCaller,
    ensure_admin_remains,
    holds_active_admin,
)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_STATUS_OPTIONS = [{"value": s.value, "label": s.value.title()} for s in UserStatus]


def _valid_email(value) -> str | None:
    if value and not _EMAIL_RE.match(str(value)):
        return "not a valid email address"
    return None


def _user_existing_ids(db: Session, tenant_id: str, ids: List[str]) -> set:
    rows = (
        db.query(User.id)
        .filter(User.tenant_id == tenant_id, User.id.in_(ids))
        .all()
    )
    return {r[0] for r in rows}


def _user_email_lookup(db: Session, tenant_id: str, emails: List[str]) -> Dict[str, str]:
    """Batched table-existence for the unique email guard (set-based)."""
    lowered = [e.lower() for e in emails]
    rows = (
        db.query(User.email)
        .filter(User.tenant_id == tenant_id)
        .all()
    )
    existing = {r[0].lower() for r in rows}
    return {e: e for e in emails if e.lower() in existing}


def _create_users(db: Session, tenant_id: str, rows: List[dict], ctx: dict) -> List[str]:
    """Set-based bulk insert (D7). Email uniqueness across the table is enforced
    by validation; the DB UNIQUE backstops a race."""
    now = datetime.now(timezone.utc)
    mappings = []
    ids = []
    for r in rows:
        uid = str(uuid.uuid4())
        ids.append(uid)
        mappings.append(
            {
                "id": uid,
                "tenant_id": tenant_id,
                "email": r["email"],
                "name": r.get("name"),
                "status": r.get("status") or UserStatus.INACTIVE.value,
                "password": None,
                "is_trashed": False,
                "created_at": now,
                "updated_at": now,
                "avatar_version": 0,
            }
        )
    if mappings:
        db.bulk_insert_mappings(User, mappings)
    return ids


def _actor(db: Session, tenant_id: str, ctx: dict):
    """The effective user who triggered this phase - only while they can still
    sign in (a since-blocked or trashed user's rights don't carry the job)."""
    actor_id = ctx.get(ACTOR_CTX_KEY)
    if not actor_id:
        return None
    return (
        db.query(User)
        .filter(
            User.tenant_id == tenant_id,
            User.id == actor_id,
            User.status == UserStatus.ACTIVE.value,
            User.is_trashed.is_(False),
        )
        .first()
    )


def _users_by_id(db: Session, tenant_id: str, ids: List[str]) -> Dict[str, User]:
    """Batched, tenant-scoped (trashed included - same scope as existing_ids)."""
    if not ids:
        return {}
    return {
        u.id: u
        for u in db.query(User).filter(User.tenant_id == tenant_id, User.id.in_(ids)).all()
    }


def _user_update_error(
    service, user: User, row: dict, tenant_id: str, real_actor_id: Optional[str], caller_keys: Set[str]
) -> Optional[Tuple[str, str]]:
    """The user form's rules (``UserService.update``) for one import row.
    Returns ``(column, message)`` for the first rule the row breaks, else None."""
    from app.services.grant_ceiling import GRANT_EXCEEDS_CALLER_DETAIL, GrantExceedsCaller
    from app.services.user_service import (
        ASSIGNABLE_STATUSES,
        EmailExists,
        SelfEmailChange,
        status_locked,
    )

    # Same gate as PATCH /users/{id} (the import itself only needs users.create).
    if "users.update" not in caller_keys:
        return "id", "You don't have permission to edit users."
    try:
        service.guard_email_change(
            user,
            row.get("email"),
            tenant_id,
            # The REAL user, like PATCH's get_actor_user_id: an impersonating
            # admin can't change their own email through the target.
            actor_id=real_actor_id,
            caller_keys=caller_keys,
        )
    except SelfEmailChange:
        return "email", "Change your own email from My Account."
    except GrantExceedsCaller:
        return "email", GRANT_EXCEEDS_CALLER_DETAIL
    except EmailExists:
        return "email", "a record with this value already exists"
    status = row.get("status")
    if status is not None and status != user.status:
        if status_locked(user):
            return "status", "An invited user becomes active when they set their password."
        if status not in ASSIGNABLE_STATUSES:
            return "status", "Invited is set by the system when a user is invited."
        # FOSS-25: the same guard as PATCH /users/{id} (target ceiling + last Admin).
        try:
            service.guard_access_change(user, tenant_id, status=status, caller_keys=caller_keys)
        except TargetOutranksCaller:
            return "status", TARGET_OUTRANKS_CALLER_DETAIL
        except LastAdminRemoval:
            return "status", LAST_ADMIN_DETAIL
    return None


def _validate_user_rows(db: Session, tenant_id: str, rows: List[dict], ctx: dict) -> List[dict]:
    """Update rows go through the user form's rules - in Test AND again at
    commit (``_prepare`` runs this hook both times). A refused row is a row
    error; every other row still imports."""
    from app.dependencies import effective_permission_keys
    from app.services.user_service import UserService

    updates = [r for r in rows if r.get("__op__") == "update"]
    if not updates:
        return []
    actor = _actor(db, tenant_id, ctx)
    caller_keys = effective_permission_keys(actor) if actor else set()
    real_actor_id = (ctx.get(REAL_ACTOR_CTX_KEY) or actor.id) if actor else None
    users = _users_by_id(db, tenant_id, [r["__id__"] for r in updates if r.get("__id__")])
    service = UserService(db)
    errors = []
    for r in updates:
        user = users.get(r.get("__id__"))
        if user is None:
            errors.append({"row": r["row"], "column": "id", "message": "no record with this id"})
            continue
        err = _user_update_error(service, user, r, tenant_id, real_actor_id, caller_keys)
        if err:
            errors.append({"row": r["row"], "column": err[0], "message": err[1]})
    # FOSS-25: rows that each leave another Admin can still remove them all together.
    failed = {e["row"] for e in errors}
    demoting = [
        r
        for r in updates
        if r["row"] not in failed
        and users.get(r.get("__id__")) is not None
        and holds_active_admin(users[r["__id__"]])
        and r.get("status") not in (None, UserStatus.ACTIVE.value)
    ]
    try:
        ensure_admin_remains(db, tenant_id, [r["__id__"] for r in demoting])
    except LastAdminRemoval:
        errors.extend({"row": r["row"], "column": "status", "message": LAST_ADMIN_DETAIL} for r in demoting)
    return errors


def _update_users(db: Session, tenant_id: str, rows: List[dict], ctx: dict) -> List[str]:
    """Partial update - only present columns written, absent untouched (D5).
    Writes through the ORM with the user form's helpers so every model hook
    applies (status → session revocation, email → Verified cleared). Rows were
    re-checked by ``_validate_user_rows`` in this same commit pass."""
    from app.services.user_service import apply_email_change, status_locked

    users = _users_by_id(db, tenant_id, [r["id"] for r in rows])
    ids = []
    for r in rows:
        user = users.get(r["id"])
        if user is None:
            continue
        if r.get("name") is not None:
            user.name = r["name"]
        email = r.get("email")
        if email is not None and email.strip().lower() != (user.email or "").lower():
            apply_email_change(user, email.strip().lower())
        status = r.get("status")
        if status is not None and status != user.status and not status_locked(user):
            user.status = status  # BLOCKED / INACTIVE stamps tokens_valid_after
        ids.append(r["id"])
    db.flush()
    return ids


def _after_user_import(db: Session, tenant_id: str, changes: Dict[str, dict], ctx: dict) -> None:
    """An email changed by import notifies BOTH addresses, like the user form."""
    from app.services.user_service import UserService

    service = UserService(db)
    for diff in changes.values():
        email = diff.get("email")
        if (
            email
            and email.get("from")
            and email.get("to")
            and str(email["from"]).lower() != str(email["to"]).lower()
        ):
            service.notify_email_change(tenant_id, email["from"], email["to"])


# ── product importer (core catalog) ──────────────────────────────────────────


def _num(v):
    if v in (None, ""):
        return None
    try:
        return Decimal(str(v))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _valid_number(v):
    if v in (None, ""):
        return None
    try:
        Decimal(str(v))
        return None
    except (InvalidOperation, TypeError, ValueError):
        return "must be a number"


def _valid_kind(v):
    if not v:
        return None
    from app.catalog.kinds import all_kinds

    keys = {k.key for k in all_kinds()}
    return None if str(v).lower() in keys else f"must be one of {', '.join(sorted(keys))}"


def _product_existing_ids(db: Session, tenant_id: str, ids: List[str]) -> set:
    return {
        r[0]
        for r in db.query(Product.id).filter(Product.tenant_id == tenant_id, Product.id.in_(ids)).all()
    }


def _validate_product_refs(db: Session, tenant_id: str, rows: List[dict]) -> None:
    from fastapi import HTTPException

    wanted = {r.get("categoryId") for r in rows if r.get("categoryId")}
    if not wanted:
        return
    found = {
        r[0]
        for r in db.query(ProductCategory.id)
        .filter(ProductCategory.tenant_id == tenant_id, ProductCategory.id.in_(list(wanted)))
        .all()
    }
    missing = wanted - found
    if missing:
        raise HTTPException(422, f"These category IDs don't belong to this tenant: {', '.join(sorted(missing))}")


_PRODUCT_FIELDS = {"name": "name", "sku": "sku", "uom": "uom", "categoryId": "category_id", "currency": "currency"}


def _create_products(db: Session, tenant_id: str, rows: List[dict], ctx: dict) -> List[str]:
    _validate_product_refs(db, tenant_id, rows)
    now = datetime.now(timezone.utc)
    ids, mappings = [], []
    for r in rows:
        pid = str(uuid.uuid4())
        ids.append(pid)
        m = {
            "id": pid, "tenant_id": tenant_id, "is_deleted": False,
            "kind": str(r.get("kind") or "service").lower(),
            "default_price": _num(r.get("defaultPrice")),
            "tax": _num(r.get("tax")),
            "is_active": True,
            "created_at": now, "updated_at": now,
        }
        for key, attr in _PRODUCT_FIELDS.items():
            m[attr] = r.get(key)
        mappings.append(m)
    if mappings:
        db.bulk_insert_mappings(Product, mappings)
    return ids


def _update_products(db: Session, tenant_id: str, rows: List[dict], ctx: dict) -> List[str]:
    _validate_product_refs(db, tenant_id, rows)
    ids = []
    for r in rows:
        patch = {attr: r[key] for key, attr in _PRODUCT_FIELDS.items() if r.get(key) is not None}
        if r.get("kind"):
            patch["kind"] = str(r["kind"]).lower()
        if _num(r.get("defaultPrice")) is not None:
            patch["default_price"] = _num(r.get("defaultPrice"))
        if _num(r.get("tax")) is not None:
            patch["tax"] = _num(r.get("tax"))
        if patch:
            db.query(Product).filter(Product.tenant_id == tenant_id, Product.id == r["id"]).update(
                patch, synchronize_session=False
            )
        ids.append(r["id"])
    return ids


def register_core_importers() -> None:
    register_importer(
        ImporterDef(
            entity_type="product",
            label="Product",
            model=Product,
            columns=(
                ImportColumn(key="id", label="ID", type="string"),
                ImportColumn(key="name", label="Name", type="string", required=True),
                ImportColumn(key="sku", label="SKU", type="string"),
                ImportColumn(
                    key="kind", label="Kind", type="string",
                    transform=lambda v: str(v).lower() if v else v, validators=(_valid_kind,),
                ),
                ImportColumn(key="categoryId", label="Category ID", type="string"),
                ImportColumn(key="defaultPrice", label="Default price", type="string", validators=(_valid_number,)),
                ImportColumn(key="tax", label="Tax", type="string", validators=(_valid_number,)),
                ImportColumn(key="currency", label="Currency", type="string"),
                ImportColumn(key="uom", label="Unit of measure", type="string"),
            ),
            create_rows=_create_products,
            update_rows=_update_products,
            existing_ids=_product_existing_ids,
            module="core",
            write_permission="products.create",
            update_permission="products.update",
        )
    )
    register_importer(
        ImporterDef(
            entity_type="user",
            label="User",
            model=User,
            columns=(
                ImportColumn(key="id", label="ID", type="string"),  # match key (update/upsert)
                ImportColumn(
                    key="email",
                    label="Email",
                    type="string",
                    required=True,
                    unique=True,
                    transform=lambda v: str(v).strip().lower(),
                    validators=(_valid_email,),
                ),
                ImportColumn(key="name", label="Name", type="string"),
                ImportColumn(
                    key="status",
                    label="Status",
                    type="enum",
                    options=_STATUS_OPTIONS,
                ),
            ),
            create_rows=_create_users,
            update_rows=_update_users,
            existing_ids=_user_existing_ids,
            validate_prepared=_validate_user_rows,
            after_commit=_after_user_import,
            module="core",
            write_permission="users.create",
            # Updates are checked PER ROW (`_user_update_error`: users.update +
            # the target ceiling), so upsert keeps creating rows for a
            # users.create holder - no job-level update_permission here.
        )
    )
