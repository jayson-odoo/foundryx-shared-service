"""SS-SO-MODIFIED-BY - the SO feed names the AutoCount user who last changed
the order (partner of the CRM's STOCK-DEBT-CHANGED-BY-CS).

``modified_by`` = AutoCount ``SO.LastModifiedUserID``, else ``SO.CreatedUserID``,
else null, so the CRM Stock Debt "Changed by" shows the AutoCount user instead
of "Sync". The SO header query selects both columns (two plain ``string`` rows,
``last_modified_user_id`` / ``created_user_id``); the fallback is the record's
own rule, so it holds whichever source fed the rows. Sent only on a v2
connection to a CRM advertising the modified-by contract (its SO ingest is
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

import pytest

from app.models import DEFAULT_TENANT_ID
from modules.autocount.canonical.documents import (
    ENTITY_SALES_ORDER,
    MODIFIED_BY_MIN_CONTRACT,
    CanonicalSalesOrder,
)
from modules.autocount.mapping import SCOPE_HEADER, MappingEngine, MappingRow
from modules.autocount.mapping_catalog import accepted_field_names, required_field_names
from modules.autocount.models import AcEntityConfig, AcFieldMapping
from modules.autocount.presets import DOCUMENT_PRESETS, WRAPPER_SO
from modules.autocount.sinks_sorento import MODIFIED_BY_CONTRACT_VERSION, ContractVersion

from tests.test_autocount_delivery_branch import _company

DB = "FAKE_DB"
NEW = ContractVersion(*MODIFIED_BY_MIN_CONTRACT)
OLD = ContractVersion(2, 20)
USER_COLUMNS = "h.LastModifiedUserID AS LastModifiedUserID, h.CreatedUserID AS CreatedUserID, "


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


_ABSENT = object()


def _so(last=_ABSENT, created=_ABSENT) -> CanonicalSalesOrder:
    raw = {
        "DocKey": 501, "DocNo": "SO-0001", "Cancelled": "F",
        "DebtorCode": "300-X001", "LastModified": "2026-12-01T10:00:00",
    }
    if last is not _ABSENT:
        raw["LastModifiedUserID"] = last
    if created is not _ABSENT:
        raw["CreatedUserID"] = created
    mapped = _so_engine().map_document(raw)
    assert mapped.ok, [e.message() for e in mapped.errors]
    return mapped.record


# ── preset (AC-78-01) ─────────────────────────────────────────────────────────


def test_the_so_preset_selects_both_user_ids_off_the_so_header():
    preset = DOCUMENT_PRESETS[ENTITY_SALES_ORDER]
    assert USER_COLUMNS in preset.header_query
    assert "LastModifiedUserID" not in preset.line_query
    assert "CreatedUserID" not in (preset.fingerprint_query or "")
    rows = {f.source_path: (f.canonical_field, f.transform, f.enabled, f.required, f.formula)
            for f in preset.header}
    assert rows["LastModifiedUserID"] == ("last_modified_user_id", "string", True, False, None)
    assert rows["CreatedUserID"] == ("created_user_id", "string", True, False, None)


def test_the_api_so_preset_maps_both_user_ids_too():
    rows = {f.source_path: f.canonical_field for f in WRAPPER_SO.header}
    assert rows["LastModifiedUserID"] == "last_modified_user_id"
    assert rows["CreatedUserID"] == "created_user_id"


def test_the_catalog_accepts_both_targets_and_requires_neither():
    accepted = accepted_field_names(ENTITY_SALES_ORDER)
    required = required_field_names(ENTITY_SALES_ORDER)
    for name in ("last_modified_user_id", "created_user_id"):
        assert name in accepted
        assert name not in required
    # The wire key is derived, never a mapping target of its own.
    assert "modified_by" not in accepted


# ── mapping (AC-78-02) ────────────────────────────────────────────────────────


def test_modified_by_is_the_last_modified_user():
    assert _so("ANNA", "BEN").modified_by == "ANNA"


@pytest.mark.parametrize("last", [None, "", "   ", _ABSENT])
def test_modified_by_falls_back_to_the_creating_user(last):
    assert _so(last, "BEN").modified_by == "BEN"


@pytest.mark.parametrize("last,created", [
    (None, None), ("", ""), ("  ", None), (_ABSENT, _ABSENT), (None, "  "),
])
def test_modified_by_is_null_when_both_are_empty(last, created):
    assert _so(last, created).modified_by is None


def test_the_user_ids_are_trimmed():
    assert _so(" ANNA ", "BEN").modified_by == "ANNA"
    assert _so(None, " BEN  ").modified_by == "BEN"


def test_modified_by_survives_the_staged_json_round_trip():
    record = _so("ANNA", "BEN")
    again = CanonicalSalesOrder.model_validate(json.loads(record.model_dump_json()))
    assert again.modified_by == "ANNA"


# ── wire (AC-78-03) ───────────────────────────────────────────────────────────


def test_the_gate_is_one_constant_on_both_sides():
    assert MODIFIED_BY_CONTRACT_VERSION == ContractVersion(*MODIFIED_BY_MIN_CONTRACT)
    assert MODIFIED_BY_MIN_CONTRACT > (2, 20)


@pytest.mark.parametrize("advertised", [None, OLD, ContractVersion(1, 9)])
def test_an_older_crm_gets_todays_payload(advertised):
    with_users = _so("ANNA", "BEN").sink_payload(contract_version=2, advertised_contract=advertised)
    without = _so().sink_payload(contract_version=2, advertised_contract=advertised)
    assert with_users == without
    for key in ("modified_by", "last_modified_user_id", "created_user_id"):
        assert key not in with_users


def test_a_new_crm_gets_modified_by_on_v2_only():
    payload = _so("ANNA", "BEN").sink_payload(contract_version=2, advertised_contract=NEW)
    assert payload["modified_by"] == "ANNA"
    assert "last_modified_user_id" not in payload and "created_user_id" not in payload
    assert "modified_by" not in _so("ANNA", "BEN").sink_payload(contract_version=1, advertised_contract=NEW)


def test_a_new_crm_gets_the_creating_user_or_null():
    assert _so(None, "BEN").sink_payload(contract_version=2, advertised_contract=NEW)["modified_by"] == "BEN"
    payload = _so().sink_payload(contract_version=2, advertised_contract=NEW)
    assert "modified_by" in payload and payload["modified_by"] is None


def test_the_payload_at_the_gate_only_adds_modified_by():
    old = _so("ANNA", "BEN").sink_payload(contract_version=2, advertised_contract=OLD)
    new = _so("ANNA", "BEN").sink_payload(contract_version=2, advertised_contract=NEW)
    assert set(new) - set(old) == {"modified_by"}
    assert {k: v for k, v in new.items() if k != "modified_by"} == old


# ── backfill (module 0.29.0 / Alembic 0057, AC-78-04) ────────────────────────


@pytest.fixture()
def db(session_factory):
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


def _config(db, company, *, query=None, columns=None, entity_type=ENTITY_SALES_ORDER) -> str:
    from modules.autocount.backfill import _PRE_MODIFIED_BY_SO_HEADER_QUERY
    from modules.autocount.models import SOURCE_IMPL_SQL_DB

    if query is None:
        query = _PRE_MODIFIED_BY_SO_HEADER_QUERY.replace("{database}", company.database_name)
    config = AcEntityConfig(
        tenant_id=company.tenant_id, company_id=company.id, entity_type=entity_type,
        source_impl=SOURCE_IMPL_SQL_DB,
    )
    config.source_config = {"connectionId": "conn-x", "query": query, "lineQuery": "SELECT 1"}
    config.result_columns = columns
    db.add(config)
    db.commit()
    return config.id


def _rows(db, company_id, field) -> List[AcFieldMapping]:
    return db.query(AcFieldMapping).filter(
        AcFieldMapping.company_id == company_id,
        AcFieldMapping.entity_type == ENTITY_SALES_ORDER,
        AcFieldMapping.scope == SCOPE_HEADER,
        AcFieldMapping.canonical_field == field,
    ).all()


def _run(db, **kwargs) -> int:
    from modules.autocount.backfill import backfill_so_modified_by

    touched = backfill_so_modified_by(db, schema=None, **kwargs)
    db.commit()
    db.expire_all()
    return touched


def test_the_frozen_texts_are_todays_preset():
    from modules.autocount.backfill import (
        _BRANCH_HEADER_QUERIES,
        _MODIFIED_BY_SO_HEADER_QUERY,
        _PRE_MODIFIED_BY_SO_HEADER_QUERY,
    )

    assert _MODIFIED_BY_SO_HEADER_QUERY == DOCUMENT_PRESETS[ENTITY_SALES_ORDER].header_query
    assert _PRE_MODIFIED_BY_SO_HEADER_QUERY == _BRANCH_HEADER_QUERIES[ENTITY_SALES_ORDER]
    assert _MODIFIED_BY_SO_HEADER_QUERY.replace(USER_COLUMNS, "", 1) == _PRE_MODIFIED_BY_SO_HEADER_QUERY


def test_a_stock_task_is_rewritten_and_gets_both_rows(db):
    company = _company(db, "FAKE_DB_MB_STOCK")
    config_id = _config(db, company, columns=["DocKey", "DocNo"])

    assert _run(db) == 3  # the task + two rows
    after = db.get(AcEntityConfig, config_id)
    assert after.source_config["query"] == DOCUMENT_PRESETS[ENTITY_SALES_ORDER].header_query.replace(
        "{database}", company.database_name,
    )
    assert after.source_config["lineQuery"] == "SELECT 1"
    assert after.result_columns == ["DocKey", "DocNo", "LastModifiedUserID", "CreatedUserID"]
    for source, field in (("LastModifiedUserID", "last_modified_user_id"), ("CreatedUserID", "created_user_id")):
        [row] = _rows(db, company.id, field)
        assert (row.source_path, row.transform, row.is_enabled, row.is_required) == (
            source, "string", True, False,
        )
    assert _run(db) == 0  # idempotent


def test_a_never_previewed_task_keeps_null_columns(db):
    company = _company(db, "FAKE_DB_MB_NULL")
    config_id = _config(db, company, columns=None)
    assert _run(db) == 3
    assert db.get(AcEntityConfig, config_id).result_columns is None


def test_an_operator_row_on_a_target_is_never_duplicated(db):
    company = _company(db, "FAKE_DB_MB_OWN")
    _config(db, company)
    db.add(AcFieldMapping(
        id=str(uuid.uuid4()), tenant_id=DEFAULT_TENANT_ID, company_id=company.id,
        entity_type=ENTITY_SALES_ORDER, scope=SCOPE_HEADER, source_path="MyUser",
        canonical_field="created_user_id", transform="string", is_required=False,
        is_enabled=False, sort_order=5,
    ))
    db.commit()
    assert _run(db) == 2  # the task + the last-modified row only
    [row] = _rows(db, company.id, "created_user_id")
    assert (row.source_path, row.is_enabled) == ("MyUser", False)


def test_a_customised_query_is_left_alone_with_one_warning(db, caplog):
    company = _company(db, "FAKE_DB_MB_CUSTOM")
    custom = "SELECT h.DocKey AS DocKey, h.DocNo AS DocNo FROM X AS h"
    config_id = _config(db, company, query=custom, columns=["DocKey"])
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        assert _run(db) == 0
    after = db.get(AcEntityConfig, config_id)
    assert after.source_config["query"] == custom
    assert _rows(db, company.id, "last_modified_user_id") == []
    warnings = [r for r in caplog.records if "modified-by backfill" in r.getMessage()]
    assert len(warnings) == 1 and config_id in warnings[0].getMessage()


def test_other_entities_are_never_touched(db):
    from modules.autocount.backfill import _PRE_MODIFIED_BY_SO_HEADER_QUERY

    company = _company(db, "FAKE_DB_MB_PO")
    text = _PRE_MODIFIED_BY_SO_HEADER_QUERY.replace("{database}", company.database_name)
    config_id = _config(db, company, query=text, entity_type="purchase_order")
    assert _run(db) == 0
    assert db.get(AcEntityConfig, config_id).source_config["query"] == text


def test_the_pass_scopes_to_one_tenant(db):
    company = _company(db, "FAKE_DB_MB_SCOPE")
    config_id = _config(db, company)
    assert _run(db, tenant_id="some-other-tenant") == 0
    assert "CreatedUserID" not in db.get(AcEntityConfig, config_id).source_config["query"]
    assert _run(db, tenant_id=DEFAULT_TENANT_ID) == 3


def test_older_so_passes_treat_the_new_text_as_current(db, caplog):
    """A re-run of every earlier SO header pass over a task already on this
    lane's text neither warns nor reseeds a row (the frozen-text chain)."""
    from modules.autocount import backfill as bf

    company = _company(db, "FAKE_DB_MB_CHAIN")
    config_id = _config(
        db, company, query=bf._MODIFIED_BY_SO_HEADER_QUERY.replace("{database}", company.database_name),
    )
    # Both sides on today's stock text (the remark pass reads the line query too).
    config = db.get(AcEntityConfig, config_id)
    config.source_config = {
        **config.source_config,
        "lineQuery": DOCUMENT_PRESETS[ENTITY_SALES_ORDER].line_query.replace("{database}", company.database_name),
    }
    db.commit()
    before = db.query(AcFieldMapping).filter(AcFieldMapping.company_id == company.id).count()
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        bf.backfill_sales_order_ref(db, schema=None)
        bf.backfill_sales_order_transferable(db, schema=None)
        bf.backfill_so_remark_fields(db, schema=None)
        bf.backfill_header_branch_code(db, schema=None)
        db.commit()
    db.expire_all()
    assert db.query(AcFieldMapping).filter(AcFieldMapping.company_id == company.id).count() == before
    assert config_id not in " ".join(r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("from_version,rewritten", [("0.27.0", True), ("0.28.0", True), ("0.29.0", False)])
def test_update_tenant_runs_the_pass_below_0_29_only(db, from_version, rewritten):
    from modules.autocount.backfill import _PRE_MODIFIED_BY_SO_HEADER_QUERY
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, f"FAKE_DB_MB_UPD_{from_version.replace('.', '')}")
    config_id = _config(db, company)
    update_tenant(db, DEFAULT_TENANT_ID, from_version)
    db.commit()
    db.expire_all()
    after = db.get(AcEntityConfig, config_id)
    assert (USER_COLUMNS in after.source_config["query"]) is rewritten
    if not rewritten:
        assert after.source_config["query"] == _PRE_MODIFIED_BY_SO_HEADER_QUERY.replace(
            "{database}", company.database_name,
        )


def test_the_manifest_is_at_least_0_29_0():
    manifest = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "manifest.json"
    version = json.loads(manifest.read_text())["version"]
    assert tuple(int(p) for p in version.split(".")) >= (0, 29, 0)


def test_module_migration_0057_runs_the_pass():
    versions = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "alembic" / "versions"
    [path] = list(versions.glob("0057_*.py"))
    text = path.read_text()
    revision = re.search(r'^revision: str = "([^"]+)"', text, re.M).group(1)
    assert len(revision) <= 32
    assert re.search(r'^down_revision[^=]*= "0056_autocount_branch_code"', text, re.M)
    assert "backfill_so_modified_by" in text
