"""DELIVERY-BRANCH-S5-SS - AutoCount ``BranchCode`` on SO + billing headers, and
the linked DO refs on every billing record (contract 2.20).

The CRM searches and scopes deliveries by branch (a dealer may see only some
of a customer's branches), so the SO and the billing documents carry the
document's own ``BranchCode`` as ``branch_code``. A billing record also names
the delivery orders its lines came from as ``do_refs`` (the DO feed's own
``source_ref``, ``{book}:DO:{DocKey}``), from the exact ``DODTL`` key link the
lines already resolve (owner rule: exact links only, never a DO number match).
Both reach only a CRM advertising contract >= 2.20 (its ingest is
``extra="forbid"``); below that the payload is byte-identical to today.
Existing tasks keep a STORED header ``query``: the backfill rewrites it only
when byte-identical to the frozen pre-lane preset text. All values are fake.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from pathlib import Path
from typing import List

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.connection import Connection
from app.secrets import encrypt_secret
from modules.autocount.canonical.documents import (
    BILLING_DOCUMENT_MODELS,
    DELIVERY_BRANCH_MIN_CONTRACT,
    ENTITY_CASH_SALE,
    ENTITY_CREDIT_NOTE,
    ENTITY_DEBIT_NOTE,
    ENTITY_INVOICE,
    ENTITY_SALES_ORDER,
    CanonicalBillingDocument,
    CanonicalSalesOrder,
)
from modules.autocount.mapping import SCOPE_HEADER, MappingEngine, MappingRow
from modules.autocount.mapping_catalog import accepted_field_names
from modules.autocount.models import SOURCE_IMPL_SQL_DB, AcCompany, AcEntityConfig, AcFieldMapping
from modules.autocount.presets import DOCUMENT_PRESETS
from modules.autocount.sinks_sorento import (
    DELIVERY_BRANCH_CONTRACT_VERSION,
    ContractVersion,
    SorentoSink,
)

from tests.test_autocount_billing_feed import (
    BOOK,
    DB,
    HEADER_WIRE_KEYS,
    _engine,
    _iv_line,
    _iv_row,
    _ok,
)

BILLING_ENTITIES = (ENTITY_INVOICE, ENTITY_CASH_SALE, ENTITY_CREDIT_NOTE, ENTITY_DEBIT_NOTE)
HEADER_ENTITIES = (ENTITY_SALES_ORDER,) + BILLING_ENTITIES
HEADER_TABLES = {
    ENTITY_SALES_ORDER: "SO", ENTITY_INVOICE: "IV", ENTITY_CASH_SALE: "CS",
    ENTITY_CREDIT_NOTE: "CN", ENTITY_DEBIT_NOTE: "DN",
}
NEW = ContractVersion(2, 20)
OLD = ContractVersion(2, 19)


def _billing(entity_type: str = ENTITY_INVOICE, *lines: dict, **header):
    lines = lines or (_iv_line(),)
    mapped = _engine(entity_type).map_document(_iv_row(_lines=list(lines), **header))
    assert mapped.ok, [e.message() for e in mapped.errors]
    return mapped.record


def _do_line(dtl_key: int, do_doc_key, **overrides) -> dict:
    return _iv_line(
        DtlKey=dtl_key, FromDocType="DO", FromDocNo=f"DO-{do_doc_key}", FromDocDtlKey=900 + dtl_key,
        LinkSODocKey=None, LinkDODocKey=do_doc_key, **overrides,
    )


def _so_engine() -> MappingEngine:
    from modules.autocount.mapping import flat_profile

    preset = DOCUMENT_PRESETS[ENTITY_SALES_ORDER]
    rows = [
        MappingRow(f.source_path, f.canonical_field, f.transform, SCOPE_HEADER,
                   is_required=f.required, is_enabled=f.enabled, formula=f.formula)
        for f in preset.header
    ]
    return MappingEngine(
        rows, entity_type=ENTITY_SALES_ORDER,
        profile=flat_profile(ENTITY_SALES_ORDER, list(preset.key_columns)),
        database_name=DB,
    )


def _so(branch="HQ") -> CanonicalSalesOrder:
    raw = {
        "DocKey": 501, "DocNo": "SO-0001", "Cancelled": "F", "BranchCode": branch,
        "DebtorCode": "300-X001", "LastModified": "2026-12-01T10:00:00",
    }
    mapped = _so_engine().map_document(raw)
    assert mapped.ok, [e.message() for e in mapped.errors]
    return mapped.record


# ── presets (AC-77-01 / AC-77-02) ────────────────────────────────────────────


@pytest.mark.parametrize("entity_type", HEADER_ENTITIES)
def test_every_header_preset_selects_the_documents_own_branch(entity_type):
    preset = DOCUMENT_PRESETS[entity_type]
    assert "h.BranchCode AS BranchCode" in preset.header_query
    assert f"FROM {{database}}.dbo.{HEADER_TABLES[entity_type]} AS h" in preset.header_query
    # The document's own column - never the debtor's.
    assert "c.BranchCode" not in preset.header_query
    rows = {f.source_path: (f.canonical_field, f.transform, f.enabled, f.required) for f in preset.header}
    assert rows["BranchCode"] == ("branch_code", "string", True, False)


@pytest.mark.parametrize("entity_type", HEADER_ENTITIES)
def test_the_line_query_and_fingerprint_are_unchanged(entity_type):
    preset = DOCUMENT_PRESETS[entity_type]
    assert "BranchCode" not in preset.line_query
    assert "BranchCode" not in (preset.fingerprint_query or "")


@pytest.mark.parametrize("entity_type", HEADER_ENTITIES)
def test_the_catalog_maps_branch_code_and_does_not_require_it(entity_type):
    from modules.autocount.mapping_catalog import required_field_names

    assert "branch_code" in accepted_field_names(entity_type)
    assert "branch_code" not in required_field_names(entity_type)


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
def test_do_refs_is_minted_never_a_mapping_target(entity_type):
    assert "do_refs" in CanonicalBillingDocument.UNMAPPED_FIELDS
    assert "do_refs" not in accepted_field_names(entity_type)


# ── mapping: branch_code ─────────────────────────────────────────────────────


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
def test_each_billing_document_carries_its_own_branch(entity_type):
    assert _billing(entity_type, BranchCode=" BR-02 ").branch_code == "BR-02"


@pytest.mark.parametrize("blank", ["", "   ", None])
def test_a_blank_branch_is_null(blank):
    assert _billing(ENTITY_INVOICE, BranchCode=blank).branch_code is None
    assert _so(blank).branch_code is None


def test_the_sales_order_carries_its_branch():
    assert _so(" HQ ").branch_code == "HQ"


# ── mapping: do_refs (AC-77-03) ──────────────────────────────────────────────


def test_an_invoice_names_each_linked_do_once_in_line_order():
    record = _billing(
        ENTITY_INVOICE,
        _do_line(1, 7002),
        _do_line(2, 7001),
        _do_line(3, 7002),
        _iv_line(DtlKey=4),  # an SO-sourced line names no DO
    )
    assert record.do_refs == [f"{BOOK}:DO:7002", f"{BOOK}:DO:7001"]


def test_the_do_ref_is_the_do_feeds_own_source_ref():
    from modules.autocount.doc_feed.constants import FEED_DELIVERY_ORDERS
    from modules.autocount.doc_feed.records import source_ref

    [ref] = _billing(ENTITY_INVOICE, _do_line(1, 7001)).do_refs
    assert ref == source_ref(FEED_DELIVERY_ORDERS, BOOK, {"DocKey": 7001})


def test_the_do_line_ref_and_the_do_ref_agree():
    record = _billing(ENTITY_CASH_SALE, _do_line(1, 7001))
    assert record.lines[0].from_line_ref.startswith(record.do_refs[0] + ":")


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
def test_no_do_link_is_an_empty_list(entity_type):
    assert _billing(entity_type, _iv_line(DtlKey=1)).do_refs == []


def test_a_do_number_without_its_line_key_is_never_matched():
    """A 2025-26 DO line carries only FromDocNo: no DO ref is guessed from it."""
    line = _iv_line(DtlKey=1, FromDocType="DO", FromDocNo="DO-1", FromDocDtlKey=None,
                    LinkSODocKey=None, LinkDODocKey=None)
    assert _billing(ENTITY_INVOICE, line).do_refs == []


def test_do_refs_survive_the_staged_json_round_trip():
    record = _billing(ENTITY_INVOICE, _do_line(1, 7001), BranchCode="BR-02")
    again = type(record).model_validate_json(record.model_dump_json())
    assert again.sink_payload(advertised_contract=NEW) == record.sink_payload(advertised_contract=NEW)


# ── wire (contract 2.20 gate, AC-77-04) ──────────────────────────────────────


def test_the_gate_is_2_20():
    assert DELIVERY_BRANCH_MIN_CONTRACT == (2, 20)
    assert (DELIVERY_BRANCH_CONTRACT_VERSION.major, DELIVERY_BRANCH_CONTRACT_VERSION.minor) == (2, 20)


@pytest.mark.parametrize("advertised", [None, ContractVersion(2, 6), ContractVersion(2, 18), OLD, 2.20])
def test_an_older_crm_gets_todays_billing_payload(advertised):
    payload = _billing(ENTITY_INVOICE, _do_line(1, 7001), BranchCode="BR-02").sink_payload(
        advertised_contract=advertised,
    )
    assert set(payload) == HEADER_WIRE_KEYS


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
@pytest.mark.parametrize("advertised", [NEW, ContractVersion(2, 21), ContractVersion(3, 0)])
def test_a_2_20_crm_gets_branch_and_do_refs_on_every_billing_type(entity_type, advertised):
    lines = (_do_line(1, 7001),) if entity_type in (ENTITY_INVOICE, ENTITY_CASH_SALE) else (_iv_line(),)
    payload = _billing(entity_type, *lines, BranchCode="BR-02").sink_payload(advertised_contract=advertised)
    # EINVOICE-LINK-SS (2.21) adds its own keys on top; this lane's set is the rest.
    later = set(CanonicalBillingDocument.EINVOICE_FIELDS)
    assert set(payload) - later == HEADER_WIRE_KEYS | {"branch_code", "do_refs"}
    assert payload["branch_code"] == "BR-02"
    expected = [f"{BOOK}:DO:7001"] if entity_type in (ENTITY_INVOICE, ENTITY_CASH_SALE) else []
    assert payload["do_refs"] == expected


def test_a_blank_branch_goes_out_as_null_to_clear_it():
    payload = _billing(ENTITY_INVOICE, BranchCode="").sink_payload(advertised_contract=NEW)
    assert payload["branch_code"] is None and payload["do_refs"] == []


@pytest.mark.parametrize("advertised", [None, OLD, 2.20])
def test_an_older_crm_never_gets_the_sales_order_branch(advertised):
    assert "branch_code" not in _so().sink_payload(contract_version=2, advertised_contract=advertised)


def test_a_2_20_crm_gets_the_sales_order_branch_on_v2_only():
    assert _so().sink_payload(contract_version=2, advertised_contract=NEW)["branch_code"] == "HQ"
    # A v1 connection never carries the v2-only fallback fields.
    assert "branch_code" not in _so().sink_payload(contract_version=1, advertised_contract=NEW)
    # A cleared branch goes out as null so the CRM clears its copy.
    assert _so("").sink_payload(contract_version=2, advertised_contract=NEW)["branch_code"] is None


def test_the_sales_order_payload_below_2_20_is_unchanged():
    old = _so().sink_payload(contract_version=2, advertised_contract=OLD)
    new = _so().sink_payload(contract_version=2, advertised_contract=NEW)
    new.pop("branch_code")
    assert old == new


@pytest.mark.parametrize("advertised,expected", [(None, False), (OLD, False), (NEW, True)])
def test_the_billing_sink_sends_branch_and_do_refs_on_the_advertised_contract(advertised, expected):
    requests: List[httpx.Request] = []

    def handle(request):
        requests.append(request)
        return _ok(request)

    sink = SorentoSink(base_url="http://x", api_key="k", entity_type=ENTITY_INVOICE,
                       company_code="ABC", contract_version=2,
                       transport=httpx.MockTransport(handle))
    sink.advertised_contract_version = advertised
    [result] = sink.write_batch(
        [_billing(ENTITY_INVOICE, _do_line(1, 7001), BranchCode="BR-02")], request_id="t",
    )
    assert result.delivered is True
    record = json.loads(requests[0].content)["records"][0]
    assert ("branch_code" in record) is expected
    assert ("do_refs" in record) is expected
    if expected:
        assert (record["branch_code"], record["do_refs"]) == ("BR-02", [f"{BOOK}:DO:7001"])


def test_every_billing_model_shares_the_header_fields():
    for model in BILLING_DOCUMENT_MODELS.values():
        assert {"branch_code", "do_refs"} <= set(model.model_fields)
    assert CanonicalBillingDocument.DELIVERY_BRANCH_FIELDS == ("branch_code", "do_refs")
    assert CanonicalSalesOrder.DELIVERY_BRANCH_FIELDS == ("branch_code",)


def test_the_gate_uses_the_one_shared_comparison():
    from modules.autocount.canonical import documents as d

    at = type("V", (), {"major": 2, "minor": 20})()
    below = type("V", (), {"major": 2, "minor": 19})()
    assert d.advertises_delivery_branch(at) is d.advertises_at_least(at, (2, 20)) is True
    assert d.advertises_delivery_branch(below) is False
    assert d.advertises_delivery_branch(None) is False


# ── backfill (module 0.28.0 / Alembic 0056, AC-77-05) ────────────────────────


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


def _config(db, company, entity_type, *, query=None, columns=None) -> str:
    from modules.autocount.backfill import _PRE_BRANCH_HEADER_QUERIES

    if query is None:
        query = _PRE_BRANCH_HEADER_QUERIES[entity_type].replace("{database}", company.database_name)
    config = AcEntityConfig(
        tenant_id=company.tenant_id, company_id=company.id, entity_type=entity_type,
        source_impl=SOURCE_IMPL_SQL_DB,
    )
    config.source_config = {"connectionId": "conn-x", "query": query, "lineQuery": "SELECT 1"}
    config.result_columns = columns
    db.add(config)
    db.commit()
    return config.id


def _rows(db, company_id, entity_type) -> List[AcFieldMapping]:
    return db.query(AcFieldMapping).filter(
        AcFieldMapping.company_id == company_id,
        AcFieldMapping.entity_type == entity_type,
        AcFieldMapping.scope == SCOPE_HEADER,
        AcFieldMapping.canonical_field == "branch_code",
    ).all()


def _run(db, **kwargs) -> int:
    from modules.autocount.backfill import backfill_header_branch_code

    touched = backfill_header_branch_code(db, schema=None, **kwargs)
    db.commit()
    db.expire_all()
    return touched


def _today(entity_type: str) -> str:
    """Today's header preset minus later lanes' columns (SS-SO-MODIFIED-BY on SO,
    EINVOICE-LINK-SS on billing): this pass's frozen target; the later pass
    rewrites from there."""
    from modules.autocount.backfill import _EINVOICE_HEADER_QUERIES, _PRE_EINVOICE_HEADER_QUERIES

    if entity_type in _PRE_EINVOICE_HEADER_QUERIES:
        assert DOCUMENT_PRESETS[entity_type].header_query == _EINVOICE_HEADER_QUERIES[entity_type]
        return _PRE_EINVOICE_HEADER_QUERIES[entity_type]
    return DOCUMENT_PRESETS[entity_type].header_query.replace(
        "h.LastModifiedUserID AS LastModifiedUserID, h.CreatedUserID AS CreatedUserID, ", "", 1,
    )


def test_the_frozen_texts_are_todays_preset():
    from modules.autocount.backfill import _BRANCH_HEADER_QUERIES, _PRE_BRANCH_HEADER_QUERIES

    assert set(_PRE_BRANCH_HEADER_QUERIES) == set(HEADER_ENTITIES)
    assert set(_BRANCH_HEADER_QUERIES) == set(HEADER_ENTITIES)
    for entity_type in HEADER_ENTITIES:
        new = _BRANCH_HEADER_QUERIES[entity_type]
        # SS-SO-MODIFIED-BY moved the SO header preset on by two columns (re-pinned).
        assert new == _today(entity_type), entity_type
        # The pre-lane text is the preset minus the one column, nothing else.
        assert new.replace("h.BranchCode AS BranchCode, ", "", 1) == _PRE_BRANCH_HEADER_QUERIES[entity_type]
        assert "BranchCode" not in _PRE_BRANCH_HEADER_QUERIES[entity_type]


@pytest.mark.parametrize("entity_type", HEADER_ENTITIES)
def test_a_stock_task_is_rewritten_and_gets_its_row(db, entity_type):
    company = _company(db, f"FAKE_DB_BR_{entity_type.upper()}")
    config_id = _config(db, company, entity_type, columns=["DocKey", "DocNo"])

    assert _run(db) == 2  # the task + one row
    after = db.get(AcEntityConfig, config_id)
    assert after.source_config["query"] == _today(entity_type).replace(
        "{database}", company.database_name,
    )
    assert after.source_config["lineQuery"] == "SELECT 1"
    assert after.result_columns == ["DocKey", "DocNo", "BranchCode"]
    [row] = _rows(db, company.id, entity_type)
    assert (row.source_path, row.transform, row.is_enabled, row.is_required) == (
        "BranchCode", "string", True, False,
    )
    assert _run(db) == 0  # idempotent
    assert len(_rows(db, company.id, entity_type)) == 1


def test_a_never_previewed_task_keeps_null_columns(db):
    company = _company(db, "FAKE_DB_BR_NULL")
    config_id = _config(db, company, ENTITY_SALES_ORDER, columns=None)
    assert _run(db) == 2
    assert db.get(AcEntityConfig, config_id).result_columns is None


def test_an_operator_row_on_the_target_is_never_duplicated(db):
    company = _company(db, "FAKE_DB_BR_OWN")
    _config(db, company, ENTITY_INVOICE)
    db.add(AcFieldMapping(
        id=str(uuid.uuid4()), tenant_id=DEFAULT_TENANT_ID, company_id=company.id,
        entity_type=ENTITY_INVOICE, scope=SCOPE_HEADER, source_path="MyBranch",
        canonical_field="branch_code", transform="string", is_required=False,
        is_enabled=False, sort_order=5,
    ))
    db.commit()
    assert _run(db) == 1  # the task only
    [row] = _rows(db, company.id, ENTITY_INVOICE)
    assert (row.source_path, row.is_enabled) == ("MyBranch", False)


def test_a_customised_query_is_left_alone_with_one_warning(db, caplog):
    company = _company(db, "FAKE_DB_BR_CUSTOM")
    custom = "SELECT h.DocKey AS DocKey, h.DocNo AS DocNo FROM X AS h"
    config_id = _config(db, company, ENTITY_SALES_ORDER, query=custom, columns=["DocKey"])
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        assert _run(db) == 0
    after = db.get(AcEntityConfig, config_id)
    assert after.source_config["query"] == custom
    assert after.result_columns == ["DocKey"]
    assert _rows(db, company.id, ENTITY_SALES_ORDER) == []
    warnings = [r for r in caplog.records if "branch-code backfill" in r.getMessage()]
    assert len(warnings) == 1
    assert config_id in warnings[0].getMessage()


def test_a_blank_query_is_skipped_silently(db, caplog):
    company = _company(db, "FAKE_DB_BR_BLANK")
    config_id = _config(db, company, ENTITY_INVOICE, query="")
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        assert _run(db) == 0
    assert db.get(AcEntityConfig, config_id).source_config["query"] == ""
    assert not [r for r in caplog.records if "branch-code backfill" in r.getMessage()]


def test_other_entities_are_never_touched(db):
    from modules.autocount.backfill import _PRE_BRANCH_HEADER_QUERIES

    company = _company(db, "FAKE_DB_BR_PO")
    text = _PRE_BRANCH_HEADER_QUERIES[ENTITY_SALES_ORDER].replace("{database}", company.database_name)
    config_id = _config(db, company, "purchase_order", query=text)
    assert _run(db) == 0
    assert db.get(AcEntityConfig, config_id).source_config["query"] == text


def test_the_pass_scopes_to_one_tenant(db):
    company = _company(db, "FAKE_DB_BR_SCOPE")
    config_id = _config(db, company, ENTITY_INVOICE)
    assert _run(db, tenant_id="some-other-tenant") == 0
    assert "BranchCode" not in db.get(AcEntityConfig, config_id).source_config["query"]
    assert _run(db, tenant_id=DEFAULT_TENANT_ID) == 2


@pytest.mark.parametrize("from_version,rewritten", [("0.26.0", True), ("0.27.0", True), ("0.28.0", False)])
def test_update_tenant_runs_the_pass_below_0_28_only(db, from_version, rewritten):
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, f"FAKE_DB_BR_UPD_{from_version.replace('.', '')}")
    config_id = _config(db, company, ENTITY_SALES_ORDER)
    update_tenant(db, DEFAULT_TENANT_ID, from_version)
    db.commit()
    db.expire_all()
    after = db.get(AcEntityConfig, config_id)
    assert ("h.BranchCode AS BranchCode" in after.source_config["query"]) is rewritten


def test_the_manifest_is_at_least_0_28_0():
    manifest = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "manifest.json"
    version = json.loads(manifest.read_text())["version"]
    assert tuple(int(p) for p in version.split(".")) >= (0, 28, 0)


def test_module_migration_0056_runs_the_pass():
    versions = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "alembic" / "versions"
    [path] = list(versions.glob("0056_*.py"))
    text = path.read_text()
    revision = re.search(r'^revision: str = "([^"]+)"', text, re.M).group(1)
    assert len(revision) <= 32
    assert re.search(r'^down_revision[^=]*= "0055_autocount_account_no"', text, re.M)
    assert "backfill_header_branch_code" in text


def test_the_consumer_contract_doc_lists_the_2_20_fields():
    doc = Path(__file__).resolve().parents[2] / "documentation" / "plans" / "sprint-5" / (
        "32-autocount-billing-feed-contract.md"
    )
    text = doc.read_text()
    assert "2.20" in text and "branch_code" in text and "do_refs" in text


# ── change detection (review finding: no restage wave from an empty list) ────


def test_an_empty_do_refs_does_not_diff_against_a_pre_2_20_canonical():
    from modules.autocount.sync import compute_diff

    record = _billing(ENTITY_INVOICE, _iv_line(DtlKey=1))
    before = record.comparable()
    assert "do_refs" not in before
    assert not compute_diff(before, record.comparable())
    # The stored canonical re-validates to an empty list.
    assert type(record).model_validate(before).do_refs == []


def test_a_real_do_link_still_diffs_and_round_trips():
    from modules.autocount.sync import compute_diff

    plain = _billing(ENTITY_INVOICE, _iv_line(DtlKey=1)).comparable()
    linked = _billing(ENTITY_INVOICE, _iv_line(DtlKey=1), _do_line(2, 7001))
    assert linked.comparable()["do_refs"] == [f"{BOOK}:DO:7001"]
    assert compute_diff(plain, linked.comparable())
    assert type(linked).model_validate(linked.comparable()).do_refs == [f"{BOOK}:DO:7001"]
