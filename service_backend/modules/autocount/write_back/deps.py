"""FastAPI dependency for the write-back gateway routes (plan 55 S5)."""

from __future__ import annotations

from fastapi import Depends
from sqlalchemy.orm import Session

from app.database import get_db
from modules.autocount.write_back.operations import OperationService
from modules.autocount.write_back.primitives import PrimitiveService
from modules.autocount.write_back.project_registration import ProjectRegistrationService
from modules.autocount.write_back.service import WriteBackService
from modules.autocount.write_back.till_orders import TillOrderService


def get_write_back_service(db: Session = Depends(get_db)) -> WriteBackService:
    return WriteBackService(db)


def get_primitive_service(db: Session = Depends(get_db)) -> PrimitiveService:
    return PrimitiveService(db)


def get_operation_service(db: Session = Depends(get_db)) -> OperationService:
    return OperationService(db)


def get_project_registration_service(db: Session = Depends(get_db)) -> ProjectRegistrationService:
    return ProjectRegistrationService(db)


def get_till_order_service(
    db: Session = Depends(get_db),
    prims: PrimitiveService = Depends(get_primitive_service),
    ops: OperationService = Depends(get_operation_service),
) -> TillOrderService:
    """SS-AUTOCOUNT-SO-WRITE: the till-order layer over the SAME request's gateway services."""
    return TillOrderService(db, ops, prims)
