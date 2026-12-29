"""The host connection of a workspace and the typed actions its host declares.

A workspace has at most one host connection: an https endpoint, a signing
secret (Fernet at rest, never returned) and a list of declared actions. The
workflow step ``omnichannel.host_call`` may call only an action listed here.

A test server registers its own address for one API key
(``HostKeyConnection``). Where a step's call goes is decided by the key that
MADE the automation (`resolve_host`): that key's registration if it ever had
one, else the workspace's connection. A registration that was removed, or whose
key is revoked, sends nothing anywhere.
"""
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union
from urllib.parse import urlsplit

from sqlalchemy.orm import Query, Session

from app.api_errors import ApiError
from app.services.url_guard import UrlGuardError, assert_deliverable

from ..models import HostConnection, HostKeyConnection, WorkflowOwner, WorkspaceApiKey
from ..security import decrypt_secret, encrypt_secret

MAX_ACTIONS = 50
MAX_FIELDS = 20
MIN_SECRET_LENGTH = 32
MAX_SECRET_LENGTH = 200
VALUE_TYPES = ("text", "number", "boolean")
_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,39}$")
# `WorkflowOwner.created_by` of a workflow made through an API key.
_KEY_ACTOR_PREFIX = "apikey:"

KEY_REVOKED_REASON = (
    "The key this automation was made with is revoked, so the test server was not called."
)
REGISTRATION_REMOVED_REASON = (
    "The test server's registration for this automation was removed, so nothing was called."
)

Connection = Union[HostConnection, HostKeyConnection]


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


def _workspace_query(db: Session, tenant_id: str, workspace_id: str) -> Query:
    return db.query(HostConnection).filter(
        HostConnection.tenant_id == tenant_id, HostConnection.workspace_id == workspace_id
    )


def get_connection(db: Session, tenant_id: str, workspace_id: str) -> Optional[HostConnection]:
    return _workspace_query(db, tenant_id, workspace_id).first()


def _key_query(db: Session, tenant_id: str, workspace_id: str, key_id: str) -> Query:
    return db.query(HostKeyConnection).filter(
        HostKeyConnection.tenant_id == tenant_id,
        HostKeyConnection.workspace_id == workspace_id,
        HostKeyConnection.api_key_id == key_id,
    )


def _key_row(db: Session, tenant_id: str, workspace_id: str, key_id: str) -> Optional[HostKeyConnection]:
    return _key_query(db, tenant_id, workspace_id, key_id).first()


def get_key_connection(
    db: Session, tenant_id: str, workspace_id: str, key_id: str
) -> Optional[HostKeyConnection]:
    """The key's own registration, or None when it has none or removed it."""
    row = _key_row(db, tenant_id, workspace_id, key_id)
    return None if row is None or row.removed_at is not None else row


def creator_key_id(db: Session, tenant_id: str, workflow_id: str) -> Optional[str]:
    """The API key that made the workflow, or None for any other workflow."""
    created_by = (
        db.query(WorkflowOwner.created_by)
        .filter(WorkflowOwner.tenant_id == tenant_id, WorkflowOwner.workflow_id == workflow_id)
        .scalar()
    )
    if not created_by or not created_by.startswith(_KEY_ACTOR_PREFIX):
        return None
    return created_by[len(_KEY_ACTOR_PREFIX):]


def resolve_host(
    db: Session, tenant_id: str, workspace_id: str, key_id: Optional[str]
) -> Tuple[Optional[Connection], Optional[str]]:
    """``(connection, None)`` to call, ``(None, None)`` when nothing is
    connected, ``(None, reason)`` when nothing may be called. ``key_id`` is the
    key that made the automation."""
    own = _key_row(db, tenant_id, workspace_id, key_id) if key_id else None
    if own is None:
        return get_connection(db, tenant_id, workspace_id), None
    live = (
        db.query(WorkspaceApiKey.id)
        .filter(
            WorkspaceApiKey.id == key_id,
            WorkspaceApiKey.tenant_id == tenant_id,
            WorkspaceApiKey.workspace_id == workspace_id,
            WorkspaceApiKey.revoked_at.is_(None),
        )
        .first()
    )
    if live is None:
        return None, KEY_REVOKED_REASON
    if own.removed_at is not None:
        return None, REGISTRATION_REMOVED_REASON
    return own, None


def declared_actions(
    db: Session, tenant_id: str, workspace_id: str, key_id: Optional[str] = None
) -> List[Dict[str, Any]]:
    """What the host an automation of ``key_id`` calls declares."""
    row, _ = resolve_host(db, tenant_id, workspace_id, key_id)
    return list(row.actions_json or []) if row is not None else []


def connection_secret(row: Connection) -> str:
    return decrypt_secret(row.secret_encrypted)


def _address_parts(url: str) -> Optional[Tuple[Any, ...]]:
    """What makes two https addresses the same one: letter case counts in all
    but the host, no port means 443, and a bare host is its root path. None
    when the address cannot be read, such as a port above 65535."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    return (
        parts.username,
        parts.password,
        (parts.hostname or "").lower(),
        443 if port is None else port,
        parts.path or "/",
        parts.query,
        parts.fragment,
    )


def _checked(
    url: str, secret: Optional[str], actions: Any, *, stored_url: Optional[str]
) -> Tuple[str, List[Dict[str, Any]]]:
    """The url and actions in their stored shape, or a 422. The secret may be
    left out only while the address stays ``stored_url`` (None: nothing is
    connected yet)."""
    url = (url or "").strip()
    if not url.lower().startswith("https://") or len(url) > 2000:
        raise _bad("url must be an https address of at most 2000 characters.")
    try:
        assert_deliverable(url, subject="Host URL")
    except UrlGuardError as exc:
        raise _bad(str(exc))
    address = _address_parts(url)
    if address is None:
        raise _bad("Host URL is not a valid URL.")
    cleaned = clean_actions(actions)
    if secret is None:
        if stored_url is None:
            raise _bad("secret is required the first time a host is connected.")
        if address != _address_parts(stored_url):
            raise _bad("secret is required when the url changes. Send the current secret or a new one.")
    elif not (MIN_SECRET_LENGTH <= len(secret) <= MAX_SECRET_LENGTH):
        raise _bad(f"secret must be {MIN_SECRET_LENGTH} to {MAX_SECRET_LENGTH} characters.")
    return url, cleaned


def _store(db: Session, row: Connection, url: str, secret: Optional[str], actions: List[Dict[str, Any]]):
    row.url = url
    row.actions_json = actions
    if secret is not None:
        row.secret_encrypted = encrypt_secret(secret)
    db.commit()
    db.refresh(row)
    return row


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
    on a replace with the same address (the stored one stays); it is required
    on the first PUT and when the address changes."""
    # Locked, so saves at the same moment are checked one after the other.
    row = _workspace_query(db, tenant_id, workspace_id).with_for_update().first()
    url, cleaned = _checked(url, secret, actions, stored_url=row.url if row else None)
    if row is None:
        row = HostConnection(tenant_id=tenant_id, workspace_id=workspace_id)
        db.add(row)
    return _store(db, row, url, secret, cleaned)


def upsert_key_connection(
    db: Session,
    tenant_id: str,
    workspace_id: str,
    key_id: str,
    *,
    url: str,
    secret: Optional[str],
    actions: Any,
) -> HostKeyConnection:
    """``upsert_connection`` for one key's own registration; a removed one is
    brought back, with a new secret."""
    row = _key_query(db, tenant_id, workspace_id, key_id).with_for_update().first()
    # A removed registration has no address, so it counts as nothing connected.
    url, cleaned = _checked(url, secret, actions, stored_url=row.url if row else None)
    if row is None:
        row = HostKeyConnection(tenant_id=tenant_id, workspace_id=workspace_id, api_key_id=key_id)
        db.add(row)
    row.removed_at = None
    return _store(db, row, url, secret, cleaned)


def delete_connection(db: Session, tenant_id: str, workspace_id: str) -> bool:
    row = get_connection(db, tenant_id, workspace_id)
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True


def remove_key_connection(db: Session, tenant_id: str, workspace_id: str, key_id: str) -> bool:
    """Wipe the key's address and secret; the row stays so its automations keep
    calling nothing."""
    row = get_key_connection(db, tenant_id, workspace_id, key_id)
    if row is None:
        return False
    row.url = None
    row.secret_encrypted = None
    row.actions_json = None
    row.removed_at = datetime.now(timezone.utc)
    db.commit()
    return True
