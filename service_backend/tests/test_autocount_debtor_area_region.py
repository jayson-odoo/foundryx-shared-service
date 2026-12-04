"""AutoCount Debtor ``AreaCode`` on the customer feed (lane
SS-DEBTOR-AREA-REGION, partner of the CRM lane DEALER-COST-S1).

RED before the implementation. Same shape as ``market_segment_code``
(SS-DEBTOR-TYPE): the open REST ``/debtorbypage`` row carries ``AreaCode``
(Text, 12) and the ESB dropped it. It now travels as ``region`` - a key the
CRM's customer ingest already accepts - on the push payload and the
pull-gateway snapshot rows (both ``CanonicalCustomer.sink_payload()``).

Wire contract:
* key ``region``, a string, trimmed, the area exactly as AutoCount holds it
  (no case folding, no lookup, no area list here - the CRM maps it);
* OMITTED (never ``null``) when the Debtor's ``AreaCode`` is blank/absent -
  the master ``sink_payload`` rule, so a blank never clears a CRM value.

Existing tenants: every existing ``customer`` task gets an
``AreaCode -> region`` row via ``backfill_customer_area_region`` (module
Alembic 0054 + ``update_tenant`` from < 0.26.0).
"""
from __future__ import annotations

import importlib.util
import json
import logging
import pathlib
import re
from typing import Any, Dict

import pytest
import sqlalchemy as sa

import modules.autocount as autocount_module
from app.models import DEFAULT_TENANT_ID
from app.models.connection import Connection
from app.secrets import encrypt_secret
from modules.autocount.canonical.masters import ENTITY_CUSTOMER, CanonicalCustomer
from modules.autocount.mapping import (
    DEFAULT_CUSTOMER_MAPPING,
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
    AcCompany,
    AcEntityConfig,
    AcFieldMapping,
)
from modules.autocount.presets import CUSTOMER_HTTP_PRESET

MODULE_ROOT = pathlib.Path(autocount_module.__file__).resolve().parent
VERSIONS_DIR = MODULE_ROOT / "alembic" / "versions"
FIXTURE = pathlib.Path(__file__).resolve().parent / "fixtures" / "autocount_http" / "debtor_page.json"

HELPER_NAME = "backfill_customer_area_region"
PREVIOUS_REVISION = "0053_autocount_item_reorder"


def _backfill():
    from modules.autocount import backfill

    helper = getattr(backfill, HELPER_NAME, None)
    if helper is None:
        pytest.fail(f"modules.autocount.backfill has no `{HELPER_NAME}` helper yet")
    return helper


# ═════════════════════════ Group A - canonical, preset, wire ════════════════


def test_canonical_customer_sends_region_right_after_payment_terms_code():
    fields = CanonicalCustomer.SINK_FIELDS
    assert "region" in fields
    assert fields.index("region") == fields.index("payment_terms_code") + 1


def test_sink_payload_carries_region_verbatim():
    customer = CanonicalCustomer(source_ref="DB:1", code="300-X001", name="A", region="NORTHERN")
    assert customer.sink_payload()["region"] == "NORTHERN"


def test_sink_payload_omits_region_when_none():
    payload = CanonicalCustomer(source_ref="DB:1", code="300-X001", name="A").sink_payload()
    assert "region" not in payload


def test_supplier_never_carries_region():
    """The supplier feed is out of scope - the field is customer-only."""
    from modules.autocount.canonical.masters import CanonicalSupplier

    assert "region" not in CanonicalSupplier.SINK_FIELDS
    assert all(r.canonical_field != "region" for r in DEFAULT_SUPPLIER_MAPPING)


def test_mapping_catalog_accepts_region_for_customer_only():
    assert "region" in accepted_field_names(ENTITY_CUSTOMER)
    assert "region" not in accepted_field_names("supplier")


def test_customer_source_catalog_offers_area_code():
    assert "AreaCode" in ac_source_fields(ENTITY_CUSTOMER)


def test_default_vendor_customer_mapping_maps_area_code():
    rows = [r for r in DEFAULT_CUSTOMER_MAPPING if r.canonical_field == "region"]
    assert len(rows) == 1
    row = rows[0]
    assert (row.source_path, row.transform, row.scope) == ("AreaCode", "string", SCOPE_HEADER)
    assert row.is_enabled is True and row.is_required is False
    assert row.formula is None


def test_customer_preset_maps_area_code_enabled_after_display_term():
    pairs = [(f.source_path, f.canonical_field) for f in CUSTOMER_HTTP_PRESET.rows]
    assert ("AreaCode", "region") in pairs
    assert pairs.index(("AreaCode", "region")) == pairs.index(("DisplayTerm", "payment_terms_code")) + 1
    row = CUSTOMER_HTTP_PRESET.rows[pairs.index(("AreaCode", "region"))]
    assert row.transform == "string"
    assert row.enabled is True
    assert row.required is False
    assert row.formula is None


def _engine(rows=None) -> MappingEngine:
    rows = rows if rows is not None else [
        MappingRow(
            source_path=f.source_path, canonical_field=f.canonical_field,
            transform=f.transform, formula=f.formula, is_required=f.required,
            is_enabled=f.enabled,
        )
        for f in CUSTOMER_HTTP_PRESET.rows
    ]
    return MappingEngine(
        rows, entity_type=ENTITY_CUSTOMER,
        profile=flat_profile(ENTITY_CUSTOMER, list(CUSTOMER_HTTP_PRESET.key_fields)),
        database_name="AED_EXAMPLE",
    )


def _without_region() -> MappingEngine:
    return _engine([r for r in _engine().header_rows if r.canonical_field != "region"])


def _raw(**overrides: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "AccNo": "300-X001", "CompanyName": "Example Trading", "Phone1": "",
        "SalesAgent": "AGENT A", "DebtorType": "TYPEA", "DisplayTerm": "30 DAYS",
        "AreaCode": "CENTRAL", "IsActive": "T",
    }
    base.update(overrides)
    return base


@pytest.mark.parametrize(
    "area, expected",
    [
        # The five live areas, in both companies' own spellings - sent as
        # AutoCount holds them, no translation (the CRM maps local/outstation).
        ("CENTRAL", "CENTRAL"),
        ("NORTHERN", "NORTHERN"),
        ("SOUTHERN", "SOUTHERN"),
        ("EAST COAST", "EAST COAST"),
        ("EAST MALAYSI", "EAST MALAYSI"),
        ("EAST M'SIA", "EAST M'SIA"),
        ("East Malaysia", "East Malaysia"),
        ("  NORTHERN ", "NORTHERN"),
    ],
)
def test_preset_maps_area_code_onto_the_wire(area, expected):
    mapped = _engine().map_document(_raw(AreaCode=area))
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert mapped.record.sink_payload()["region"] == expected


def test_default_vendor_mapping_maps_area_code_onto_the_wire():
    engine = MappingEngine(
        list(DEFAULT_CUSTOMER_MAPPING), entity_type=ENTITY_CUSTOMER, database_name="AED_EXAMPLE",
    )
    raw = {"AccNo": "300-X001", "CompanyName": "Example Trading", "IsActive": "T",
           "AreaCode": "EAST COAST",
           "Data": [{"AutoKey": 1, "LastModified": "2026/12/01 10:00:00"}]}
    mapped = engine.map_document(raw)
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert mapped.record.sink_payload()["region"] == "EAST COAST"


@pytest.mark.parametrize("blank", ["", "   ", None])
def test_blank_area_code_is_omitted_never_null(blank):
    mapped = _engine().map_document(_raw(AreaCode=blank))
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert "region" not in mapped.record.sink_payload()


def test_absent_area_code_column_is_omitted():
    raw = _raw()
    raw.pop("AreaCode")
    mapped = _engine().map_document(raw)
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert "region" not in mapped.record.sink_payload()


def test_blank_area_code_leaves_the_payload_byte_identical_to_before():
    """Only a NON-blank area changes the payload (and so the staged hash): a
    customer with a blank area never re-sends because of this lane."""
    raw = _raw(AreaCode="")
    assert _engine().map_document(dict(raw)).record.sink_payload() == \
        _without_region().map_document(dict(raw)).record.sink_payload()


def test_kill_without_the_row_a_set_area_never_reaches_the_wire():
    """KILL: drop the mapping row and the area is lost again - this lane's
    row is the one thing that carries it."""
    raw = _raw(AreaCode="NORTHERN")
    assert "region" not in _without_region().map_document(dict(raw)).record.sink_payload()
    assert _engine().map_document(dict(raw)).record.sink_payload()["region"] == "NORTHERN"


def test_fixture_debtor_rows_deliver_area_code():
    """The recorded ``/debtorbypage`` rows both carry an ``AreaCode``."""
    rows = json.loads(FIXTURE.read_text())["Data"]
    got = [_engine().map_document(dict(r)).record.sink_payload()["region"] for r in rows]
    assert got == [str(r["AreaCode"]).strip() for r in rows]
    assert all(got)


# ═════════════════════════ Group B - backfill for existing tasks ════════════


@pytest.fixture
def db(session_factory):
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


def _company(db, *, database: str, tenant_id: str = DEFAULT_TENANT_ID) -> AcCompany:
    api = Connection(
        tenant_id=tenant_id, provider="autocount", type="erp", name=f"AutoCount {database}",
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


def _customer_config(db, company: AcCompany, *, source_impl: str = SOURCE_IMPL_AUTOCOUNT_HTTP,
                     path: str = "/debtorbypage", result_columns=None,
                     tenant_id: str = None, seed_rows: bool = True) -> AcEntityConfig:
    config = AcEntityConfig(
        tenant_id=tenant_id or company.tenant_id, company_id=company.id,
        entity_type=ENTITY_CUSTOMER, source_impl=source_impl,
    )
    if source_impl == SOURCE_IMPL_AUTOCOUNT_HTTP:
        config.source_config = {"connectionId": "conn-x", "path": path, "keyFields": ["AccNo"]}
    elif source_impl == SOURCE_IMPL_SQL_DB:
        config.source_config = {"connectionId": "conn-x", "query": "SELECT 1", "keyColumns": ["AccNo"]}
    config.result_columns = list(result_columns or [])
    db.add(config)
    db.commit()
    db.refresh(config)
    if seed_rows:
        # A real task already maps something (its default/preset seed).
        _seed_existing_rows(db, company)
    return config


def _seed_existing_rows(db, company: AcCompany) -> None:
    for order, (src, dst) in enumerate(
        (("AccNo", "code"), ("CompanyName", "name"), ("Phone1", "phone_number"))
    ):
        db.add(AcFieldMapping(
            tenant_id=company.tenant_id, company_id=company.id, entity_type=ENTITY_CUSTOMER,
            scope=SCOPE_HEADER, source_path=src, canonical_field=dst,
            transform="string", is_enabled=True, is_required=(dst == "code"), sort_order=order,
        ))
    db.commit()


def _rows(db, company_id: str, field: str = "region"):
    return [
        r for r in (
            db.query(AcFieldMapping)
            .filter(
                AcFieldMapping.company_id == company_id,
                AcFieldMapping.entity_type == ENTITY_CUSTOMER,
                AcFieldMapping.scope == SCOPE_HEADER,
            )
            .order_by(AcFieldMapping.sort_order)
            .all()
        )
        if r.canonical_field == field
    ]


def test_backfill_seeds_an_enabled_row_on_an_http_debtor_task(db):
    company = _company(db, database="AED_AR_HTTP")
    _customer_config(db, company)
    db.expire_all()

    assert _backfill()(db, schema=None) == 1
    db.expire_all()

    rows = _rows(db, company.id)
    assert len(rows) == 1
    row = rows[0]
    assert (row.source_path, row.transform, row.formula) == ("AreaCode", "string", None)
    assert row.is_enabled is True and row.is_required is False and row.is_source_owned is True
    assert row.sort_order == 3  # next after the existing rows
    assert row.tenant_id == company.tenant_id


def test_backfill_enables_on_the_vendor_api_source(db):
    """The vendor Debtor API is the default-mapping path - treated as known
    good exactly like DebtorType (a row without the key just omits it)."""
    company = _company(db, database="AED_AR_READ")
    _customer_config(db, company, source_impl=SOURCE_IMPL_AUTOCOUNT_READ)
    _backfill()(db, schema=None)
    db.expire_all()
    assert [r.is_enabled for r in _rows(db, company.id)] == [True]


def test_backfill_enables_when_result_columns_carry_debtor_type(db):
    company = _company(db, database="AED_AR_SQL_OK")
    _customer_config(db, company, source_impl=SOURCE_IMPL_SQL_DB,
                     result_columns=["AccNo", "CompanyName", "AreaCode"])
    _backfill()(db, schema=None)
    db.expire_all()
    assert [r.is_enabled for r in _rows(db, company.id)] == [True]


def test_backfill_seeds_disabled_with_a_warning_when_source_lacks_debtor_type(db, caplog):
    company = _company(db, database="AED_AR_SQL_NO")
    config = _customer_config(db, company, source_impl=SOURCE_IMPL_SQL_DB,
                              result_columns=["AccNo", "CompanyName"])
    config_id = config.id
    with caplog.at_level(logging.WARNING):
        _backfill()(db, schema=None)
    db.expire_all()
    assert [r.is_enabled for r in _rows(db, company.id)] == [False]
    assert [r for r in caplog.records if config_id in r.getMessage()]


def test_backfill_disables_on_a_custom_http_path(db):
    company = _company(db, database="AED_AR_PATH")
    _customer_config(db, company, path="/somethingelse")
    _backfill()(db, schema=None)
    db.expire_all()
    assert [r.is_enabled for r in _rows(db, company.id)] == [False]


def test_backfill_skips_a_task_with_no_mapping_rows(db):
    """A never-mapped task gets its WHOLE default/preset mapping (which
    already carries the row) from the seed gated on an EMPTY mapping - a
    lone backfilled row would block that seed forever."""
    company = _company(db, database="AED_AR_EMPTY")
    _customer_config(db, company, seed_rows=False)
    assert _backfill()(db, schema=None) == 0
    db.expire_all()
    assert db.query(AcFieldMapping).filter(AcFieldMapping.company_id == company.id).count() == 0


def test_update_tenant_still_seeds_the_full_default_on_an_unmapped_vendor_task(db):
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, database="AED_AR_FULLSEED")
    _customer_config(db, company, source_impl=SOURCE_IMPL_AUTOCOUNT_READ, seed_rows=False)
    update_tenant(db, DEFAULT_TENANT_ID, "0.25.0")
    db.commit()
    db.expire_all()
    fields = {
        r.canonical_field for r in db.query(AcFieldMapping).filter(
            AcFieldMapping.company_id == company.id,
            AcFieldMapping.entity_type == ENTITY_CUSTOMER,
        )
    }
    assert {r.canonical_field for r in DEFAULT_CUSTOMER_MAPPING} <= fields
    assert len(_rows(db, company.id)) == 1


def test_backfill_leaves_an_existing_row_alone_in_any_state(db):
    company = _company(db, database="AED_AR_OWN")
    _customer_config(db, company, seed_rows=False)
    db.add(AcFieldMapping(
        tenant_id=company.tenant_id, company_id=company.id, entity_type=ENTITY_CUSTOMER,
        scope=SCOPE_HEADER, source_path="Attention", canonical_field="region",
        transform="string", is_enabled=False, is_required=False, sort_order=0,
    ))
    db.commit()
    existing_id = _rows(db, company.id)[0].id
    db.expire_all()

    assert _backfill()(db, schema=None) == 0
    db.expire_all()
    rows = _rows(db, company.id)
    assert [r.id for r in rows] == [existing_id]
    assert rows[0].source_path == "Attention" and rows[0].is_enabled is False


def test_backfill_is_idempotent(db):
    company = _company(db, database="AED_AR_TWICE")
    _customer_config(db, company)
    helper = _backfill()
    assert helper(db, schema=None) == 1
    assert helper(db, schema=None) == 0
    db.expire_all()
    assert len(_rows(db, company.id)) == 1


def test_backfill_touches_only_customer_tasks(db):
    company = _company(db, database="AED_AR_OTHER")
    config = AcEntityConfig(
        tenant_id=company.tenant_id, company_id=company.id,
        entity_type="supplier", source_impl=SOURCE_IMPL_AUTOCOUNT_READ,
    )
    db.add(config)
    db.commit()
    assert _backfill()(db, schema=None) == 0
    assert db.query(AcFieldMapping).filter(
        AcFieldMapping.canonical_field == "region"
    ).count() == 0


def test_backfill_skips_a_config_whose_company_belongs_to_another_tenant(db, caplog):
    leaking = _company(db, database="AED_AR_LEAK", tenant_id="tenant-leak-area-region")
    config = _customer_config(db, leaking, tenant_id=DEFAULT_TENANT_ID)
    config_id = config.id
    with caplog.at_level(logging.WARNING):
        _backfill()(db, schema=None)
    db.expire_all()
    assert db.query(AcFieldMapping).filter(
        AcFieldMapping.company_id == leaking.id,
        AcFieldMapping.canonical_field == "region",
    ).count() == 0
    assert [r for r in caplog.records if config_id in r.getMessage()]


def test_backfill_is_a_no_op_on_a_schema_that_predates_its_tables():
    helper = _backfill()
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE ac_entity_config (id TEXT PRIMARY KEY, tenant_id TEXT, "
            "company_id TEXT, entity_type TEXT)"
        )
        conn.exec_driver_sql("INSERT INTO ac_entity_config VALUES ('c', 't', 'c', 'customer')")
    with engine.begin() as conn:
        assert helper(conn, schema=None) == 0
    with sa.create_engine("sqlite://").begin() as conn:
        assert helper(conn, schema=None) == 0


def test_revision_0054_chains_onto_0053_and_calls_the_helper():
    candidates = sorted(VERSIONS_DIR.glob("0054_*.py"))
    assert len(candidates) == 1, [p.name for p in candidates]
    path = candidates[0]
    text = path.read_text()
    revision = re.search(r'^revision[^=]*=\s*"([^"]+)"', text, re.M)
    assert revision and len(revision.group(1)) <= 32
    spec = importlib.util.spec_from_file_location("_ac_rev_0054", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.down_revision == PREVIOUS_REVISION
    assert HELPER_NAME in text
    for other in VERSIONS_DIR.glob("*.py"):
        if other == path:
            continue
        down = re.search(r'^down_revision[^=]*=\s*"([^"]+)"', other.read_text(), re.M)
        assert not (down and down.group(1) == PREVIOUS_REVISION), other.name


def test_manifest_version_is_bumped_past_0_25_0():
    manifest = json.loads((MODULE_ROOT / "manifest.json").read_text())
    assert tuple(int(p) for p in manifest["version"].split(".")) >= (0, 26, 0)


def test_user_agent_matches_the_manifest_version():
    from modules.autocount.http_source.client import USER_AGENT

    manifest = json.loads((MODULE_ROOT / "manifest.json").read_text())
    assert USER_AGENT.endswith("/" + manifest["version"])


def test_update_tenant_from_0_25_seeds_the_row(db):
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, database="AED_AR_UPD")
    _customer_config(db, company)
    update_tenant(db, DEFAULT_TENANT_ID, "0.25.0")
    db.commit()
    db.expire_all()
    assert [r.is_enabled for r in _rows(db, company.id)] == [True]


def test_update_tenant_from_0_26_never_reseeds_a_row_an_operator_deleted(db):
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, database="AED_AR_DEL")
    _customer_config(db, company)
    update_tenant(db, DEFAULT_TENANT_ID, "0.25.0")
    db.commit()
    rows = _rows(db, company.id)
    assert len(rows) == 1
    db.delete(rows[0])
    db.commit()

    update_tenant(db, DEFAULT_TENANT_ID, "0.26.0")
    db.commit()
    db.expire_all()
    assert _rows(db, company.id) == []


def test_scoped_backfill_touches_only_that_tenant(db):
    mine = _company(db, database="AED_AR_SCOPE_A")
    other = _company(db, database="AED_AR_SCOPE_B", tenant_id="tenant-area-region-b")
    _customer_config(db, mine)
    _customer_config(db, other)

    assert _backfill()(db, schema=None, tenant_id=DEFAULT_TENANT_ID) == 1
    db.expire_all()
    assert len(_rows(db, mine.id)) == 1
    assert _rows(db, other.id) == []


# ═════════════════════════ Group C - both companies, hand edits ═════════════


def _debtor_task_with_existing_rows(db, company: AcCompany) -> AcEntityConfig:
    """A task as it stands on the live books today: the ``/debtorbypage``
    preset seeded at first save, before AreaCode existed (DebtorType and
    DisplayTerm already backfilled)."""
    config = _customer_config(db, company, seed_rows=False)
    rows = [f for f in CUSTOMER_HTTP_PRESET.rows if f.canonical_field != "region"]
    for order, f in enumerate(rows):
        db.add(AcFieldMapping(
            tenant_id=company.tenant_id, company_id=company.id, entity_type=ENTITY_CUSTOMER,
            scope=SCOPE_HEADER, source_path=f.source_path, canonical_field=f.canonical_field,
            transform=f.transform, formula=f.formula, is_enabled=f.enabled,
            is_required=f.required, sort_order=order,
        ))
    db.commit()
    return config


def _snapshot(db, company_id: str):
    return sorted(
        (r.id, r.source_path, r.canonical_field, r.transform, r.formula, r.is_enabled,
         r.is_required, r.sort_order)
        for r in db.query(AcFieldMapping).filter(AcFieldMapping.company_id == company_id)
    )


def test_both_companies_existing_debtor_tasks_get_the_row(db):
    first = _company(db, database="AED_AR_CO_ONE")
    second = _company(db, database="AED_AR_CO_TWO")
    _debtor_task_with_existing_rows(db, first)
    _debtor_task_with_existing_rows(db, second)
    before = {c.id: _snapshot(db, c.id) for c in (first, second)}

    assert _backfill()(db, schema=None) == 2
    db.expire_all()
    for company in (first, second):
        rows = _rows(db, company.id)
        assert [(r.source_path, r.is_enabled) for r in rows] == [("AreaCode", True)]
        # Appended after the existing rows; every existing row byte-identical.
        assert rows[0].sort_order == len(before[company.id])
        assert [s for s in _snapshot(db, company.id) if s[0] != rows[0].id] == before[company.id]


def test_a_hand_changed_region_row_is_never_overwritten(db):
    """An admin pointed ``region`` at another column and switched it off - the
    fill never touches it (no second row, no re-point, no re-enable)."""
    company = _company(db, database="AED_AR_HAND")
    _debtor_task_with_existing_rows(db, company)
    db.add(AcFieldMapping(
        tenant_id=company.tenant_id, company_id=company.id, entity_type=ENTITY_CUSTOMER,
        scope=SCOPE_HEADER, source_path="Address4", canonical_field="region",
        transform="raw_text", is_enabled=False, is_required=False, sort_order=50,
    ))
    db.commit()
    before = _snapshot(db, company.id)

    assert _backfill()(db, schema=None) == 0
    db.expire_all()
    assert _snapshot(db, company.id) == before


def test_a_hand_mapped_area_code_on_another_field_is_left_alone(db):
    """An admin who already mapped AreaCode elsewhere keeps that row as is;
    the fill adds only the missing ``region`` row."""
    company = _company(db, database="AED_AR_HAND_SRC")
    _debtor_task_with_existing_rows(db, company)
    db.add(AcFieldMapping(
        tenant_id=company.tenant_id, company_id=company.id, entity_type=ENTITY_CUSTOMER,
        scope=SCOPE_HEADER, source_path="AreaCode", canonical_field="email",
        transform="string", is_enabled=False, is_required=False, sort_order=60,
    ))
    db.commit()
    before = _snapshot(db, company.id)

    assert _backfill()(db, schema=None) == 1
    db.expire_all()
    new = [s for s in _snapshot(db, company.id) if s not in before]
    assert [(s[1], s[2]) for s in new] == [("AreaCode", "region")]
    assert all(s in _snapshot(db, company.id) for s in before)


def test_running_the_fill_twice_on_both_companies_changes_nothing_the_second_time(db):
    first = _company(db, database="AED_AR_TWICE_ONE")
    second = _company(db, database="AED_AR_TWICE_TWO")
    _debtor_task_with_existing_rows(db, first)
    _debtor_task_with_existing_rows(db, second)
    helper = _backfill()
    assert helper(db, schema=None) == 2
    db.commit()
    after_first = {c.id: _snapshot(db, c.id) for c in (first, second)}
    assert helper(db, schema=None) == 0
    db.commit()
    db.expire_all()
    assert {c.id: _snapshot(db, c.id) for c in (first, second)} == after_first
