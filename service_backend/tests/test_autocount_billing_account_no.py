"""SS-ACCOUNT-NO - AutoCount's posting account on every billing line (contract 2.18).

The CRM counts a billing line as sales by its posting account (500*, 510*), so
each IV / CS / CN / DN line carries the LINE's own ``AccNo`` as ``account_no``
(never the item's, the debtor's, or GL). Sent only to a CRM advertising
contract >= 2.18 (its ingest is ``extra="forbid"``). Existing tasks keep a
stored ``lineQuery``: the backfill (module Alembic 0055) rewrites it only when
it is byte-identical to the frozen pre-lane preset text. All values are fake.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from decimal import Decimal
from pathlib import Path
from typing import List

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.connection import Connection
from app.secrets import encrypt_secret
from modules.autocount.canonical.documents import (
    ACCOUNT_NO_MIN_CONTRACT,
    BILLING_DOCUMENT_MODELS,
    ENTITY_CASH_SALE,
    ENTITY_CREDIT_NOTE,
    ENTITY_DEBIT_NOTE,
    ENTITY_INVOICE,
    CanonicalBillingDocumentLine,
)
from modules.autocount.mapping import SCOPE_LINE
from modules.autocount.mapping_catalog import line_accepted_field_names
from modules.autocount.models import SOURCE_IMPL_SQL_DB, AcCompany, AcEntityConfig, AcFieldMapping
from modules.autocount.presets import DOCUMENT_PRESETS
from modules.autocount.sinks_sorento import (
    ACCOUNT_NO_CONTRACT_VERSION,
    PACKAGE_LINES_CONTRACT_VERSION,
    ContractVersion,
    SorentoSink,
)

from tests.test_autocount_billing_feed import DB, LINE_WIRE_KEYS, _engine, _iv_line, _iv_row, _ok

BILLING_ENTITIES = (ENTITY_INVOICE, ENTITY_CASH_SALE, ENTITY_CREDIT_NOTE, ENTITY_DEBIT_NOTE)
LINE_TABLES = {
    ENTITY_INVOICE: "IVDTL", ENTITY_CASH_SALE: "CSDTL",
    ENTITY_CREDIT_NOTE: "CNDTL", ENTITY_DEBIT_NOTE: "DNDTL",
}
NEW = ContractVersion(2, 18)
OLD = ContractVersion(2, 17)


def _record(entity_type: str = ENTITY_INVOICE, *lines: dict):
    lines = lines or (_iv_line(AccNo="500-0000"),)
    mapped = _engine(entity_type).map_document(_iv_row(_lines=list(lines)))
    assert mapped.ok, [e.message() for e in mapped.errors]
    return mapped.record


# ── preset ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
def test_every_billing_preset_selects_the_lines_own_account(entity_type):
    preset = DOCUMENT_PRESETS[entity_type]
    assert "d.AccNo AS AccNo" in preset.line_query
    assert f"FROM {{database}}.dbo.{LINE_TABLES[entity_type]} AS d" in preset.line_query
    # The LINE's own column - never the item's, the debtor's or GL's.
    assert not re.search(r"\b(i|c|g)\.AccNo\b", preset.line_query)
    assert "GLDTL" not in preset.line_query
    rows = {f.source_path: (f.canonical_field, f.transform, f.enabled, f.required) for f in preset.line}
    assert rows["AccNo"] == ("account_no", "string", True, False)


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
def test_the_header_and_fingerprint_are_unchanged(entity_type):
    """Contract section 6: the fingerprint is left alone (the db3 LastModified
    check decides whether an AccNo aggregate is ever needed)."""
    preset = DOCUMENT_PRESETS[entity_type]
    assert "AccNo" not in preset.fingerprint_query
    assert "d.AccNo" not in preset.header_query


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
def test_the_catalog_maps_account_no_and_does_not_require_it(entity_type):
    from modules.autocount.mapping_catalog import line_required_field_names

    assert "account_no" in line_accepted_field_names(entity_type)
    assert "account_no" not in line_required_field_names(entity_type)


# ── mapping ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
def test_each_line_carries_its_own_account(entity_type):
    record = _record(
        entity_type,
        _iv_line(DtlKey=1, AccNo="500-0000"),
        _iv_line(DtlKey=2, AccNo=" 510-0000 "),
    )
    assert [line.account_no for line in record.lines] == ["500-0000", "510-0000"]


@pytest.mark.parametrize("blank", ["", "   ", None])
def test_a_blank_account_is_null(blank):
    [line] = _record(ENTITY_INVOICE, _iv_line(AccNo=blank)).lines
    assert line.account_no is None


def test_the_package_parent_and_child_each_send_their_own_account():
    record = _record(
        ENTITY_INVOICE,
        _iv_line(DtlKey=10, ItemCode=None, ItemAutoKey=None, ParentDtlKey=0, AccNo="500-0000"),
        _iv_line(DtlKey=11, ParentDtlKey=10, AccNo="510-0000"),
    )
    payload = record.sink_payload(advertised_contract=NEW)
    parent, child = payload["lines"]
    assert (parent["account_no"], parent["parent_line_ref"]) == ("500-0000", None)
    assert (child["account_no"], child["parent_line_ref"]) == ("510-0000", parent["source_ref"])


def test_the_account_survives_the_staged_json_round_trip():
    record = _record()
    again = type(record).model_validate_json(record.model_dump_json())
    assert again.sink_payload(advertised_contract=NEW) == record.sink_payload(advertised_contract=NEW)
    assert again.lines[0].account_no == "500-0000"


def test_the_model_caps_the_account_at_20():
    CanonicalBillingDocumentLine(source_ref="x", account_no="5" * 20)
    with pytest.raises(ValueError):
        CanonicalBillingDocumentLine(source_ref="x", account_no="5" * 21)


# ── wire (contract 2.18 gate) ────────────────────────────────────────────────


def test_the_gate_is_2_18():
    assert ACCOUNT_NO_MIN_CONTRACT == (2, 18)
    assert (ACCOUNT_NO_CONTRACT_VERSION.major, ACCOUNT_NO_CONTRACT_VERSION.minor) == (2, 18)


@pytest.mark.parametrize("advertised", [None, ContractVersion(2, 6), PACKAGE_LINES_CONTRACT_VERSION, ContractVersion(2, 16), OLD, 2.18])
def test_an_older_crm_never_gets_the_key(advertised):
    """A bare float cannot carry a two-digit minor, so 2.18 reads as major 2."""
    for line in _record().sink_payload(advertised_contract=advertised)["lines"]:
        assert "account_no" not in line


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
@pytest.mark.parametrize("advertised", [NEW, ContractVersion(2, 19), ContractVersion(3, 0)])
def test_a_2_18_crm_gets_the_key_on_every_line(entity_type, advertised):
    record = _record(entity_type, _iv_line(DtlKey=1, AccNo="500-0000"), _iv_line(DtlKey=2, AccNo=""))
    lines = record.sink_payload(advertised_contract=advertised)["lines"]
    assert [line["account_no"] for line in lines] == ["500-0000", None]
    for line in lines:
        assert LINE_WIRE_KEYS | {"account_no"} <= set(line)


def test_the_account_is_a_wire_field_not_a_link_input():
    assert CanonicalBillingDocumentLine.ACCOUNT_FIELDS == ("account_no",)
    assert "account_no" not in CanonicalBillingDocumentLine.SINK_FIELDS
    assert "account_no" not in CanonicalBillingDocumentLine.LINK_INPUT_FIELDS
    for model in BILLING_DOCUMENT_MODELS.values():
        assert model.model_fields["lines"].annotation.__args__[0] is CanonicalBillingDocumentLine


@pytest.mark.parametrize("advertised,expected", [(None, False), (OLD, False), (NEW, True)])
def test_the_sink_sends_the_account_on_the_advertised_contract(advertised, expected):
    requests: List[httpx.Request] = []

    def handle(request):
        requests.append(request)
        return _ok(request)

    sink = SorentoSink(base_url="http://x", api_key="k", entity_type=ENTITY_INVOICE,
                       company_code="ABC", contract_version=2,
                       transport=httpx.MockTransport(handle))
    sink.advertised_contract_version = advertised
    [result] = sink.write_batch([_record()], request_id="t")
    assert result.delivered is True
    [line] = json.loads(requests[0].content)["records"][0]["lines"]
    assert ("account_no" in line) is expected
    if expected:
        assert line["account_no"] == "500-0000"


# ── backfill (module 0.27.0 / Alembic 0055) ──────────────────────────────────


@pytest.fixture()
def db(session_factory):
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


def _company(db, database: str, tenant_id: str = DEFAULT_TENANT_ID) -> AcCompany:
    api = Connection(
        tenant_id=tenant_id, provider="autocount", type="erp", name=f"AC {database}",
        config_json={"baseUrl": "https://ac.example.com", "userId": "ADMIN"},
        credentials_json=encrypt_secret({"appId": "app-1", "password": "secret"}),
        is_active=True,
    )
    db.add(api)
    db.flush()
    company = AcCompany(
        tenant_id=tenant_id, connection_id=api.id, database_name=database,
        company_name=f"{database} Sdn Bhd", name=database, is_active=True,
    )
    db.add(company)
    db.commit()
    db.refresh(company)
    return company


def _config(db, company, entity_type, *, line_query=None, line_columns=None) -> str:
    from modules.autocount.backfill import _PRE_ACCOUNT_NO_BILLING_LINE_QUERIES

    if line_query is None:
        line_query = _PRE_ACCOUNT_NO_BILLING_LINE_QUERIES[entity_type].replace(
            "{database}", company.database_name,
        )
    config = AcEntityConfig(
        tenant_id=company.tenant_id, company_id=company.id, entity_type=entity_type,
        source_impl=SOURCE_IMPL_SQL_DB,
    )
    config.source_config = {"connectionId": "conn-x", "lineQuery": line_query}
    config.line_result_columns = line_columns
    db.add(config)
    db.commit()
    return config.id


def _rows(db, company_id, entity_type, canonical_field="account_no") -> List[AcFieldMapping]:
    return db.query(AcFieldMapping).filter(
        AcFieldMapping.company_id == company_id,
        AcFieldMapping.entity_type == entity_type,
        AcFieldMapping.scope == SCOPE_LINE,
        AcFieldMapping.canonical_field == canonical_field,
    ).all()


def _run(db, **kwargs) -> int:
    from modules.autocount.backfill import backfill_billing_account_no

    touched = backfill_billing_account_no(db, schema=None, **kwargs)
    db.commit()
    db.expire_all()
    return touched


def test_the_frozen_texts_are_todays_preset():
    from modules.autocount.backfill import (
        _ACCOUNT_NO_BILLING_LINE_QUERIES,
        _PRE_ACCOUNT_NO_BILLING_LINE_QUERIES,
    )

    assert set(_PRE_ACCOUNT_NO_BILLING_LINE_QUERIES) == set(BILLING_ENTITIES)
    assert set(_ACCOUNT_NO_BILLING_LINE_QUERIES) == set(BILLING_ENTITIES)
    for entity_type in BILLING_ENTITIES:
        new = _ACCOUNT_NO_BILLING_LINE_QUERIES[entity_type]
        assert new == DOCUMENT_PRESETS[entity_type].line_query, entity_type
        # The pre-lane text is the preset minus the one column, nothing else.
        assert new.replace(", d.AccNo AS AccNo", "", 1) == _PRE_ACCOUNT_NO_BILLING_LINE_QUERIES[entity_type]
        assert "AccNo" not in _PRE_ACCOUNT_NO_BILLING_LINE_QUERIES[entity_type]


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
def test_a_stock_task_is_rewritten_and_gets_its_row(db, entity_type):
    company = _company(db, f"FAKE_DB_ACC_{entity_type.upper()}")
    config_id = _config(db, company, entity_type, line_columns=["DocKey", "DtlKey", "SubTotal"])

    assert _run(db) == 2  # the task + one row
    after = db.get(AcEntityConfig, config_id)
    assert after.source_config["lineQuery"] == DOCUMENT_PRESETS[entity_type].line_query.replace(
        "{database}", company.database_name,
    )
    assert after.source_config["connectionId"] == "conn-x"
    assert after.line_result_columns == ["DocKey", "DtlKey", "SubTotal", "AccNo"]
    [row] = _rows(db, company.id, entity_type)
    assert (row.source_path, row.transform, row.is_enabled, row.is_required) == (
        "AccNo", "string", True, False,
    )
    assert _run(db) == 0  # idempotent
    assert len(_rows(db, company.id, entity_type)) == 1


def test_a_never_previewed_task_keeps_null_columns(db):
    company = _company(db, "FAKE_DB_ACC_NULL")
    config_id = _config(db, company, ENTITY_INVOICE, line_columns=None)
    assert _run(db) == 2
    assert db.get(AcEntityConfig, config_id).line_result_columns is None


def test_an_operator_row_on_the_target_is_never_duplicated(db):
    company = _company(db, "FAKE_DB_ACC_OWN")
    _config(db, company, ENTITY_CREDIT_NOTE)
    db.add(AcFieldMapping(
        id=str(uuid.uuid4()), tenant_id=DEFAULT_TENANT_ID, company_id=company.id,
        entity_type=ENTITY_CREDIT_NOTE, scope=SCOPE_LINE, source_path="MyAcc",
        canonical_field="account_no", transform="string", is_required=False,
        is_enabled=False, sort_order=5,
    ))
    db.commit()
    assert _run(db) == 1  # the task only
    [row] = _rows(db, company.id, ENTITY_CREDIT_NOTE)
    assert (row.source_path, row.is_enabled) == ("MyAcc", False)


def test_a_customised_query_is_left_alone_with_one_warning(db, caplog):
    company = _company(db, "FAKE_DB_ACC_CUSTOM")
    custom = "SELECT d.DocKey AS DocKey, d.DtlKey AS DtlKey FROM X AS d WHERE d.DocKey = :doc_key"
    config_id = _config(db, company, ENTITY_DEBIT_NOTE, line_query=custom, line_columns=["DocKey"])
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        assert _run(db) == 0
    after = db.get(AcEntityConfig, config_id)
    assert after.source_config["lineQuery"] == custom
    assert after.line_result_columns == ["DocKey"]
    assert _rows(db, company.id, ENTITY_DEBIT_NOTE) == []
    warnings = [r for r in caplog.records if "account-no backfill" in r.getMessage()]
    assert len(warnings) == 1
    assert config_id in warnings[0].getMessage()


def test_a_blank_query_is_skipped_silently(db, caplog):
    company = _company(db, "FAKE_DB_ACC_BLANK")
    config_id = _config(db, company, ENTITY_INVOICE, line_query="")
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        assert _run(db) == 0
    assert db.get(AcEntityConfig, config_id).source_config["lineQuery"] == ""
    assert not [r for r in caplog.records if "account-no backfill" in r.getMessage()]


def test_other_entities_are_never_touched(db):
    from modules.autocount.backfill import _PRE_ACCOUNT_NO_BILLING_LINE_QUERIES

    company = _company(db, "FAKE_DB_ACC_SO")
    text = _PRE_ACCOUNT_NO_BILLING_LINE_QUERIES[ENTITY_INVOICE].replace("{database}", company.database_name)
    config_id = _config(db, company, "sales_order", line_query=text)
    assert _run(db) == 0
    assert db.get(AcEntityConfig, config_id).source_config["lineQuery"] == text


def test_the_pass_scopes_to_one_tenant(db):
    company = _company(db, "FAKE_DB_ACC_SCOPE")
    config_id = _config(db, company, ENTITY_INVOICE)
    assert _run(db, tenant_id="some-other-tenant") == 0
    assert "AccNo" not in db.get(AcEntityConfig, config_id).source_config["lineQuery"]
    assert _run(db, tenant_id=DEFAULT_TENANT_ID) == 2


@pytest.mark.parametrize("from_version,rewritten", [("0.25.0", True), ("0.26.0", True), ("0.27.0", False)])
def test_update_tenant_runs_the_pass_below_0_27_only(db, from_version, rewritten):
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, f"FAKE_DB_ACC_UPD_{from_version.replace('.', '')}")
    config_id = _config(db, company, ENTITY_INVOICE)
    update_tenant(db, DEFAULT_TENANT_ID, from_version)
    db.commit()
    db.expire_all()
    after = db.get(AcEntityConfig, config_id)
    assert ("d.AccNo AS AccNo" in after.source_config["lineQuery"]) is rewritten


def test_the_manifest_is_at_least_0_27_0():
    manifest = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "manifest.json"
    version = json.loads(manifest.read_text())["version"]
    assert tuple(int(p) for p in version.split(".")) >= (0, 27, 0)


def test_module_migration_0055_runs_the_pass():
    versions = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "alembic" / "versions"
    [path] = list(versions.glob("0055_*.py"))
    text = path.read_text()
    revision = re.search(r'^revision: str = "([^"]+)"', text, re.M).group(1)
    assert len(revision) <= 32
    assert re.search(r'^down_revision[^=]*= "0054_autocount_area_region"', text, re.M)
    assert "backfill_billing_account_no" in text


def test_update_tenant_chains_the_package_pass_into_this_one(db):
    """A stock invoice task still on the pre-package text (module < 0.22)
    ends on today's preset after one update_tenant: package-lines first,
    then this pass reads its output."""
    from modules.autocount.backfill import _PRE_PACKAGE_BILLING_LINE_QUERIES
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, "FAKE_DB_ACC_CHAIN")
    config_id = _config(
        db, company, ENTITY_INVOICE,
        line_query=_PRE_PACKAGE_BILLING_LINE_QUERIES[ENTITY_INVOICE].replace(
            "{database}", company.database_name,
        ),
    )
    update_tenant(db, DEFAULT_TENANT_ID, "0.21.0")
    db.commit()
    db.expire_all()
    assert db.get(AcEntityConfig, config_id).source_config["lineQuery"] == (
        DOCUMENT_PRESETS[ENTITY_INVOICE].line_query.replace("{database}", company.database_name)
    )
    fields = {r.canonical_field for r in db.query(AcFieldMapping).filter(
        AcFieldMapping.company_id == company.id, AcFieldMapping.scope == SCOPE_LINE,
    )}
    assert {"parent_dtl_key", "account_no"} <= fields


# ── one shared contract gate (standing rule: reuse functions) ────────────────

def test_every_contract_gate_uses_the_one_shared_comparison():
    from modules.autocount.canonical import documents as d

    gates = {
        d.advertises_replaces_line_ref: d.REPLACES_LINE_REF_MIN_CONTRACT,
        d.advertises_package_lines: d.PACKAGE_LINES_MIN_CONTRACT,
        d.advertises_account_no: d.ACCOUNT_NO_MIN_CONTRACT,
        d.advertises_further_desc_rtf: d.FURTHER_DESC_RTF_MIN_CONTRACT,
    }
    for gate, (major, minor) in gates.items():
        at = type("V", (), {"major": major, "minor": minor})()
        below = type("V", (), {"major": major, "minor": minor - 1})()
        assert gate(at) is d.advertises_at_least(at, (major, minor)) is True
        assert gate(below) is d.advertises_at_least(below, (major, minor)) is False
        assert gate(None) is False
    assert d.advertises_at_least(3.0, (2, 18)) is True
    assert d.advertises_at_least(2.18, (2, 18)) is False  # a float only counts by its major
