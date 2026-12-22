"""The tenant ids present in a large table, without reading the whole table
(SS-MEM-TRIM).

``SELECT DISTINCT tenant_id FROM t`` reads every index entry (Postgres 16 has
no skip scan), so a per-minute retention prune paid O(rows) on every tick:
~140 ms of three parallel workers at 2M ``integration_activity`` rows, growing
with the table. This recursive "loose index scan" walks the ``tenant_id``
index once per tenant instead (0.2 ms on the same table) and returns the SAME
set: every non-NULL tenant id that has at least one row.
"""
from typing import List, Type

from sqlalchemy import text
from sqlalchemy.orm import Session


def distinct_tenant_ids(db: Session, model: Type) -> List[str]:
    table = model.__table__
    name = f"{table.schema}.{table.name}" if table.schema else table.name
    sql = text(
        f"""
        WITH RECURSIVE t(tid) AS (
            SELECT min(tenant_id) FROM {name}
            UNION ALL
            SELECT (SELECT min(tenant_id) FROM {name} WHERE tenant_id > t.tid)
            FROM t WHERE t.tid IS NOT NULL
        )
        SELECT tid FROM t WHERE tid IS NOT NULL
        """
    )
    return [row[0] for row in db.execute(sql)]
