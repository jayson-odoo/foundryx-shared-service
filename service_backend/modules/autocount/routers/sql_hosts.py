"""Platform operators: the saved AutoCount connections that are not on the list of
servers inside our network, and Allow.

Mounted ``public`` in the manifest because the platform tenant does not install the
module; ``require_platform_permission`` on every route is the gate. HTTP only.
"""
from __future__ import annotations

from typing import List, Literal

from fastapi import APIRouter, Depends, status
from pydantic import Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_actor_user_id, require_platform_permission
from app.models.user import User
from app.schemas.base import ApiModel

from ..services.sql_host_service import SqlHostService

router = APIRouter()

MANAGE = "integrations.manage"


class NotListedOut(ApiModel):
    model_config = {"from_attributes": True, "populate_by_name": True}

    connectionId: str = Field(validation_alias="connection_id")
    connectionName: str = Field(validation_alias="connection_name")
    workspace: str
    companies: List[str]
    server: str
    reason: Literal["internal", "not_found"]
    inUse: bool = Field(validation_alias="in_use")


@router.get("/not-listed", response_model=List[NotListedOut])
def list_not_listed(
    db: Session = Depends(get_db),
    _user: User = Depends(require_platform_permission(MANAGE)),
):
    return SqlHostService(db).not_listed()


@router.post("/not-listed/{connection_id}/allow", status_code=status.HTTP_204_NO_CONTENT)
def allow_server(
    connection_id: str,
    db: Session = Depends(get_db),
    _user: User = Depends(require_platform_permission(MANAGE)),
    actor_id: str = Depends(get_actor_user_id),
) -> None:
    SqlHostService(db).allow(connection_id, actor_id=actor_id)
