"""AutoCount Debtor ``CreditLimit`` / ``OverdueLimit`` on the customer feed
(lane AR-CREDIT-LIMIT-SS, CRM contract 2.25). RED before the implementation.

Contract 2.1 removed ``credit_limit``; 2.25 takes it back, with
``overdue_limit``, both optional amounts:

* positive amount -> the amount, at most 2 decimals;
* key in the row, empty or 0 -> ``0`` (the CRM reads 0 as "no limit"), so a
  limit removed in AutoCount is removed in the CRM too;
* key not in the row -> nothing, so a read fault never wipes a limit;
* negative -> that customer fails with a named error, the batch goes on;
* pushed only to a CRM that advertises >= 2.25; below that, or when the
  contract cannot be read, the payload is the one sent before this lane.

Every value here is made up.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import pathlib
import re
from decimal import Decimal
from typing import Any, Dict

import httpx
import pytest
import sqlalchemy as sa

import modules.autocount as autocount_module
from app.jobs.service import JobService
from app.models import DEFAULT_TENANT_ID
from app.models.connection import Connection
from modules.autocount import backfill as backfill_module
from modules.autocount.bootstrap import update_tenant
from modules.autocount.canonical.masters import (
    ENTITY_CUSTOMER,
    ENTITY_SUPPLIER,
    CanonicalCustomer,
    CanonicalSupplier,
)
from modules.autocount.mapping import (
    DEFAULT_SUPPLIER_MAPPING,
    SCOPE_HEADER,
    MappingEngine,
    MappingRow,
    flat_profile,
)
from modules.autocount.mapping_catalog import accepted_field_names, ac_source_fields
from modules.autocount.models import (
    SOURCE_IMPL_AUTOCOUNT_HTTP,
    SOURCE_IMPL_AUTOCOUNT_READ,
    SOURCE_IMPL_SQL_DB,
    STAGED_PUSHED,
    AcCompany,
    AcEntityConfig,
    AcFieldMapping,
    AcStagedRecord,
)
from modules.autocount.presets import CUSTOMER_HTTP_PRESET
from modules.autocount.sinks_sorento import ContractVersion, sorento_sink_from_connection

MODULE_ROOT = pathlib.Path(autocount_module.__file__).resolve().parent
VERSIONS_DIR = MODULE_ROOT / "alembic" / "versions"
MADE_UP_HOST = "sql.example.test"

LIMITS = [("CreditLimit", "credit_limit"), ("OverdueLimit", "overdue_limit")]
LIMIT_KEYS = {"credit_limit", "overdue_limit"}
both = pytest.mark.parametrize("source, field", LIMITS, ids=["credit", "overdue"])


def _backfill(db, **kwargs):
    helper = getattr(backfill_module, "backfill_customer_limits", None)
    if helper is None:
        pytest.fail("modules.autocount.backfill has no `backfill_customer_limits` helper yet")
    return helper(db, schema=None, **kwargs)


def _engine(rows=None) -> MappingEngine:
    rows = rows or [
        MappingRow(
            source_path=f.source_path, canonical_field=f.canonical_field, transform=f.transform,
            formula=f.formula, is_required=f.required, is_enabled=f.enabled,
        )
        for f in CUSTOMER_HTTP_PRESET.rows
    ]
    return MappingEngine(
        rows, entity_type=ENTITY_CUSTOMER,
        profile=flat_profile(ENTITY_CUSTOMER, ["AccNo"]), database_name="BOOK_A",
    )


def _raw(code: str = "CUST-001", **overrides: Any) -> Dict[str, Any]:
    return {
        "AccNo": code, "CompanyName": "Example Customer", "Phone1": "", "SalesAgent": "AGENT1",
        "DebtorType": "TYPE1", "DisplayTerm": "C.O.D.", "AreaCode": "AREA1", "IsActive": "T",
        **overrides,
    }


def _wire(**overrides: Any) -> Dict[str, Any]:
    mapped = _engine().map_document(_raw(**overrides))
    assert mapped.ok, [e.message() for e in mapped.errors]
    return mapped.record.sink_payload()


# ── canonical, catalogue, preset ────────────────────────────────────────────


def test_both_limits_are_sink_fields_side_by_side():
    fields = CanonicalCustomer.SINK_FIELDS
    assert fields.index("overdue_limit") == fields.index("credit_limit") + 1


def test_a_supplier_never_carries_either_limit():
    assert not LIMIT_KEYS & set(CanonicalSupplier.SINK_FIELDS)
    assert not LIMIT_KEYS & accepted_field_names(ENTITY_SUPPLIER)
    assert not {"CreditLimit", "OverdueLimit"} & set(ac_source_fields(ENTITY_SUPPLIER))
    assert not LIMIT_KEYS & {r.canonical_field for r in DEFAULT_SUPPLIER_MAPPING}


def test_the_catalogue_offers_both_on_customers():
    assert LIMIT_KEYS <= accepted_field_names(ENTITY_CUSTOMER)
    assert {"CreditLimit", "OverdueLimit"} <= set(ac_source_fields(ENTITY_CUSTOMER))


@both
def test_the_preset_maps_the_limit_enabled(source, field):
    rows = [r for r in CUSTOMER_HTTP_PRESET.rows if r.canonical_field == field]
    assert [(r.source_path, r.transform, r.formula, r.enabled, r.required) for r in rows] == [
        (source, "decimal", None, True, False)
    ]


# ── the wire table ──────────────────────────────────────────────────────────


@both
@pytest.mark.parametrize("value, sent", [
    (30000, "30000.00"), (30000.5, "30000.50"), ("30000.00000000", "30000.00"),
    ("1234.565", "1234.57"),
])
def test_a_positive_amount_is_sent_with_two_decimals(source, field, value, sent):
    assert _wire(**{source: value})[field] == sent


@both
@pytest.mark.parametrize("value", [None, "", "  ", 0, 0.0, "0.00000000"])
def test_a_key_present_and_empty_or_zero_is_sent_as_zero(source, field, value):
    assert _wire(**{source: value})[field] == "0"


@both
def test_a_key_not_in_the_row_is_not_sent(source, field):
    other = next(s for s, f in LIMITS if f != field)
    assert LIMIT_KEYS & set(_wire(**{other: 30000})) == LIMIT_KEYS - {field}


@both
@pytest.mark.parametrize("value", [-1, "-0.01", "NaN", "Infinity", "abc"])
def test_a_bad_amount_fails_only_its_own_customer_by_name(source, field, value):
    bad, good = _engine().map_batch([_raw("CUST-001", **{source: value}), _raw("CUST-002", **{source: 5})])
    assert bad.record is None
    assert [(e.field, e.source_path) for e in bad.errors] == [(field, source)]
    assert good.ok and good.record.sink_payload()[field] == "5.00"


def test_a_negative_amount_reads_as_negative_in_the_error():
    mapped = _engine().map_document(_raw(CreditLimit=-1))
    assert "negative" in mapped.errors[0].message()


@both
def test_the_zero_rule_holds_for_a_formula_row_too(source, field):
    rows = [
        MappingRow("AccNo", "code"), MappingRow("CompanyName", "name"),
        MappingRow(source, field, "decimal", formula="number(value)"),
    ]
    assert _engine(rows).map_document(_raw(**{source: ""})).record.sink_payload()[field] == "0"
    assert _engine(rows).map_document(_raw(**{source: -5})).errors[0].field == field


def test_only_the_two_limits_send_an_empty_value():
    payload = _wire(SalesAgent="", DebtorType="", DisplayTerm=None, AreaCode="")
    assert not {"sales_agent_code", "market_segment_code", "payment_terms_code", "region"} & set(payload)


def test_a_staged_record_without_the_limits_never_turns_into_zero():
    """A push rehydrates the staged JSON, where an absent limit is ``null``."""
    staged = _engine().map_document(_raw()).record.comparable()
    assert staged["credit_limit"] is None
    assert not LIMIT_KEYS & set(CanonicalCustomer(**staged).sink_payload())


def test_the_simulator_shows_the_value_that_is_sent():
    fields = {f["canonicalField"]: f for f in _engine().project_document(
        _raw(CreditLimit="", OverdueLimit=-1))["headerFields"]}
    assert fields["credit_limit"]["value"] == "0"
    assert fields["overdue_limit"]["ok"] is False


# ── the 2.25 gate ───────────────────────────────────────────────────────────

GATE = [
    ((2, 25), True), ((2, 26), True), ((3, 0), True),
    ((2, 24), False), ((2, 14), False), ((2, 3), False), (None, False),
]


def _customer(**limits) -> CanonicalCustomer:
    return CanonicalCustomer(
        source_ref="BOOK_A:CUST-001", code="CUST-001", name="Example Customer",
        payment_terms_code="C.O.D.", region="AREA1", **limits,
    )


@pytest.mark.parametrize("advertised, sent", GATE)
def test_the_push_carries_both_limits_only_from_2_25(advertised, sent):
    version = ContractVersion(*advertised) if advertised else None
    payload = _customer(credit_limit=Decimal("30000.00"), overdue_limit=Decimal("0")).sink_payload(
        advertised_contract=version
    )
    assert LIMIT_KEYS & set(payload) == (LIMIT_KEYS if sent else set())
    if sent:
        assert (payload["credit_limit"], payload["overdue_limit"]) == ("30000.00", "0")
    # Everything else is the payload of a customer without limits.
    assert {k: v for k, v in payload.items() if k not in LIMIT_KEYS} == \
        _customer().sink_payload(advertised_contract=version)


def test_at_2_24_the_payload_is_the_one_sent_before_this_lane():
    payload = _engine().map_document(_raw(CreditLimit=30000, OverdueLimit=0)).record.sink_payload(
        advertised_contract=ContractVersion(2, 24)
    )
    assert payload == {
        "source_ref": "BOOK_A:CUST-001", "code": "CUST-001", "name": "Example Customer",
        "sales_agent_code": "AGENT1", "market_segment_code": "TYPE1", "payment_terms_code": "C.O.D.",
        "region": "AREA1", "is_active": True,
    }


def test_the_sink_constant_is_the_canonical_minimum():
    from modules.autocount import sinks_sorento
    from modules.autocount.canonical import masters

    assert sinks_sorento.CUSTOMER_LIMITS_CONTRACT_VERSION == ContractVersion(2, 25)
    assert masters.CUSTOMER_LIMITS_MIN_CONTRACT == (2, 25)


@pytest.mark.parametrize("version, sent", [("2.25", True), ("2.24", False), (None, False)])
def test_the_sink_reads_the_contract_for_a_customer_with_only_a_zero_limit(version, sent):
    """0 is a real value: it alone must make the sink read the contract. The
    feed is never refused below 2.25, only the two keys are left out."""
    from modules.autocount.sinks_sorento import SorentoContractInfo

    posts, probes = [], []

    def handler(request):
        records = json.loads(request.content)["records"]
        posts.extend(records)
        return httpx.Response(200, json={
            "dry_run": False, "summary": {"total": len(records), "created": len(records)},
            "records": [{"source_ref": r["source_ref"], "outcome": "created"} for r in records],
        })

    sink = sorento_sink_from_connection(
        {"baseUrl": f"https://{MADE_UP_HOST}"}, {"apiKey": "k" * 12},
        entity_type=ENTITY_CUSTOMER, company_code="CO1", transport=httpx.MockTransport(handler),
    )

    def probe():
        probes.append(1)
        return SorentoContractInfo(version=ContractVersion.parse(version), entities=["customers"]) if version else None

    sink.fetch_contract_detail = probe
    record = CanonicalCustomer(source_ref="BOOK_A:1", code="CUST-001", name="A", overdue_limit=Decimal("0"))
    sink.write_batch([record], request_id="t1")
    sink.write_batch([record], request_id="t2")
    assert len(probes) == 1
    assert [("overdue_limit" in r) for r in posts] == [sent, sent]


# ── backfill ────────────────────────────────────────────────────────────────


@pytest.fixture
def db(session_factory):
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


def _task(db, name: str, *, columns=None, path="/debtorbypage", source_impl=SOURCE_IMPL_AUTOCOUNT_HTTP,
          tenant_id=DEFAULT_TENANT_ID, company_tenant=None, mapped=True, old_row=None) -> AcEntityConfig:
    company_tenant = company_tenant or tenant_id
    connection = Connection(
        tenant_id=company_tenant, provider="autocount", type="erp", name=name,
        config_json={"baseUrl": f"https://{MADE_UP_HOST}/api", "auth": "none"},
        credentials_json=None, is_active=True,
    )
    db.add(connection)
    db.flush()
    company = AcCompany(
        tenant_id=company_tenant, connection_id=connection.id, database_name=name,
        company_name=name, name=name, is_active=True,
    )
    db.add(company)
    db.flush()
    config = AcEntityConfig(
        tenant_id=tenant_id, company_id=company.id, entity_type=ENTITY_CUSTOMER, source_impl=source_impl,
        source_config={"connectionId": connection.id, "path": path, "keyFields": ["AccNo"]},
        result_columns=list(columns or []),
    )
    db.add(config)
    rows = [("AccNo", "code", True), ("CompanyName", "name", True)] if mapped else []
    if old_row:
        rows.append((old_row, "credit_limit", False))
    for order, (source, field, enabled) in enumerate(rows):
        db.add(AcFieldMapping(
            tenant_id=tenant_id, company_id=company.id, entity_type=ENTITY_CUSTOMER, scope=SCOPE_HEADER,
            source_path=source, canonical_field=field, is_required=False, is_enabled=enabled, sort_order=order,
            transform="decimal" if field == "credit_limit" else "string",
        ))
    db.commit()
    return config


def _rows(db, config) -> Dict[str, Any]:
    db.expire_all()
    rows = db.query(AcFieldMapping).filter(
        AcFieldMapping.company_id == config.company_id,
        AcFieldMapping.canonical_field.in_(sorted(LIMIT_KEYS)),
    ).order_by(AcFieldMapping.sort_order).all()
    return [(r.source_path, r.canonical_field, r.is_enabled) for r in rows]


ON = [("CreditLimit", "credit_limit", True), ("OverdueLimit", "overdue_limit", True)]
OFF = [(s, f, False) for s, f, _ in ON]


@pytest.mark.parametrize("name", ["COMPANY_A", "COMPANY_B"])
@pytest.mark.parametrize("columns", [None, ["AccNo", "CreditLimit", "OverdueLimit"]])
def test_backfill_adds_both_rows_once(db, name, columns):
    config = _task(db, name, columns=columns)
    assert _backfill(db) == 2
    assert _rows(db, config) == ON
    row = db.query(AcFieldMapping).filter_by(company_id=config.company_id, canonical_field="credit_limit").one()
    assert (row.transform, row.formula, row.is_required, row.is_source_owned, row.sort_order) == (
        "decimal", None, False, True, 2)
    assert _backfill(db) == 0
    assert _rows(db, config) == ON


def test_backfill_turns_the_row_revision_0013_switched_off_back_on(db):
    config = _task(db, "BOOK_OLD", old_row="CreditLimit")
    assert _backfill(db) == 2
    assert _rows(db, config) == ON
    assert _backfill(db) == 0


def test_backfill_leaves_a_disabled_row_with_another_source_alone(db):
    config = _task(db, "BOOK_OWN", old_row="SomethingElse")
    assert _backfill(db) == 1
    assert _rows(db, config) == [("SomethingElse", "credit_limit", False), ON[1]]


@pytest.mark.parametrize("kwargs", [
    {"columns": ["AccNo", "CompanyName"]},
    {"path": "/somethingelse"},
    {"columns": ["AccNo", "CompanyName"], "old_row": "CreditLimit"},
], ids=["columns-lack-it", "other-path", "old-row"])
def test_backfill_leaves_the_rows_off_with_a_warning_when_the_source_lacks_them(db, caplog, kwargs):
    config = _task(db, "BOOK_LACKS", **kwargs)
    config_id = config.id
    with caplog.at_level(logging.WARNING):
        _backfill(db)
    assert _rows(db, config) == OFF
    messages = [r.getMessage() for r in caplog.records if config_id in r.getMessage()]
    assert len(messages) == 2
    assert all("does not list" in m and "is not the" not in m for m in messages)
    assert MADE_UP_HOST not in caplog.text


def test_backfill_decides_each_column_on_its_own(db):
    config = _task(db, "BOOK_HALF", columns=["AccNo", "CreditLimit"])
    _backfill(db)
    assert _rows(db, config) == [ON[0], OFF[1]]


@pytest.mark.parametrize("kwargs", [
    {"mapped": False}, {"source_impl": SOURCE_IMPL_SQL_DB}, {"source_impl": SOURCE_IMPL_AUTOCOUNT_READ},
    {"company_tenant": "tenant-other"},
], ids=["unmapped", "database", "vendor", "foreign-company"])
def test_backfill_leaves_other_tasks_alone(db, kwargs):
    config = _task(db, "BOOK_SKIP", **kwargs)
    assert _backfill(db) == 0
    assert _rows(db, config) == []


def test_backfill_scoped_to_one_tenant(db):
    mine, other = _task(db, "BOOK_MINE"), _task(db, "BOOK_THEIRS", tenant_id="tenant-other")
    assert _backfill(db, tenant_id=DEFAULT_TENANT_ID) == 2
    assert (_rows(db, mine), _rows(db, other)) == (ON, [])


def test_backfill_is_a_no_op_before_its_tables_exist():
    with sa.create_engine("sqlite://").begin() as conn:
        assert _backfill(conn) == 0


def test_update_tenant_from_0_37_adds_missing_rows(db):
    """A host whose module revisions never ran (``create_all``)."""
    config = _task(db, "BOOK_UPD")
    update_tenant(db, DEFAULT_TENANT_ID, "0.37.0")
    db.commit()
    assert _rows(db, config) == ON


@pytest.mark.parametrize("from_version", ["0.4.0", "0.37.0", "0.38.0"])
def test_a_module_update_never_switches_a_limit_row_on_or_off(db, from_version):
    """The revision ran at deploy; the tenant's own Update comes later. Rows
    switched off in between (the undo) stay off, and nobody's update touches
    another tenant's rows."""
    undone = _task(db, "BOOK_UNDO", old_row="CreditLimit")
    other = _task(db, "BOOK_THEIRS", tenant_id="tenant-other")
    _backfill(db)
    db.query(AcFieldMapping).filter(
        AcFieldMapping.company_id == undone.company_id,
        AcFieldMapping.canonical_field.in_(sorted(LIMIT_KEYS)),
    ).update({"is_enabled": False}, synchronize_session=False)
    db.commit()
    update_tenant(db, DEFAULT_TENANT_ID, from_version)
    db.commit()
    assert _rows(db, undone) == OFF
    assert _rows(db, other) == ON


def test_the_module_revision_runs_the_backfill_on_the_single_head():
    revisions, downs, mine = {}, set(), None
    for path in VERSIONS_DIR.glob("*.py"):
        text = path.read_text()
        revision = re.search(r'^revision[^=]*=\s*"([^"]+)"', text, re.M).group(1)
        down = re.search(r'^down_revision[^=]*=\s*"([^"]+)"', text, re.M)
        revisions[revision] = path
        if down:
            downs.add(down.group(1))
        if "backfill_customer_limits" in text:
            mine = (revision, path)
    assert len(set(revisions) - downs) == 1
    assert mine and len(mine[0]) <= 32
    spec = importlib.util.spec_from_file_location("_ac_rev_limits", mine[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == mine[0]


# ── a limit-only change is a change ─────────────────────────────────────────


@both
@pytest.mark.parametrize("stale_columns", [False, True], ids=["fresh", "stale-columns"])
def test_a_limit_only_change_is_staged_by_the_next_run(db, monkeypatch, source, field, stale_columns):
    """Also when the cached column list predates the limit, so the row hash
    alone would not see the change."""
    import modules.autocount.http_source.source as http_source
    from modules.autocount.sync import AUTOCOUNT_SYNC, run_autocount_sync

    config = _task(db, "BOOK_RUN", columns=["AccNo", "CompanyName", "IsActive"] if stale_columns else None)
    for order, row in enumerate(CUSTOMER_HTTP_PRESET.rows):
        if row.canonical_field in LIMIT_KEYS | {"is_active"}:
            db.add(AcFieldMapping(
                tenant_id=DEFAULT_TENANT_ID, company_id=config.company_id, entity_type=ENTITY_CUSTOMER,
                scope=SCOPE_HEADER, source_path=row.source_path, canonical_field=row.canonical_field,
                transform=row.transform, is_enabled=True, is_required=False, sort_order=10 + order,
            ))
    db.commit()
    real = http_source.HttpApiClient

    def run(**limits):
        client = httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=[_raw(**limits)])))
        monkeypatch.setattr(http_source, "HttpApiClient", lambda url, **kw: real(url, transport=client))
        job = JobService(db).create(type=AUTOCOUNT_SYNC, tenant_id=DEFAULT_TENANT_ID, payload={
            "companyId": config.company_id, "entityType": ENTITY_CUSTOMER, "mode": "manual"})
        run_autocount_sync(db, job)
        rows = db.query(AcStagedRecord).filter_by(company_id=config.company_id, job_id=job.id).all()
        for row in rows:
            row.status = STAGED_PUSHED
        db.commit()
        return [row.canonical_json[field] for row in rows]

    assert run(**{source: 30000}) == ["30000.00"]
    assert run(**{source: 30000}) == []
    assert run(**{source: 25000}) == ["25000.00"]
    assert run(**{source: 0}) == ["0"]


def test_the_run_page_lists_the_customer_that_failed(db, monkeypatch):
    """The page asks for ``changed=True``. A failed record has no diff, yet it
    is the one an operator must see, with the error naming the field."""
    import modules.autocount.http_source.source as http_source
    from modules.autocount.schemas import StagedRecordItem
    from modules.autocount.services.sync_service import SyncService
    from modules.autocount.sync import AUTOCOUNT_SYNC, run_autocount_sync

    config = _task(db, "BOOK_FAIL", columns=["AccNo", "CompanyName", "CreditLimit", "OverdueLimit"])
    db.add(AcFieldMapping(
        tenant_id=DEFAULT_TENANT_ID, company_id=config.company_id, entity_type=ENTITY_CUSTOMER,
        scope=SCOPE_HEADER, source_path="IsActive", canonical_field="is_active", transform="t_f_bool",
        is_enabled=True, is_required=False, sort_order=5,
    ))
    _backfill(db)
    db.commit()
    real = http_source.HttpApiClient
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=[
        _raw("CUST-001", CreditLimit=30000), _raw("CUST-003", CreditLimit=-1)])))
    monkeypatch.setattr(http_source, "HttpApiClient", lambda url, **kw: real(url, transport=client))
    job = JobService(db).create(type=AUTOCOUNT_SYNC, tenant_id=DEFAULT_TENANT_ID, payload={
        "companyId": config.company_id, "entityType": ENTITY_CUSTOMER, "mode": "manual"})
    run_autocount_sync(db, job)

    def page(changed):
        _job, rows, total, filtered, no_change = SyncService(db).staged_page(
            DEFAULT_TENANT_ID, job.id, changed=changed)
        return {r.doc_no or r.canonical_json["code"]: r for r in rows}, total, filtered, no_change

    rows, total, filtered, no_change = page(True)
    assert (set(rows), total, filtered, no_change) == ({"CUST-001", "CUST-003"}, 2, 2, 0)
    item = StagedRecordItem.model_validate(rows["CUST-003"])
    assert item.status == "FAILED"
    assert "credit_limit" in item.error and "negative" in item.error
    # A record that failed on delivery can carry an empty diff: still listed once.
    rows["CUST-003"].diff_json = {}
    db.commit()
    assert page(True)[2:] == (2, 0)
    assert page(False)[2] == 0
