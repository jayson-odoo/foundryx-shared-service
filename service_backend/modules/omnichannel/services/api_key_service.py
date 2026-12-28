"""Workspace API-key issuance + resolution (plan sprint-1/01 Slice 3).

Security invariants:
- The plaintext key is generated, returned ONCE, and never persisted - only a
  SHA-256 hash + an 8-char lookup prefix are stored.
- Verification is constant-time (`hmac.compare_digest`) over the hash, guarded
  by an indexed prefix lookup so it stays O(1).
- Resolution derives (tenant, workspace) FROM the key - never from client input.
"""
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models import ApiKeyRevocation, WebhookEndpoint, WorkspaceApiKey, Workspace
from .key_items_service import KeyItemsService

KEY_SCHEME = "fxw_live_"
PREFIX_LEN = 8  # chars after the scheme used for the O(1) lookup


def _hash_key(full_key: str) -> str:
    return hashlib.sha256(full_key.encode("utf-8")).hexdigest()


def _prefix_of(full_key: str) -> str:
    """The 8 lookup chars immediately after the ``fxw_live_`` scheme."""
    return full_key[len(KEY_SCHEME) : len(KEY_SCHEME) + PREFIX_LEN]


@dataclass(frozen=True)
class RevokeChoice:
    """What happens to the items made with the key. ``switch_off`` ``None`` = the
    request named no choice: only the outgoing webhooks pause."""

    switch_off: Optional[bool] = None
    switch_off_unknown: bool = False
    pause_endpoints: bool = True

    @classmethod
    def parse(cls, body: Optional[Dict[str, Any]]) -> "RevokeChoice":
        """Reads exact booleans only; any other value counts as not sent."""
        body = body or {}
        switch_off = body.get("switchOff")
        return cls(
            switch_off=switch_off if isinstance(switch_off, bool) else None,
            switch_off_unknown=body.get("switchOffUnknown") is True,
            pause_endpoints=body.get("pauseEndpoints") is not False,
        )

    @property
    def name(self) -> str:
        if self.switch_off is None:
            return "pause_webhooks" if self.pause_endpoints else "keep"
        return "switch_off" if self.switch_off else "keep"


@dataclass(frozen=True)
class RevokeActor:
    kind: str  # staff | partner_key
    id: Optional[str] = None


class ApiKeyService:
    def __init__(self, db: Session):
        self.db = db

    # ── Issuance ─────────────────────────────────────────────────────────────
    def mint(
        self, tenant_id: str, workspace_id: str, name: str, created_by: Optional[str]
    ) -> Tuple[WorkspaceApiKey, str]:
        """Create a key, returning (row, full_plaintext_key). The plaintext is
        the ONLY time the caller ever sees the full key."""
        workspace = (
            self.db.query(Workspace)
            .filter(Workspace.tenant_id == tenant_id, Workspace.id == workspace_id)
            .first()
        )
        if workspace is None:
            raise ValueError("Workspace not found.")

        full_key = KEY_SCHEME + secrets.token_urlsafe(32)
        row = WorkspaceApiKey(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            name=(name or "").strip() or "API key",
            key_prefix=_prefix_of(full_key),
            key_hash=_hash_key(full_key),
            created_by=created_by,
            created_at=datetime.now(timezone.utc),
        )
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return row, full_key

    def revoke(
        self,
        key_id: str,
        tenant_id: str,
        workspace_id: str,
        choice: RevokeChoice,
        actor: RevokeActor,
    ) -> WorkspaceApiKey:
        """Revoke a key, apply the choice for the items made with it and record
        both, in one commit. Repeating it changes nothing."""
        row = (
            self.db.query(WorkspaceApiKey)
            .filter(
                WorkspaceApiKey.id == key_id,
                WorkspaceApiKey.tenant_id == tenant_id,
                WorkspaceApiKey.workspace_id == workspace_id,
            )
            # Exclusive lock: a key write under way holds a lighter FOR NO KEY UPDATE lock, so this
            # waits for it to commit and then pauses its row too.
            .with_for_update()
            .populate_existing()
            .first()
        )
        if row is None:
            raise ValueError("API key not found.")
        if row.revoked_at is None:
            row.revoked_at = datetime.now(timezone.utc)
            self.db.add(
                ApiKeyRevocation(
                    tenant_id=tenant_id,
                    workspace_id=workspace_id,
                    api_key_id=key_id,
                    actor_kind=actor.kind,
                    actor_id=actor.id,
                    choice=choice.name,
                    unknown_choice=choice.switch_off_unknown,
                    switched_off_json=self._apply(choice, tenant_id, workspace_id, key_id),
                    revoked_at=row.revoked_at,
                )
            )
            self.db.commit()
            self.db.refresh(row)
        return row

    def _apply(
        self, choice: RevokeChoice, tenant_id: str, workspace_id: str, key_id: str
    ) -> List[Dict[str, str]]:
        items = KeyItemsService(self.db)
        scope = (tenant_id, workspace_id)
        done: List[Dict[str, str]] = []
        if choice.name != "keep":
            done += items.switch_off_outgoing(*scope, key_id)
        if choice.switch_off:
            done += items.switch_off_incoming(*scope, key_id)
            done += items.switch_off_automations(*scope, key_id)
        if choice.switch_off_unknown:
            done += items.switch_off_outgoing(*scope, None)
            done += items.switch_off_incoming(*scope, None)
        return done

    def list_for_workspace(
        self, tenant_id: str, workspace_id: str
    ) -> List[WorkspaceApiKey]:
        return (
            self.db.query(WorkspaceApiKey)
            .filter(
                WorkspaceApiKey.tenant_id == tenant_id,
                WorkspaceApiKey.workspace_id == workspace_id,
            )
            .order_by(WorkspaceApiKey.created_at.desc())
            .all()
        )

    def made_items(self, tenant_id: str, workspace_id: str, key_id: str) -> Dict[str, Any]:
        """The webhooks and automations made with a key of this workspace."""
        found = (
            self.db.query(WorkspaceApiKey.id)
            .filter(
                WorkspaceApiKey.id == key_id,
                WorkspaceApiKey.tenant_id == tenant_id,
                WorkspaceApiKey.workspace_id == workspace_id,
            )
            .first()
        )
        if found is None:
            raise ValueError("API key not found.")
        return KeyItemsService(self.db).made_items(tenant_id, workspace_id, key_id)

    def active_endpoint_counts(self, tenant_id: str, workspace_id: str) -> Dict[str, int]:
        """ACTIVE webhook endpoints per owning key id, one grouped query."""
        rows = (
            self.db.query(WebhookEndpoint.created_by, func.count(WebhookEndpoint.id))
            .filter(
                WebhookEndpoint.tenant_id == tenant_id,
                WebhookEndpoint.workspace_id == workspace_id,
                WebhookEndpoint.status == "ACTIVE",
                WebhookEndpoint.created_by.like("apikey:%"),
            )
            .group_by(WebhookEndpoint.created_by)
            .all()
        )
        return {created_by[len("apikey:") :]: n for created_by, n in rows}

    def names_for_creators(
        self, tenant_id: str, created_by_values: Iterable[Optional[str]]
    ) -> Dict[str, Tuple[str, str]]:
        """``created_by`` text of the form ``apikey:<id>`` -> (workspace id, key
        name), in one tenant-scoped query. Revoked keys are included."""
        ids = {c[len("apikey:") :]: c for c in created_by_values if c and c.startswith("apikey:")}
        if not ids:
            return {}
        rows = (
            self.db.query(WorkspaceApiKey.id, WorkspaceApiKey.workspace_id, WorkspaceApiKey.name)
            .filter(WorkspaceApiKey.tenant_id == tenant_id, WorkspaceApiKey.id.in_(list(ids)))
            .all()
        )
        return {ids[key_id]: (workspace_id, name) for key_id, workspace_id, name in rows}

    # ── Resolution (public-gateway auth) ─────────────────────────────────────
    def resolve(self, presented_key: str) -> Optional[WorkspaceApiKey]:
        """Look up an active key by prefix + constant-time hash compare, stamp
        ``last_used_at``. Returns None for any miss (unknown/revoked/malformed) -
        the caller maps a uniform 401 with no enumeration."""
        if not presented_key or not presented_key.startswith(KEY_SCHEME):
            return None
        prefix = _prefix_of(presented_key)
        if len(prefix) < PREFIX_LEN:
            return None
        presented_hash = _hash_key(presented_key)
        candidates = (
            self.db.query(WorkspaceApiKey)
            .filter(
                WorkspaceApiKey.key_prefix == prefix,
                WorkspaceApiKey.revoked_at.is_(None),
            )
            .all()
        )
        match: Optional[WorkspaceApiKey] = None
        for row in candidates:
            if hmac.compare_digest(row.key_hash, presented_hash):
                match = row
                break
        if match is None:
            return None
        return match

    def touch(self, row: WorkspaceApiKey) -> None:
        """Stamp `last_used_at` for an ADMITTED request. Kept out of `resolve`
        so a request refused by the per-key limits writes nothing (plan 50)."""
        row.last_used_at = datetime.now(timezone.utc)
        self.db.commit()
