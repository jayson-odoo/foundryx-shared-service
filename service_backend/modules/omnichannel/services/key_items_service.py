"""What was made with a workspace API key (#527): outgoing webhooks, incoming
webhooks and automations.

``owner`` is the ``apikey:<id>`` text an item stores, or ``None`` for the items
made before their key was recorded ("unknown key"). An automation always stores
its key. Every read is limited to one tenant and workspace; archived automations
and their addresses are left out.
"""
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import and_
from sqlalchemy.orm import Session

from app.models.workflow import Workflow
from app.services.workflow_service import WorkflowService

from ..models import IncomingWebhook, WebhookEndpoint, WorkflowOwner
from .webhook_service import WebhookService


def _item(item_id: str, name: str, is_on: bool) -> Dict[str, Any]:
    return {"id": item_id, "name": name, "isOn": is_on}


def _on_ids(items: List[Dict[str, Any]]) -> List[str]:
    return [i["id"] for i in items if i["isOn"]]


def _switched(kind: str, ids: List[str]) -> List[Dict[str, str]]:
    return [{"kind": kind, "id": i} for i in ids]


class KeyItemsService:
    def __init__(self, db: Session):
        self.db = db

    def made_items(self, tenant_id: str, workspace_id: str, key_id: str) -> Dict[str, Any]:
        """The key's items, on or off, and the unknown-key items still on."""
        owner = f"apikey:{key_id}"
        scope = (tenant_id, workspace_id)
        return {
            "outgoingWebhooks": self.outgoing(*scope, owner),
            "incomingWebhooks": self.incoming(*scope, owner),
            "automations": self.automations(*scope, owner),
            "unknownKey": {
                "outgoingWebhooks": [i for i in self.outgoing(*scope, None) if i["isOn"]],
                "incomingWebhooks": [i for i in self.incoming(*scope, None) if i["isOn"]],
            },
        }

    # The three below switch off what is on, return it as ``{"kind", "id"}`` for
    # the revoke record, and leave the commit to the caller.
    def switch_off_outgoing(
        self, tenant_id: str, workspace_id: str, key_id: Optional[str]
    ) -> List[Dict[str, str]]:
        owner = f"apikey:{key_id}" if key_id else None
        ids = _on_ids(self.outgoing(tenant_id, workspace_id, owner))
        WebhookService(self.db).pause_for_key(tenant_id, workspace_id, key_id)
        return _switched("outgoing_webhook", ids)

    def switch_off_incoming(
        self, tenant_id: str, workspace_id: str, key_id: Optional[str]
    ) -> List[Dict[str, str]]:
        owner = f"apikey:{key_id}" if key_id else None
        ids = _on_ids(self.incoming(tenant_id, workspace_id, owner))
        self.db.query(IncomingWebhook).filter(
            IncomingWebhook.tenant_id == tenant_id, IncomingWebhook.id.in_(ids)
        ).update(
            {IncomingWebhook.disabled_at: datetime.now(timezone.utc)}, synchronize_session=False
        )
        return _switched("incoming_webhook", ids)

    def switch_off_automations(
        self, tenant_id: str, workspace_id: str, key_id: str
    ) -> List[Dict[str, str]]:
        ids = _on_ids(self.automations(tenant_id, workspace_id, f"apikey:{key_id}"))
        WorkflowService(self.db).switch_off(ids, tenant_id)
        return _switched("automation", ids)

    def outgoing(self, tenant_id: str, workspace_id: str, owner: Optional[str]) -> List[Dict[str, Any]]:
        rows = (
            self.db.query(WebhookEndpoint.id, WebhookEndpoint.name, WebhookEndpoint.status)
            .filter(
                WebhookEndpoint.tenant_id == tenant_id,
                WebhookEndpoint.workspace_id == workspace_id,
                WebhookEndpoint.created_by == owner,  # None renders IS NULL
            )
            .order_by(WebhookEndpoint.name, WebhookEndpoint.id)
        )
        return [_item(r.id, r.name, r.status == "ACTIVE") for r in rows]

    def incoming(self, tenant_id: str, workspace_id: str, owner: Optional[str]) -> List[Dict[str, Any]]:
        """An address carries the name of the automation it starts."""
        rows = (
            self.db.query(IncomingWebhook.id, Workflow.name, IncomingWebhook.disabled_at)
            .join(
                Workflow,
                and_(
                    Workflow.id == IncomingWebhook.workflow_id,
                    Workflow.tenant_id == IncomingWebhook.tenant_id,
                ),
            )
            .filter(
                IncomingWebhook.tenant_id == tenant_id,
                IncomingWebhook.workspace_id == workspace_id,
                IncomingWebhook.created_by == owner,
                Workflow.is_trashed.is_(False),
            )
            .order_by(Workflow.name, IncomingWebhook.id)
        )
        return [_item(r.id, r.name, r.disabled_at is None) for r in rows]

    def automations(self, tenant_id: str, workspace_id: str, owner: str) -> List[Dict[str, Any]]:
        rows = (
            self.db.query(Workflow.id, Workflow.name, Workflow.is_active)
            .join(
                WorkflowOwner,
                and_(
                    WorkflowOwner.workflow_id == Workflow.id,
                    WorkflowOwner.tenant_id == Workflow.tenant_id,
                ),
            )
            .filter(
                WorkflowOwner.tenant_id == tenant_id,
                WorkflowOwner.workspace_id == workspace_id,
                WorkflowOwner.created_by == owner,
                Workflow.is_trashed.is_(False),
            )
            .order_by(Workflow.name, Workflow.id)
        )
        return [_item(r.id, r.name, bool(r.is_active)) for r in rows]
