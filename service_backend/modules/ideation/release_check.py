"""Release check: embed connections whose saved product is not a product of
their own tenant.

    python -m modules.ideation.release_check

Runs in the new backend container before traffic moves (scripts/blue_green_deploy.sh).
Once the embed product is resolved with the connection's tenant (FOSS-30), these
connections stop working, so the deploy log says how many there are. Same rule
as the use-time check: no product is fine, a deleted product of the same tenant
is fine; any other saved id (another tenant's product, or one that resolves
nowhere) is counted.

Prints exactly one line and always exits 0 (it never stops a deploy):

    EMBED_PRODUCT_OTHER_TENANT active=<n> all=<n>
    EMBED_PRODUCT_OTHER_TENANT unknown        (the counts could not be read)

Numbers only: the deploy logs are public, so no ids, names or error text.
"""

from __future__ import annotations

from typing import Tuple

from sqlalchemy import exists, inspect, text
from sqlalchemy.orm import Session

LINE = "EMBED_PRODUCT_OTHER_TENANT"


def _table_present(db: Session) -> bool:
    from modules.ideation.db import IDEATION_SCHEMA
    from modules.ideation.models import EmbedConnection

    bind = db.get_bind()
    translate = bind.get_execution_options().get("schema_translate_map") or {}
    schema = translate.get(IDEATION_SCHEMA, IDEATION_SCHEMA)
    return inspect(bind).has_table(EmbedConnection.__tablename__, schema=schema)


def embed_product_other_tenant(db: Session) -> Tuple[int, int]:
    """``(active, all)`` connections whose saved product is not their tenant's.
    ``(0, 0)`` when the ideation module is not installed (no table)."""
    from app.models.catalog import Product
    from modules.ideation.models import EmbedConnection

    if not _table_present(db):
        return 0, 0
    own_product = exists().where(
        Product.id == EmbedConnection.product_id,
        Product.tenant_id == EmbedConnection.tenant_id,
    )
    stale = db.query(EmbedConnection).filter(
        EmbedConnection.product_id.isnot(None),
        EmbedConnection.product_id != "",
        ~own_product,
    )
    return stale.filter(EmbedConnection.is_active.is_(True)).count(), stale.count()


def _open_session() -> Session:
    from app.database import SessionLocal

    return SessionLocal()


def main() -> int:
    try:
        db = _open_session()
        try:
            if db.get_bind().dialect.name == "postgresql":
                db.execute(text("SET TRANSACTION READ ONLY"))
            active, total = embed_product_other_tenant(db)
        finally:
            db.rollback()
            db.close()
    except Exception:  # noqa: BLE001 - any failure reads as unknown; never print the error (public logs)
        print(f"{LINE} unknown")
        return 0
    print(f"{LINE} active={active} all={total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
