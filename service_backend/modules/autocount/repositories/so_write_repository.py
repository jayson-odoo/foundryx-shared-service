"""Sales Order write ledger repository (plan 19) - pure SQLAlchemy.

Every query filters ``tenant_id`` AND ``company_id`` (AC-13-41).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional, Sequence

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from ..models import SO_PENDING, AcSoWrite


class SoWriteRepository:
    def __init__(self, db: Session):
        self.db = db

    def get(self, tenant_id: str, company_id: str, order_ref: str) -> Optional[AcSoWrite]:
        return (
            self.db.query(AcSoWrite)
            .filter(
                AcSoWrite.tenant_id == tenant_id,
                AcSoWrite.company_id == company_id,
                AcSoWrite.order_ref == order_ref,
            )
            .one_or_none()
        )

    def claim(
        self,
        row_id: str,
        tenant_id: str,
        company_id: str,
        *,
        released_statuses: Sequence[str],
        stale_before: datetime,
        token: str,
        now: datetime,
    ) -> bool:
        """Atomically take the row for ONE attempt.

        Succeeds only when the row is released (``released_statuses``) or is a
        PENDING whose lease started before ``stale_before`` (its holder died).
        A guarded ``UPDATE ... WHERE`` - two racing callers cannot both win.
        Does NOT commit; the caller commits so the claim is durable before any
        AutoCount call.
        """
        count = (
            self.db.query(AcSoWrite)
            .filter(
                AcSoWrite.id == row_id,
                AcSoWrite.tenant_id == tenant_id,
                AcSoWrite.company_id == company_id,
                or_(
                    AcSoWrite.status.in_(list(released_statuses)),
                    and_(
                        AcSoWrite.status == SO_PENDING,
                        or_(
                            AcSoWrite.claimed_at.is_(None),
                            AcSoWrite.claimed_at < stale_before,
                        ),
                    ),
                ),
            )
            .update(
                {
                    AcSoWrite.status: SO_PENDING,
                    AcSoWrite.claimed_at: now,
                    AcSoWrite.claim_token: token,
                },
                synchronize_session=False,
            )
        )
        return count == 1
