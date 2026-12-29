"""Secret headers of the HTTP request step (ecohub-nextjs #1486).

A secret is stored encrypted, apart from any automation: a definition holds only
its id. It works only for its own tenant and scope (the workspace that owns the
workflow; ``None`` for a dashboard workflow), is sent only to the host it was
saved for, and no route ever returns it.
"""
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, List, Optional, Tuple

import httpx
from cryptography.fernet import InvalidToken
from sqlalchemy.orm import Session

from app.models.workflow import WorkflowSecret
from app.secrets import decrypt_secret, encrypt_secret

SECRET_ID_PREFIX = "sec_"
MAX_SECRET_LENGTH = 8000
MAX_SECRETS_PER_SCOPE = 500
_HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9_-]+(\.[a-z0-9_-]+)*$")
# Printable ASCII, no leading or trailing space: what a header can carry, so the
# HTTP client never has a reason to quote it back in an error.
_VALUE_RE = re.compile(r"^[!-~]([ -~]*[!-~])?$")


class SecretError(Exception):
    """Safe to show: never carries the value."""

    def __init__(self, message: str, field: str = "value"):
        super().__init__(message)
        self.field = field


ScopeResolver = Callable[[Session, str, str], Optional[str]]
_scope_resolvers: List[ScopeResolver] = []


def register_scope_resolver(fn: ScopeResolver) -> None:
    """A module that gives workflows an owner registers how to find it."""
    if fn not in _scope_resolvers:
        _scope_resolvers.append(fn)


def scope_of(db: Session, tenant_id: str, workflow_id: Optional[str]) -> Optional[str]:
    if workflow_id:
        for resolve in _scope_resolvers:
            scope = resolve(db, tenant_id, workflow_id)
            if scope:
                return scope
    return None


def url_host(url: str) -> str:
    """The host the HTTP client will connect to (same parser as the send)."""
    try:
        return httpx.URL(url).raw_host.decode("ascii").lower().rstrip(".")
    except (httpx.InvalidURL, UnicodeError, ValueError):
        return ""


def _checked(payload: Any) -> Tuple[str, str]:
    data = payload if isinstance(payload, dict) else {}
    value, host = data.get("value"), data.get("host")
    if not isinstance(value, str) or not value:
        raise SecretError("Enter the secret value.")
    if len(value) > MAX_SECRET_LENGTH or _VALUE_RE.match(value) is None:
        raise SecretError(
            "The secret must be plain text on one line, with no space at either end."
        )
    host = host.strip() if isinstance(host, str) else ""
    if not host or any(ch in host for ch in "/\\@?#:% "):
        raise SecretError("Enter the host name only, for example api.example.com.", "host")
    normalized = url_host(f"https://{host}")
    if _HOST_RE.match(normalized) is None:
        raise SecretError("Enter the host name only, for example api.example.com.", "host")
    return value, normalized


def find(db: Session, tenant_id: str, scope: Optional[str], secret_id: str) -> Optional[WorkflowSecret]:
    return (
        db.query(WorkflowSecret)
        .filter(
            WorkflowSecret.id == secret_id,
            WorkflowSecret.tenant_id == tenant_id,
            WorkflowSecret.scope_id == scope,
        )
        .first()
    )


def create(
    db: Session, tenant_id: str, scope: Optional[str], payload: Any, *, created_by: Optional[str]
) -> WorkflowSecret:
    value, host = _checked(payload)
    held = db.query(WorkflowSecret).filter(
        WorkflowSecret.tenant_id == tenant_id, WorkflowSecret.scope_id == scope
    )
    if held.count() >= MAX_SECRETS_PER_SCOPE:
        raise SecretError("Too many stored secrets.")
    row = WorkflowSecret(
        id=SECRET_ID_PREFIX + uuid.uuid4().hex,
        tenant_id=tenant_id,
        scope_id=scope,
        value_encrypted=encrypt_secret({"value": value}),
        host=host,
        created_by=created_by,
    )
    db.add(row)
    db.commit()
    return row


def replace(
    db: Session, tenant_id: str, scope: Optional[str], secret_id: str, payload: Any
) -> Optional[WorkflowSecret]:
    """New value (and host) under the same reference: used from the next run."""
    row = find(db, tenant_id, scope, secret_id)
    if row is None:
        return None
    value, host = _checked(payload)
    row.value_encrypted = encrypt_secret({"value": value})
    row.host = host
    row.updated_at = datetime.now(timezone.utc)
    db.commit()
    return row


def reveal(db: Session, tenant_id: str, scope: Optional[str], secret_id: str, host: str) -> str:
    """The value, only for its tenant, scope and host. Run time only."""
    row = find(db, tenant_id, scope, secret_id)
    if row is None:
        raise SecretError("A secret header is not available to this workflow.")
    if not host or host != row.host:
        raise SecretError(f"A secret header was saved for {row.host} and is not sent to another host.")
    try:
        return decrypt_secret(row.value_encrypted)["value"]
    except (InvalidToken, KeyError, ValueError) as exc:
        raise SecretError("A secret header can no longer be read. Enter it again.") from exc


# Header names whose value is usually a credential (mirrors the editor's
# `lib/secret-headers.ts`).
_SENSITIVE_NAME_RE = re.compile(r"auth|api[-_]?key|token|secret|password|cookie", re.IGNORECASE)


def holds_readable_token(definition: Any) -> bool:
    """A typed-in credential in an HTTP request header, readable by anyone who
    can read the definition."""
    nodes = definition.get("nodes") if isinstance(definition, dict) else None
    for node in nodes if isinstance(nodes, list) else []:
        if not isinstance(node, dict) or node.get("type") != "http.request":
            continue
        rows = (node.get("config") or {}).get("headers")
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or row.get("secretId"):
                continue
            value = str(row.get("value") or "").strip()
            if value and "{{" not in value and _SENSITIVE_NAME_RE.search(str(row.get("key") or "")):
                return True
    return False


def reference_issues(db: Session, tenant_id: str, scope: Optional[str], doc: Any) -> List[Tuple[str, str]]:
    """``(node_id, message)`` for every secret reference a save must refuse."""
    out: List[Tuple[str, str]] = []
    for node in doc.nodes:
        if node.type != "http.request":
            continue
        url = str(node.config.get("url") or "").strip()
        rows = node.config.get("headers")
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or not row.get("secretId"):
                continue
            secret = find(db, tenant_id, scope, str(row["secretId"]))
            if row.get("value"):
                out.append((node.id, "A secret header keeps no typed value in the automation."))
            elif secret is None:
                out.append((node.id, "A secret header is not available to this workflow."))
            elif url and "{{" not in url and url_host(url) != secret.host:
                out.append((node.id, f"Enter the secret again: it was saved for {secret.host}."))
    return out
