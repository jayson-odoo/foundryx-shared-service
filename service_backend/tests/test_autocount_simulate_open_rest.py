"""F1213: Simulate mapping reads an open-API task's flat record by the task's own key, as the run does."""
import pytest

from app.models.connection import Connection
from modules.autocount.canonical.masters import ENTITY_CUSTOMER
from modules.autocount.mapping import SCOPE_HEADER
from modules.autocount.models import (
    SOURCE_IMPL_AUTOCOUNT_HTTP, SOURCE_IMPL_SQL_DB, AcCompany, AcEntityConfig, AcFieldMapping,
)
from modules.autocount.services.company_service import CompanyService, MappingWriteRow
from tests.conftest import DEFAULT_TENANT_ID


@pytest.fixture
def db(session_factory):
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


def _company(db, source_impl: str, key_name: str) -> AcCompany:
    connection = Connection(
        tenant_id=DEFAULT_TENANT_ID, provider="autocount", type="erp", name="Made up", is_active=True,
        config_json={"baseUrl": "https://made-up.example.com/api", "auth": "none"},
    )
    db.add(connection)
    db.flush()
    company = AcCompany(
        tenant_id=DEFAULT_TENANT_ID, connection_id=connection.id, database_name="MADE-UP",
        company_name="Made up", name="Made up", is_active=True,
    )
    db.add(company)
    db.flush()
    db.add(AcEntityConfig(
        tenant_id=DEFAULT_TENANT_ID, company_id=company.id, entity_type=ENTITY_CUSTOMER, source_impl=source_impl,
        source_config={"connectionId": connection.id, "path": "/debtorbypage", key_name: ["AccNo"]},
        result_columns=["AccNo", "CompanyName"],
    ))
    for order, (source, field) in enumerate([("AccNo", "code"), ("CompanyName", "name")]):
        db.add(AcFieldMapping(
            tenant_id=DEFAULT_TENANT_ID, company_id=company.id, entity_type=ENTITY_CUSTOMER, scope=SCOPE_HEADER,
            source_path=source, canonical_field=field, transform="string", is_required=False, is_enabled=True,
            sort_order=order,
        ))
    db.commit()
    return company


@pytest.mark.parametrize("draft", [False, True])
@pytest.mark.parametrize("source_impl,key_name", [
    (SOURCE_IMPL_AUTOCOUNT_HTTP, "keyFields"), (SOURCE_IMPL_SQL_DB, "keyColumns"),
])
def test_a_valid_flat_customer_passes_the_simulation(db, source_impl, key_name, draft):
    company = _company(db, source_impl, key_name)
    rows = [MappingWriteRow("AccNo", "string", "code"), MappingWriteRow("CompanyName", "string", "name")]
    result = CompanyService(db).simulate_mapping(
        DEFAULT_TENANT_ID, company.id, ENTITY_CUSTOMER, {"AccNo": "300-X001", "CompanyName": "Made up trading"},
        rows if draft else None,
    )
    assert result["ok"] is True, result["errors"]
    assert result["sourceRef"].endswith("300-X001") and result["docNo"] == "300-X001"
    assert result["record"]["code"] == "300-X001" and result["record"]["name"] == "Made up trading"


def test_a_record_without_its_key_is_still_refused_and_names_the_key(db):
    company = _company(db, SOURCE_IMPL_AUTOCOUNT_HTTP, "keyFields")
    result = CompanyService(db).simulate_mapping(
        DEFAULT_TENANT_ID, company.id, ENTITY_CUSTOMER, {"CompanyName": "Made up trading"},
    )
    assert result["ok"] is False
    assert "AccNo" in str(result["errors"]) and "AutoKey" not in str(result["errors"])
