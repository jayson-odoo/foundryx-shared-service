"""Reads behind the AutoCount server list - pure SQLAlchemy.

    !!  ACROSS TENANTS: only the platform-operator service uses it.  !!

A company is matched to a connection by id AND tenant, so a stored id never
names another tenant's company.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

from sqlalchemy.orm import Session

from app.models.connection import Connection
from app.models.tenant import Tenant

from ..models import AcCompany, AcEntityConfig
from ..sql_provider import SQL_DATABASE_PROVIDER_KEY


class SqlHostRepository:
    def __init__(self, db: Session):
        self.db = db

    def connections(self) -> List[Tuple[Connection, str]]:
        """Every ``sql_database`` connection with its workspace name."""
        return (
            self.db.query(Connection, Tenant.name)
            .join(Tenant, Tenant.id == Connection.tenant_id)
            .filter(Connection.provider == SQL_DATABASE_PROVIDER_KEY)
            .order_by(Tenant.name, Connection.name, Connection.id)
            .all()
        )

    def connection(self, connection_id: str) -> Optional[Connection]:
        return (
            self.db.query(Connection)
            .filter(Connection.id == connection_id, Connection.provider == SQL_DATABASE_PROVIDER_KEY)
            .first()
        )

    def uses(self) -> List[Tuple[str, str, str]]:
        """(tenant id, connection id, company name) for every place a company
        reads or writes through a connection: its own, its write and line notes
        ones, and each entity task's."""
        name = (AcCompany.name, AcCompany.company_name, AcCompany.database_name)
        out: List[Tuple[str, str, str]] = []
        for tenant_id, own, write, notes, label, company_name, database in self.db.query(
            AcCompany.tenant_id,
            AcCompany.connection_id,
            AcCompany.write_connection_id,
            AcCompany.line_notes_connection_id,
            *name,
        ):
            out += [(tenant_id, used, label or company_name or database) for used in (own, write, notes) if used]
        task_connection = AcEntityConfig.source_config["connectionId"].as_string()
        for tenant_id, used, label, company_name, database in (
            self.db.query(AcEntityConfig.tenant_id, task_connection, *name)
            .join(
                AcCompany,
                (AcCompany.id == AcEntityConfig.company_id) & (AcCompany.tenant_id == AcEntityConfig.tenant_id),
            )
            .filter(AcEntityConfig.source_config.isnot(None))
            .distinct()
        ):
            if used:
                out.append((tenant_id, used, label or company_name or database))
        return out
