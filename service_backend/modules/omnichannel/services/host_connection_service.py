"""The host connection of a workspace and the typed actions its host declares.

A workspace has at most one host connection: an https endpoint, a signing
secret (Fernet at rest, never returned) and a list of declared actions. The
workflow step ``omnichannel.host_call`` may call only an action listed here.
"""
import re
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.api_errors import ApiError
from app.services.url_guard import UrlGuardError, assert_deliverable

from ..models import HostConnection
from ..security import decrypt_secret, encrypt_secret

MAX_ACTIONS = 50
MAX_FIELDS = 20
MIN_SECRET_LENGTH = 32
MAX_SECRET_LENGTH = 200
VALUE_TYPES = ("text", "number", "boolean")
_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,39}$")


def _bad(message: str) -> ApiError:
    return ApiError(422, "invalid_request", message)


def _clean_fields(raw: Any, where: str, *, with_required: bool) -> List[Dict[str, Any]]:
    if raw is None:
        raw = []
    if not isinstance(raw, list) or len(raw) > MAX_FIELDS:
        raise _bad(f"{where} must be a list of at most {MAX_FIELDS} fields.")
    out: List[Dict[str, Any]] = []
    seen = set()
    for f in raw:
        if not isinstance(f, dict):
            raise _bad(f"{where} must hold objects.")
        key = f.get("key")
        if not isinstance(key, str) or _KEY_RE.fullmatch(key) is None:
            raise _bad(f"{where}: a key must start with a letter and use letters, digits and underscores (40 at most).")
        if key in seen:
            raise _bad(f'{where}: the key "{key}" appears twice.')
        seen.add(key)
        vtype = f.get("type", "text")
        if vtype not in VALUE_TYPES:
            raise _bad(f'{where}: "{key}" has type "{vtype}"; use text, number or boolean.')
        label = f.get("label") or key
        if not isinstance(label, str) or len(label) > 100:
            raise _bad(f'{where}: the label of "{key}" must be text of at most 100 characters.')
        item: Dict[str, Any] = {"key": key, "label": label, "type": vtype}
        if with_required:
            item["required"] = bool(f.get("required", False))
        out.append(item)
    return out


def clean_actions(raw: Any) -> List[Dict[str, Any]]:
    """The declared actions in their stored shape, or a 422."""
    if not isinstance(raw, list) or len(raw) > MAX_ACTIONS:
        raise _bad(f"actions must be a list of at most {MAX_ACTIONS} actions.")
    out: List[Dict[str, Any]] = []
    seen = set()
    for a in raw:
        if not isinstance(a, dict):
            raise _bad("actions must hold objects.")
        key = a.get("key")
        if not isinstance(key, str) or _KEY_RE.fullmatch(key) is None:
            raise _bad("An action key must start with a letter and use letters, digits and underscores (40 at most).")
        if key in seen:
            raise _bad(f'The action "{key}" is declared twice.')
        seen.add(key)
        label = a.get("label") or key
        if not isinstance(label, str) or len(label) > 100:
            raise _bad(f'The label of action "{key}" must be text of at most 100 characters.')
        out.append(
            {
                "key": key,
                "label": label,
                "inputs": _clean_fields(a.get("inputs"), f'Action "{key}" inputs', with_required=True),
                "outputs": _clean_fields(a.get("outputs"), f'Action "{key}" outputs', with_required=False),
            }
        )
    return out


def declared_actions(db: Session, tenant_id: str, workspace_id: str) -> List[Dict[str, Any]]:
    row = get_connection(db, tenant_id, workspace_id)
    return list(row.actions_json or []) if row is not None else []


def get_connection(db: Session, tenant_id: str, workspace_id: str) -> Optional[HostConnection]:
    return (
        db.query(HostConnection)
        .filter(HostConnection.tenant_id == tenant_id, HostConnection.workspace_id == workspace_id)
        .first()
    )


def connection_secret(row: HostConnection) -> str:
    return decrypt_secret(row.secret_encrypted)


def upsert_connection(
    db: Session,
    tenant_id: str,
    workspace_id: str,
    *,
    url: str,
    secret: Optional[str],
    actions: Any,
) -> HostConnection:
    """Create or replace the workspace's connection. ``secret`` may be omitted
    on a replace (the stored one stays); it is required on the first PUT."""
    url = (url or "").strip()
    if not url.lower().startswith("https://") or len(url) > 2000:
        raise _bad("url must be an https address of at most 2000 characters.")
    try:
        assert_deliverable(url, subject="Host URL")
    except UrlGuardError as exc:
        raise _bad(str(exc))
    cleaned = clean_actions(actions)
    row = get_connection(db, tenant_id, workspace_id)
    if secret is None:
        if row is None:
            raise _bad("secret is required the first time a host is connected.")
    elif not (MIN_SECRET_LENGTH <= len(secret) <= MAX_SECRET_LENGTH):
        raise _bad(f"secret must be {MIN_SECRET_LENGTH} to {MAX_SECRET_LENGTH} characters.")
    if row is None:
        row = HostConnection(tenant_id=tenant_id, workspace_id=workspace_id)
        db.add(row)
    row.url = url
    row.actions_json = cleaned
    if secret is not None:
        row.secret_encrypted = encrypt_secret(secret)
    db.commit()
    db.refresh(row)
    return row


def delete_connection(db: Session, tenant_id: str, workspace_id: str) -> bool:
    row = get_connection(db, tenant_id, workspace_id)
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True
