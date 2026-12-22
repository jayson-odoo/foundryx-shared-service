"""Release report: count of embed connections and Feedback tenants to check before the next releases.

    python -m modules.ideation.release_check

Runs in the new backend container before traffic moves (scripts/blue_green_deploy.sh)
and prints exactly two lines; it always exits 0 and never stops a deploy:

    EMBED_PRODUCT_OTHER_TENANT active=<n> all=<n>
    FEEDBACK_WILL_BE_ADDED tenants=<n> with_grill_agent=<n>

First line: embed connections whose saved product is not a product of their own
tenant (no product, or a deleted product of the same tenant, is not counted).
Second line: tenants with Feedback data but no Feedback module row of any status
(not the platform tenant; data = an embed connection, an idea, or a workspace API
key that is not revoked on a same-tenant workspace that is not trashed), and how
many of those have their own ``ideation-grill`` agent.

Each count runs in its own read-only transaction with a statement timeout, a lock
timeout and a time budget; a count that fails or runs out of time prints
``unknown``. Numbers only: the deploy logs are public.
"""

from __future__ import annotations

import time
from typing import Optional, Tuple

from sqlalchemy import exists, inspect, text
from sqlalchemy.orm import Session

LINE = "EMBED_PRODUCT_OTHER_TENANT"
FEEDBACK_LINE = "FEEDBACK_WILL_BE_ADDED"
GRILL_AGENT_KEY = "ideation-grill"

# Both counts together stay well under the deploy's 15 s limit (timeout -k 5 15):
# each count may start statements for COUNT_BUDGET_SECONDS, and the last one is
# cut by statement_timeout, so 2 x (2 s + 3 s) = 10 s at most.
STATEMENT_TIMEOUT_MS = 3000
LOCK_TIMEOUT_MS = 1000
COUNT_BUDGET_SECONDS = 2

_deadline: Optional[float] = None


class CountOutOfTime(Exception):
    """The count used up its budget; it reads as ``unknown``."""


def _check_time() -> None:
    if _deadline is not None and time.monotonic() > _deadline:
        raise CountOutOfTime()


def _present(db: Session, model) -> bool:
    """The model's table exists (a module that was never installed has none)."""
    bind = db.get_bind()
    translate = bind.get_execution_options().get("schema_translate_map") or {}
    schema = model.__table__.schema
    schema = translate.get(schema, schema)
    return inspect(bind).has_table(model.__tablename__, schema=schema)


def embed_product_other_tenant(db: Session) -> Tuple[int, int]:
    """``(active, all)`` connections whose saved product is not their tenant's.
    ``(0, 0)`` when the ideation module is not installed (no table)."""
    from app.models.catalog import Product
    from modules.ideation.models import EmbedConnection

    if not _present(db, EmbedConnection):
        return 0, 0
    _check_time()
    own_product = exists().where(
        Product.id == EmbedConnection.product_id,
        Product.tenant_id == EmbedConnection.tenant_id,
    )
    stale = db.query(EmbedConnection).filter(
        EmbedConnection.product_id.isnot(None),
        EmbedConnection.product_id != "",
        ~own_product,
    )
    active = stale.filter(EmbedConnection.is_active.is_(True)).count()
    _check_time()
    return active, stale.count()


def feedback_will_be_added(db: Session) -> Tuple[int, int]:
    """``(tenants, with_grill_agent)``: tenants with Feedback data and no module row."""
    from app.models.ai import AiAgent
    from app.models.module import Module, TenantModule
    from app.models.tenant import Tenant
    from modules.ideation.models import EmbedConnection, Idea
    from modules.omnichannel.models import Workspace, WorkspaceApiKey

    module = db.query(Module.id).filter(Module.name == "ideation").first()
    installed = set()
    if module is not None:
        installed = {row[0] for row in db.query(TenantModule.tenant_id).filter(TenantModule.module_id == module[0])}
    has_embed, has_ideas = _present(db, EmbedConnection), _present(db, Idea)
    has_keys = _present(db, WorkspaceApiKey) and _present(db, Workspace)

    def has_data(tenant_id: str) -> bool:
        _check_time()
        if has_embed and db.query(EmbedConnection.connection_id).filter(
            EmbedConnection.tenant_id == tenant_id
        ).first():
            return True
        if has_ideas and db.query(Idea.id).filter(Idea.tenant_id == tenant_id).first():
            return True
        if not has_keys:
            return False
        live_key = (
            db.query(WorkspaceApiKey.id)
            .join(
                Workspace,
                (Workspace.id == WorkspaceApiKey.workspace_id) & (Workspace.tenant_id == tenant_id),
            )
            .filter(
                WorkspaceApiKey.tenant_id == tenant_id,
                WorkspaceApiKey.revoked_at.is_(None),
                Workspace.is_trashed.is_(False),
            )
            .first()
        )
        return live_key is not None

    added = [
        tenant_id
        for (tenant_id,) in db.query(Tenant.id).filter(Tenant.is_platform.is_(False))
        if tenant_id not in installed and has_data(tenant_id)
    ]
    with_grill = sum(
        1
        for tenant_id in added
        if _check_time() is None
        and db.query(AiAgent.id).filter(AiAgent.tenant_id == tenant_id, AiAgent.key == GRILL_AGENT_KEY).first()
    )
    return len(added), with_grill


def _open_session() -> Session:
    from app.database import SessionLocal

    return SessionLocal()


def _read(db: Session, count) -> Optional[Tuple[int, int]]:
    """One count in its own read-only transaction with a statement timeout, a
    lock timeout and a time budget; ``None`` when it fails or runs out of time."""
    global _deadline
    try:
        if db.get_bind().dialect.name == "postgresql":
            db.execute(text("SET TRANSACTION READ ONLY"))
            db.execute(text(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT_MS}ms'"))
            db.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT_MS}ms'"))
        _deadline = time.monotonic() + COUNT_BUDGET_SECONDS
        return count(db)
    except Exception:  # noqa: BLE001 - reads as unknown; never print the error (public logs)
        return None
    finally:
        _deadline = None
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    embed: Optional[Tuple[int, int]] = None
    feedback: Optional[Tuple[int, int]] = None
    try:
        db = _open_session()
        try:
            embed = _read(db, embed_product_other_tenant)
            feedback = _read(db, feedback_will_be_added)
        finally:
            db.close()
    except Exception:  # noqa: BLE001 - no session: both lines read unknown
        pass
    print(f"{LINE} active={embed[0]} all={embed[1]}" if embed else f"{LINE} unknown")
    print(f"{FEEDBACK_LINE} tenants={feedback[0]} with_grill_agent={feedback[1]}" if feedback else f"{FEEDBACK_LINE} unknown")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
