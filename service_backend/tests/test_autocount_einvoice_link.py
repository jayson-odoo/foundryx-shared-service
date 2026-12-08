"""EINVOICE-LINK-SS - AutoCount e-invoice (MyInvois) header fields on every
billing document (IV / CS / CN / DN), so the CRM can show the e-invoice link.

Additive only: the keys reach a CRM advertising the e-invoice contract (its
billing ingest is ``extra="forbid"``); below it the payload is byte-identical.
A book on an older AutoCount has no e-invoice columns: the header query must
still run there, so the columns are read through a fallback ``OUTER APPLY``
(an unqualified column falls back to the NULL default row when the header
table does not have it) - never a bare ``h.<column>`` - and ``EInvoiceColumns``
lists the columns the table really has. A key is sent only for a column the
source holds: absent = the CRM keeps its copy, null = the CRM clears it.
Existing tasks keep a STORED header ``query``: the backfill rewrites it only
when byte-identical to the frozen pre-lane preset. All values are fake.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
import logging
import re
from pathlib import Path
from typing import List

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from modules.autocount.canonical.documents import (
    BILLING_DOCUMENT_MODELS,
    EINVOICE_MIN_CONTRACT,
    ENTITY_CASH_SALE,
    ENTITY_CREDIT_NOTE,
    ENTITY_DEBIT_NOTE,
    ENTITY_INVOICE,
    CanonicalBillingDocument,
)
from modules.autocount.mapping import SCOPE_HEADER
from modules.autocount.mapping_catalog import accepted_field_names, required_field_names
from modules.autocount.models import AcEntityConfig, AcFieldMapping
from modules.autocount.presets import (
    DOCUMENT_PRESETS,
    EINVOICE_HEADER_COLUMNS,
    EINVOICE_PRESENCE_COLUMN,
)
from modules.autocount.sinks_sorento import EINVOICE_CONTRACT_VERSION, ContractVersion, SorentoSink

from tests.test_autocount_billing_feed import HEADER_WIRE_KEYS, _engine, _iv_line, _iv_row, _ok
from tests.test_autocount_delivery_branch import _company, _config, db  # noqa: F401 - fixture

BILLING_ENTITIES = (ENTITY_INVOICE, ENTITY_CASH_SALE, ENTITY_CREDIT_NOTE, ENTITY_DEBIT_NOTE)
HEADER_TABLES = {ENTITY_INVOICE: "IV", ENTITY_CASH_SALE: "CS", ENTITY_CREDIT_NOTE: "CN", ENTITY_DEBIT_NOTE: "DN"}
FIELDS = tuple(field for _, field, _, _ in EINVOICE_HEADER_COLUMNS)
COLUMNS = tuple(column for column, _, _, _ in EINVOICE_HEADER_COLUMNS)
NEW = ContractVersion(*EINVOICE_MIN_CONTRACT)
OLD = ContractVersion(EINVOICE_MIN_CONTRACT[0], EINVOICE_MIN_CONTRACT[1] - 1)
LINK = "https://myinvois.hasil.gov.my/FAKEUUID0000000000000000/share/FAKELONGID00000000000000000000"
SAMPLE = {
    "EInvoiceValidationLink": LINK,
    "EInvoiceUuid": " FAKEUUID0000000000000000 ",
    "EInvoiceStatus": "Valid",
    "EInvoiceValidatedDateTime": datetime(2026, 11, 3, 14, 5, 6),
    EINVOICE_PRESENCE_COLUMN: ",".join(COLUMNS) + ",",
}
NO_COLUMNS = {**{column: None for column in COLUMNS}, EINVOICE_PRESENCE_COLUMN: ""}

def _billing(entity_type: str = ENTITY_INVOICE, **header):
    mapped = _engine(entity_type).map_document(_iv_row(_lines=[_iv_line()], **header))
    assert mapped.ok, [e.message() for e in mapped.errors]
    return mapped.record


# ── preset ───────────────────────────────────────────────────────────────────


def test_the_columns_are_the_spec_columns():
    assert {(c, f, t) for c, f, t, _ in EINVOICE_HEADER_COLUMNS} == {
        ("EInvoiceValidationLink", "einvoice_link", "string"),
        ("EInvoiceUuid", "einvoice_uuid", "string"),
        ("EInvoiceStatus", "einvoice_status", "string"),
        ("EInvoiceValidatedDateTime", "einvoice_validated_at", "datetime"),
    }


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
def test_every_billing_header_reads_the_einvoice_columns_null_safe(entity_type):
    query = DOCUMENT_PRESETS[entity_type].header_query
    table = HEADER_TABLES[entity_type]
    for column in COLUMNS:
        assert f"ei.{column} AS {column}" in query
        # Never a bare header column: a book without it would fail every run.
        assert f"h.{column}" not in query
        # The NULL default row the unqualified column falls back to.
        assert re.search(rf"CAST\(NULL AS [a-z]+(\(\d+\))?\) AS {column}\b", query)
        # ... and the presence check that tells a real column from the default.
        assert f"COL_LENGTH('{{database}}.dbo.{table}', '{column}')" in query
    assert f"AS {EINVOICE_PRESENCE_COLUMN} FROM" in query
    # The re-read of the document's own header row, keyed on its DocKey.
    assert f"FROM {{database}}.dbo.{table} AS e WHERE e.DocKey = h.DocKey" in query
    assert query.rstrip().endswith(") AS ei")
    rows = {f.source_path: (f.canonical_field, f.transform, f.enabled, f.required)
            for f in DOCUMENT_PRESETS[entity_type].header}
    for column, field, transform, _ in EINVOICE_HEADER_COLUMNS:
        assert rows[column] == (field, transform, True, False)
    assert EINVOICE_PRESENCE_COLUMN not in rows  # read by the engine, never mapped


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
def test_the_line_and_fingerprint_queries_are_unchanged(entity_type):
    preset = DOCUMENT_PRESETS[entity_type]
    for column in COLUMNS:
        assert column not in preset.line_query
        assert column not in (preset.fingerprint_query or "")


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
def test_the_query_passes_the_select_only_guard(entity_type):
    from modules.autocount.sql_source.guard import assert_select_only

    assert_select_only(DOCUMENT_PRESETS[entity_type].header_query.replace("{database}", "FAKE_DB"))


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
def test_the_catalog_maps_the_fields_and_requires_none(entity_type):
    for field in FIELDS:
        assert field in accepted_field_names(entity_type)
        assert field not in required_field_names(entity_type)


# ── mapping ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
def test_each_billing_document_carries_its_einvoice_fields(entity_type):
    record = _billing(entity_type, **SAMPLE)
    assert record.einvoice_link == LINK
    assert record.einvoice_uuid == "FAKEUUID0000000000000000"
    assert record.einvoice_status == "Valid"
    assert record.einvoice_validated_at == datetime(2026, 11, 3, 14, 5, 6, tzinfo=timezone.utc)
    assert record.einvoice_keys == list(FIELDS)


def test_a_book_without_the_columns_holds_no_keys():
    record = _billing(ENTITY_INVOICE, **NO_COLUMNS)
    assert all(getattr(record, field) is None for field in FIELDS)
    assert record.einvoice_keys == []


def test_a_row_without_the_columns_at_all_holds_no_keys():
    """A pre-lane stored query (no e-invoice columns, no presence list)."""
    assert _billing(ENTITY_INVOICE).einvoice_keys == []


def test_a_partial_book_holds_only_its_columns():
    row = {**SAMPLE, EINVOICE_PRESENCE_COLUMN: "EInvoiceUuid,EInvoiceStatus,"}
    assert _billing(ENTITY_INVOICE, **row).einvoice_keys == ["einvoice_uuid", "einvoice_status"]


def test_a_disabled_mapping_row_holds_no_key():
    from modules.autocount.mapping import MappingEngine

    engine = _engine(ENTITY_INVOICE)
    rows = [r for r in engine.header_rows if r.canonical_field != "einvoice_link"]
    engine.header_rows = rows
    assert "einvoice_link" not in engine.map_document(_iv_row(**SAMPLE)).record.einvoice_keys
    assert isinstance(engine, MappingEngine)


def test_a_hand_written_query_without_the_list_is_trusted_for_what_it_selects():
    row = {k: v for k, v in SAMPLE.items() if k != EINVOICE_PRESENCE_COLUMN}
    row.pop("EInvoiceStatus")
    assert _billing(ENTITY_INVOICE, **row).einvoice_keys == [
        "einvoice_link", "einvoice_uuid", "einvoice_validated_at",
    ]


def test_a_blank_value_is_null_but_still_held():
    record = _billing(ENTITY_INVOICE, **{**SAMPLE, "EInvoiceValidationLink": "  ", "EInvoiceUuid": ""})
    assert record.einvoice_link is None and record.einvoice_uuid is None
    assert "einvoice_link" in record.einvoice_keys


def test_a_numeric_status_is_kept_as_text():
    assert _billing(ENTITY_INVOICE, **{**SAMPLE, "EInvoiceStatus": 2}).einvoice_status == "2"


def test_einvoice_keys_is_minted_never_a_mapping_target():
    assert "einvoice_keys" in CanonicalBillingDocument.UNMAPPED_FIELDS
    assert "einvoice_keys" not in accepted_field_names(ENTITY_INVOICE)


# ── wire (contract gate) ─────────────────────────────────────────────────────


def test_the_gate_is_above_the_delivery_branch_contract():
    from modules.autocount.canonical.documents import DELIVERY_BRANCH_MIN_CONTRACT

    assert EINVOICE_MIN_CONTRACT > DELIVERY_BRANCH_MIN_CONTRACT
    assert (EINVOICE_CONTRACT_VERSION.major, EINVOICE_CONTRACT_VERSION.minor) == EINVOICE_MIN_CONTRACT


@pytest.mark.parametrize("advertised", [None, ContractVersion(2, 6), ContractVersion(2, 20), OLD, 2.21])
def test_a_crm_below_2_21_never_gets_the_einvoice_keys(advertised):
    payload = _billing(ENTITY_INVOICE, **SAMPLE).sink_payload(advertised_contract=advertised)
    assert not set(payload) & set(FIELDS)


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
@pytest.mark.parametrize("advertised", [NEW, ContractVersion(2, 22), ContractVersion(3, 0)])
def test_a_2_21_crm_gets_the_four_keys_as_read(entity_type, advertised):
    payload = _billing(entity_type, **SAMPLE).sink_payload(advertised_contract=advertised)
    assert set(payload) == HEADER_WIRE_KEYS | {"branch_code", "do_refs"} | set(FIELDS)
    assert payload["einvoice_link"] == LINK
    assert payload["einvoice_uuid"] == "FAKEUUID0000000000000000"
    assert payload["einvoice_status"] == "Valid"
    # Aware, the same AutoCount wall-time convention as source_modified_at.
    validated = datetime.fromisoformat(payload["einvoice_validated_at"])
    assert validated.utcoffset() == timedelta(hours=8)
    assert payload["einvoice_validated_at"] == "2026-11-03T14:05:06+08:00"


@pytest.mark.parametrize("row", [NO_COLUMNS, {}], ids=["book-without-columns", "pre-lane-query"])
def test_without_the_columns_the_keys_are_absent_not_null(row):
    payload = _billing(ENTITY_INVOICE, **row).sink_payload(advertised_contract=NEW)
    assert not set(payload) & set(FIELDS)


def test_an_empty_link_column_is_sent_as_null_to_clear():
    payload = _billing(ENTITY_INVOICE, **{**SAMPLE, "EInvoiceValidationLink": ""}).sink_payload(
        advertised_contract=NEW,
    )
    assert "einvoice_link" in payload and payload["einvoice_link"] is None


def test_below_the_gate_the_payload_is_byte_identical():
    record = _billing(ENTITY_INVOICE, **SAMPLE)
    bare = _billing(ENTITY_INVOICE)
    assert record.sink_payload(advertised_contract=OLD) == bare.sink_payload(advertised_contract=OLD)


def test_the_keys_survive_the_staged_json_round_trip():
    record = _billing(ENTITY_INVOICE, **SAMPLE)
    again = type(record).model_validate_json(record.model_dump_json())
    assert again.sink_payload(advertised_contract=NEW) == record.sink_payload(advertised_contract=NEW)


def test_the_keys_survive_the_real_staging_path():
    """Review finding: staging stores ``comparable()`` and the push rebuilds the
    record with ``model(**canonical_json)`` (sync.py / services/sync_service.py)."""
    record = _billing(ENTITY_INVOICE, **SAMPLE)
    stored = json.loads(json.dumps(record.comparable(), default=str))
    again = type(record)(**stored)
    assert again.einvoice_keys == list(FIELDS)
    assert again.sink_payload(advertised_contract=NEW) == record.sink_payload(advertised_contract=NEW)


@pytest.mark.parametrize("column,field,size", [
    ("EInvoiceValidationLink", "einvoice_link", 501),
    ("EInvoiceUuid", "einvoice_uuid", 65),
    ("EInvoiceStatus", "einvoice_status", 21),
])
def test_an_over_long_value_is_null_never_a_rejected_document(column, field, size):
    """Review finding: an over-long e-invoice value must not fail the whole
    document (it synced before this lane), nor echo the bearer link into the
    stored error. It goes out as null (held, so the CRM clears a stale copy)."""
    value = "https://myinvois.hasil.gov.my/" + "FAKELONGID" * 60
    mapped = _engine(ENTITY_INVOICE).map_document(
        _iv_row(_lines=[_iv_line()], **{**SAMPLE, column: value[:size]}),
    )
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert getattr(mapped.record, field) is None
    assert field in mapped.record.einvoice_keys


@pytest.mark.parametrize("advertised,expected", [(None, False), (OLD, False), (NEW, True)])
def test_the_billing_sink_sends_the_keys_on_the_advertised_contract(advertised, expected, caplog):
    requests: List[httpx.Request] = []

    def handle(request):
        requests.append(request)
        return _ok(request)

    sink = SorentoSink(base_url="http://x", api_key="k", entity_type=ENTITY_INVOICE,
                       company_code="ABC", contract_version=2,
                       transport=httpx.MockTransport(handle))
    sink.advertised_contract_version = advertised
    with caplog.at_level(logging.DEBUG):
        [result] = sink.write_batch([_billing(ENTITY_INVOICE, **SAMPLE)], request_id="t")
    assert result.delivered is True
    record = json.loads(requests[0].content)["records"][0]
    assert ("einvoice_link" in record) is expected
    # The link is a bearer link: no log record ever carries it.
    assert not [r for r in caplog.records if "FAKELONGID" in r.getMessage()]


def test_a_failed_push_never_logs_the_link(caplog):
    def handle(request):
        return httpx.Response(500, json={"detail": "boom"})

    sink = SorentoSink(base_url="http://x", api_key="k", entity_type=ENTITY_INVOICE,
                       company_code="ABC", contract_version=2,
                       transport=httpx.MockTransport(handle))
    sink.advertised_contract_version = NEW
    with caplog.at_level(logging.DEBUG):
        try:
            sink.write_batch([_billing(ENTITY_INVOICE, **SAMPLE)], request_id="t")
        except Exception:  # noqa: BLE001 - only the logs matter here
            pass
    assert not [r for r in caplog.records if "FAKELONGID" in r.getMessage()]


def test_every_billing_model_has_the_fields():
    for model in BILLING_DOCUMENT_MODELS.values():
        assert set(FIELDS) <= set(model.model_fields)
    assert CanonicalBillingDocument.EINVOICE_FIELDS == FIELDS


def test_a_book_gaining_the_columns_does_not_diff_without_values():
    """A canonical staged before this lane has no e-invoice keys: a document
    with no e-invoice data must not diff (no re-push wave), even though the
    book now has the columns."""
    from modules.autocount.sync import compute_diff

    record = _billing(ENTITY_INVOICE, **{**NO_COLUMNS, EINVOICE_PRESENCE_COLUMN: ",".join(COLUMNS)})
    assert record.einvoice_keys == list(FIELDS)
    before = {k: v for k, v in record.comparable().items() if k not in FIELDS + ("einvoice_keys",)}
    assert record.comparable()["einvoice_keys"] == list(FIELDS)  # kept: the push rebuilds from it
    assert not compute_diff(before, record.comparable())
    # A real e-invoice value still diffs.
    assert compute_diff(before, _billing(ENTITY_INVOICE, **SAMPLE).comparable())


# ── backfill (module 0.34.0 / Alembic 0062) ──────────────────────────────────


def _einvoice_rows(db, company_id, entity_type) -> List[AcFieldMapping]:
    return db.query(AcFieldMapping).filter(
        AcFieldMapping.company_id == company_id,
        AcFieldMapping.entity_type == entity_type,
        AcFieldMapping.scope == SCOPE_HEADER,
        AcFieldMapping.canonical_field.in_(FIELDS),
    ).all()


def _run(db, **kwargs) -> int:
    from modules.autocount.backfill import backfill_billing_einvoice

    touched = backfill_billing_einvoice(db, schema=None, **kwargs)
    db.commit()
    db.expire_all()
    return touched


def _stock(db, company, entity_type, **kwargs) -> str:
    from modules.autocount.backfill import _PRE_EINVOICE_HEADER_QUERIES

    query = _PRE_EINVOICE_HEADER_QUERIES[entity_type].replace("{database}", company.database_name)
    return _config(db, company, entity_type, query=query, **kwargs)


def test_the_frozen_texts_are_todays_preset():
    from modules.autocount.backfill import _EINVOICE_HEADER_QUERIES, _PRE_EINVOICE_HEADER_QUERIES

    assert set(_PRE_EINVOICE_HEADER_QUERIES) == set(BILLING_ENTITIES)
    for entity_type in BILLING_ENTITIES:
        assert _EINVOICE_HEADER_QUERIES[entity_type] == DOCUMENT_PRESETS[entity_type].header_query
        assert "EInvoice" not in _PRE_EINVOICE_HEADER_QUERIES[entity_type]


@pytest.mark.parametrize("entity_type", BILLING_ENTITIES)
def test_a_stock_task_is_rewritten_and_gets_its_rows(db, entity_type):  # noqa: F811
    company = _company(db, f"FAKE_DB_EI_{entity_type.upper()}")
    config_id = _stock(db, company, entity_type, columns=["DocKey"])
    assert _run(db) == 1 + len(FIELDS)
    after = db.get(AcEntityConfig, config_id)
    assert after.source_config["query"] == DOCUMENT_PRESETS[entity_type].header_query.replace(
        "{database}", company.database_name,
    )
    assert after.result_columns == ["DocKey", *COLUMNS]
    rows = {r.canonical_field: (r.source_path, r.transform, r.is_enabled, r.is_required)
            for r in _einvoice_rows(db, company.id, entity_type)}
    assert rows == {
        field: (column, transform, True, False) for column, field, transform, _ in EINVOICE_HEADER_COLUMNS
    }
    assert _run(db) == 0  # idempotent


def test_a_customised_query_is_left_alone_with_one_warning(db, caplog):  # noqa: F811
    company = _company(db, "FAKE_DB_EI_CUSTOM")
    custom = "SELECT h.DocKey AS DocKey FROM X AS h"
    config_id = _config(db, company, ENTITY_INVOICE, query=custom, columns=["DocKey"])
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        assert _run(db) == 0
    assert db.get(AcEntityConfig, config_id).source_config["query"] == custom
    assert _einvoice_rows(db, company.id, ENTITY_INVOICE) == []
    warnings = [r for r in caplog.records if "e-invoice backfill" in r.getMessage()]
    assert len(warnings) == 1 and config_id in warnings[0].getMessage()


def test_the_pass_scopes_to_one_tenant(db):  # noqa: F811
    company = _company(db, "FAKE_DB_EI_SCOPE")
    config_id = _stock(db, company, ENTITY_CASH_SALE)
    assert _run(db, tenant_id="some-other-tenant") == 0
    assert "EInvoice" not in db.get(AcEntityConfig, config_id).source_config["query"]
    assert _run(db, tenant_id=DEFAULT_TENANT_ID) == 1 + len(FIELDS)


@pytest.mark.parametrize("from_version,rewritten", [("0.32.0", True), ("0.33.0", True), ("0.34.0", False)])
def test_update_tenant_runs_the_pass_below_0_34_only(db, from_version, rewritten):  # noqa: F811
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, f"FAKE_DB_EI_UPD_{from_version.replace('.', '')}")
    config_id = _stock(db, company, ENTITY_INVOICE)
    update_tenant(db, DEFAULT_TENANT_ID, from_version)
    db.commit()
    db.expire_all()
    assert ("ei.EInvoiceValidationLink" in db.get(AcEntityConfig, config_id).source_config["query"]) is rewritten


def test_the_manifest_is_at_least_0_34_0():
    manifest = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "manifest.json"
    version = json.loads(manifest.read_text())["version"]
    assert tuple(int(p) for p in version.split(".")) >= (0, 34, 0)


def test_module_migration_0062_runs_the_pass():
    versions = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "alembic" / "versions"
    [path] = list(versions.glob("0062_*einvoice*.py"))
    text = path.read_text()
    revision = re.search(r'^revision: str = "([^"]+)"', text, re.M).group(1)
    assert len(revision) <= 32
    assert re.search(r'^down_revision[^=]*= "0061_autocount_spo_shipinfo"', text, re.M)
    assert "backfill_billing_einvoice" in text


def test_the_consumer_contract_doc_lists_the_fields():
    doc = Path(__file__).resolve().parents[2] / "documentation" / "plans" / "sprint-5" / (
        "32-autocount-billing-feed-contract.md"
    )
    text = doc.read_text()
    assert all(field in text for field in FIELDS)
