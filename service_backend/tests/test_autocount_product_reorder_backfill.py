"""Item reorder level / qty: preset lookup fields + backfill for existing
product tasks (crew lane SS-ACCOUNT-NO job 2, crew 16:57).

RED before the implementation.

Source (read live by crew on both books): ``ReOLevel`` and ``ReOQty``, JSON
numbers, on ``GET /itemuombypage`` (one row per item and unit), NOT on
``/itembypage``. They travel through the product task's EXISTING unit lookup
(joined ``ItemCode = ItemCode`` and ``BaseUOM = UOM``), which so far brings in
only ``Price`` as ``BaseUOMPrice``.

Backfill rules (crew):
* add ``ReOLevel`` / ``ReOQty`` to that lookup's fields, never a second field
  when one already reads the same remote under another name (the owner named
  one himself on the live task);
* never overwrite the operator's names or mapping rows;
* safe to run twice;
* the two fields are part of the reconcile row comparison.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import logging
import pathlib
from typing import Any, Dict, List

import pytest

import modules.autocount as autocount_module
from app.models import DEFAULT_TENANT_ID
from app.models.connection import Connection
from app.secrets import encrypt_secret
from modules.autocount.canonical.masters import ENTITY_PRODUCT
from modules.autocount.http_source.lookups import effective_result_columns, validate_lookups
from modules.autocount.mapping import SCOPE_HEADER, MappingEngine, MappingRow, flat_profile
from modules.autocount.models import (
    SOURCE_IMPL_AUTOCOUNT_HTTP,
    SOURCE_IMPL_SQL_DB,
    AcCompany,
    AcEntityConfig,
    AcFieldMapping,
)
from modules.autocount.presets import PRODUCT_HTTP_PRESET
from modules.autocount.sql_source.hashing import compared_columns_for, row_hash

MODULE_ROOT = pathlib.Path(autocount_module.__file__).resolve().parent
VERSIONS_DIR = MODULE_ROOT / "alembic" / "versions"

LEVEL_ALIAS = "BaseUOMReorderLevel"
QTY_ALIAS = "BaseUOMReorderQty"
MIGRATION_FILE = "0053_autocount_item_reorder.py"
REVISION = "0053_autocount_item_reorder"
PREVIOUS_REVISION = "0052_autocount_write_mode"

# The unit lookup as every existing product task holds it today (frozen copy
# of the pre-change preset entry).
OLD_UOM_LOOKUP: Dict[str, Any] = {
    "path": "/itemuombypage",
    "as": "uom",
    "on": [
        {"local": "ItemCode", "remote": "ItemCode"},
        {"local": "BaseUOM", "remote": "UOM", "match": "casefold_trim"},
    ],
    "fields": [{"remote": "Price", "as": "BaseUOMPrice"}],
}


def _backfill():
    from modules.autocount import backfill

    helper = getattr(backfill, "backfill_product_reorder", None)
    if helper is None:
        pytest.fail("modules.autocount.backfill has no `backfill_product_reorder` helper yet")
    return helper


# ═════════════════════════ preset ═══════════════════════════════════════════


def _uom_lookup() -> Dict[str, Any]:
    matches = [lk for lk in PRODUCT_HTTP_PRESET.lookups if lk["path"] == "/itemuombypage"]
    assert len(matches) == 1
    return matches[0]


def test_preset_unit_lookup_brings_in_reorder_fields_after_price():
    fields = _uom_lookup()["fields"]
    assert fields == [
        {"remote": "Price", "as": "BaseUOMPrice"},
        {"remote": "ReOLevel", "as": LEVEL_ALIAS},
        {"remote": "ReOQty", "as": QTY_ALIAS},
    ]


def test_preset_unit_lookup_join_is_unchanged():
    lookup = _uom_lookup()
    assert lookup["on"] == OLD_UOM_LOOKUP["on"]
    assert lookup["as"] == "uom"


def test_preset_lookups_pass_the_save_gate():
    assert validate_lookups(copy.deepcopy(list(PRODUCT_HTTP_PRESET.lookups)),
                            ["ItemCode", "BaseUOM", "Description"]) == {}


@pytest.mark.parametrize("alias, field", [(LEVEL_ALIAS, "reorder_level"), (QTY_ALIAS, "reorder_qty")])
def test_preset_maps_the_alias_enabled_with_the_decimal_transform(alias, field):
    rows = {f.canonical_field: f for f in PRODUCT_HTTP_PRESET.rows}
    row = rows[field]
    assert (row.source_path, row.transform, row.formula) == (alias, "decimal", None)
    assert row.enabled is True and row.required is False


def test_preset_reorder_rows_follow_the_price_row():
    fields = [f.canonical_field for f in PRODUCT_HTTP_PRESET.rows]
    assert fields[-3:] == ["list_price", "reorder_level", "reorder_qty"]


def _preset_engine() -> MappingEngine:
    rows = [
        MappingRow(source_path=f.source_path, canonical_field=f.canonical_field,
                   transform=f.transform, formula=f.formula, is_required=f.required,
                   is_enabled=f.enabled)
        for f in PRODUCT_HTTP_PRESET.rows
    ]
    return MappingEngine(rows, entity_type=ENTITY_PRODUCT,
                         profile=flat_profile(ENTITY_PRODUCT, ["ItemCode"]),
                         database_name="BOOK")


def _item(**over: Any) -> Dict[str, Any]:
    row: Dict[str, Any] = {"ItemCode": "ITEM1", "Description": "BASIN", "Desc2": "",
                           "ItemGroup": "G", "ItemBrand": "B", "ItemType": "T", "ItemClass": "",
                           "BaseUOM": "UNIT", "IsActive": "T", "BaseUOMPrice": 10.0,
                           LEVEL_ALIAS: 5, QTY_ALIAS: 12.5}
    row.update(over)
    return row


def test_preset_sends_the_lookup_values():
    payload = _preset_engine().map_document(_item()).record.sink_payload()
    assert payload["reorder_level"] == 5 and payload["reorder_qty"] == 12.5


def test_preset_sends_zero_from_the_api_as_zero():
    """The API sends a blank AutoCount cell as 0, and 0 is written (Excel parity)."""
    payload = _preset_engine().map_document(_item(**{LEVEL_ALIAS: 0, QTY_ALIAS: 0.0})).record.sink_payload()
    assert payload["reorder_level"] == 0 and payload["reorder_qty"] == 0


def test_preset_leaves_keys_out_when_the_lookup_missed():
    """No unit row for the item (an enrich miss): the alias never lands on the
    row, so nothing is sent and the CRM keeps its value."""
    raw = _item()
    raw.pop(LEVEL_ALIAS)
    raw.pop(QTY_ALIAS)
    mapped = _preset_engine().map_document(raw)
    assert mapped.ok
    payload = mapped.record.sink_payload()
    assert "reorder_level" not in payload and "reorder_qty" not in payload


# ═════════════════════════ picker + row comparison ══════════════════════════


def test_picker_offers_the_aliases_from_the_lookup_config_even_on_an_old_preview():
    """A preview saved before the change lists only /itembypage columns; the
    picker's columns add every configured lookup alias regardless."""
    old_preview = ["ItemCode", "Description", "BaseUOM", "LastModified"]
    columns = effective_result_columns(old_preview, list(PRODUCT_HTTP_PRESET.lookups))
    assert LEVEL_ALIAS in columns and QTY_ALIAS in columns


def test_reorder_aliases_are_in_the_default_row_comparison():
    columns = effective_result_columns(["ItemCode", "Description", "BaseUOM"],
                                       list(PRODUCT_HTTP_PRESET.lookups))
    compared = compared_columns_for(configured=[], result_columns=columns, key_columns=["ItemCode"])
    assert LEVEL_ALIAS in compared and QTY_ALIAS in compared


def test_a_reorder_level_change_alone_moves_the_row_hash():
    columns = effective_result_columns(["ItemCode", "Description", "BaseUOM"],
                                       list(PRODUCT_HTTP_PRESET.lookups))
    compared = compared_columns_for(configured=[], result_columns=columns, key_columns=["ItemCode"])
    assert row_hash(_item(), compared) != row_hash(_item(**{LEVEL_ALIAS: 6}), compared)
    assert row_hash(_item(), compared) != row_hash(_item(**{QTY_ALIAS: 1}), compared)


# ═════════════════════════ backfill ═════════════════════════════════════════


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


def _task(db, company: AcCompany, *, lookups=None, compared=None, path="/itembypage",
          source_impl=SOURCE_IMPL_AUTOCOUNT_HTTP, mapped=True, tenant_id=None,
          result_columns=None) -> AcEntityConfig:
    config = AcEntityConfig(
        tenant_id=tenant_id or company.tenant_id, company_id=company.id,
        entity_type=ENTITY_PRODUCT, source_impl=source_impl,
    )
    if source_impl == SOURCE_IMPL_AUTOCOUNT_HTTP:
        source: Dict[str, Any] = {"connectionId": "conn-x", "path": path, "keyFields": ["ItemCode"],
                                  "watermarkField": "LastModified"}
        if lookups is not None:
            source["lookups"] = lookups
        if compared is not None:
            source["comparedFields"] = compared
    else:
        source = {"connectionId": "conn-x", "query": "SELECT 1", "keyColumns": ["ItemCode"]}
    config.source_config = source
    config.result_columns = list(result_columns or ["ItemCode", "Description", "BaseUOM"])
    db.add(config)
    db.commit()
    db.refresh(config)
    if mapped:
        for order, (src, dst, transform) in enumerate((
            ("ItemCode", "code", "string"),
            ("Description", "name", "string"),
            ("BaseUOMPrice", "list_price", "string"),
        )):
            db.add(AcFieldMapping(
                tenant_id=company.tenant_id, company_id=company.id, entity_type=ENTITY_PRODUCT,
                scope=SCOPE_HEADER, source_path=src, canonical_field=dst, transform=transform,
                is_enabled=True, is_required=(dst == "code"), sort_order=order,
            ))
        db.commit()
    return config


def _rows(db, company_id: str, field: str) -> List[AcFieldMapping]:
    return (
        db.query(AcFieldMapping)
        .filter(AcFieldMapping.company_id == company_id,
                AcFieldMapping.entity_type == ENTITY_PRODUCT,
                AcFieldMapping.scope == SCOPE_HEADER,
                AcFieldMapping.canonical_field == field)
        .all()
    )


def _source(db, config_id: str) -> Dict[str, Any]:
    db.expire_all()
    return db.get(AcEntityConfig, config_id).source_config


def _uom_fields(source: Dict[str, Any]) -> List[Dict[str, str]]:
    return [lk for lk in source["lookups"] if lk["path"] == "/itemuombypage"][0]["fields"]


def test_stock_task_gets_both_lookup_fields_and_both_rows(db):
    company = _company(db, database="RO_STOCK")
    config = _task(db, company, lookups=[copy.deepcopy(OLD_UOM_LOOKUP)])
    assert _backfill()(db, schema=None) >= 1
    assert _uom_fields(_source(db, config.id)) == [
        {"remote": "Price", "as": "BaseUOMPrice"},
        {"remote": "ReOLevel", "as": LEVEL_ALIAS},
        {"remote": "ReOQty", "as": QTY_ALIAS},
    ]
    for alias, field in ((LEVEL_ALIAS, "reorder_level"), (QTY_ALIAS, "reorder_qty")):
        rows = _rows(db, company.id, field)
        assert len(rows) == 1
        row = rows[0]
        assert (row.source_path, row.transform, row.formula) == (alias, "decimal", None)
        assert row.is_enabled is True and row.is_required is False
        assert row.is_source_owned is True
        assert row.tenant_id == company.tenant_id
    assert sorted(r.sort_order for f in ("reorder_level", "reorder_qty")
                  for r in _rows(db, company.id, f)) == [3, 4]


def test_running_twice_changes_nothing_more(db):
    company = _company(db, database="RO_TWICE")
    config = _task(db, company, lookups=[copy.deepcopy(OLD_UOM_LOOKUP)])
    _backfill()(db, schema=None)
    first = copy.deepcopy(_source(db, config.id))
    assert _backfill()(db, schema=None) == 0
    assert _source(db, config.id) == first
    assert len(_rows(db, company.id, "reorder_level")) == 1
    assert len(_rows(db, company.id, "reorder_qty")) == 1


def test_operator_named_field_is_reused_never_doubled(db):
    """The owner already brought ReOLevel in as ``ReorderLevel`` on the live task."""
    company = _company(db, database="RO_OWNER")
    lookup = copy.deepcopy(OLD_UOM_LOOKUP)
    lookup["fields"].append({"remote": "ReOLevel", "as": "ReorderLevel"})
    config = _task(db, company, lookups=[lookup])
    _backfill()(db, schema=None)
    fields = _uom_fields(_source(db, config.id))
    assert fields == [
        {"remote": "Price", "as": "BaseUOMPrice"},
        {"remote": "ReOLevel", "as": "ReorderLevel"},
        {"remote": "ReOQty", "as": QTY_ALIAS},
    ]
    assert [r.source_path for r in _rows(db, company.id, "reorder_level")] == ["ReorderLevel"]
    assert [r.source_path for r in _rows(db, company.id, "reorder_qty")] == [QTY_ALIAS]


def test_operator_mapping_rows_are_never_touched(db):
    company = _company(db, database="RO_ROWS")
    lookup = copy.deepcopy(OLD_UOM_LOOKUP)
    lookup["fields"].append({"remote": "ReOLevel", "as": "ReorderLevel"})
    config = _task(db, company, lookups=[lookup])
    db.add(AcFieldMapping(
        tenant_id=company.tenant_id, company_id=company.id, entity_type=ENTITY_PRODUCT,
        scope=SCOPE_HEADER, source_path="ReorderLevel", canonical_field="reorder_level",
        transform="string", formula="round(number(value), 0)", is_enabled=False,
        is_required=False, sort_order=9,
    ))
    db.commit()
    _backfill()(db, schema=None)
    rows = _rows(db, company.id, "reorder_level")
    assert len(rows) == 1
    row = rows[0]
    assert (row.source_path, row.transform, row.formula, row.is_enabled, row.sort_order) == (
        "ReorderLevel", "string", "round(number(value), 0)", False, 9)
    assert _uom_fields(_source(db, config.id))[-1] == {"remote": "ReOQty", "as": QTY_ALIAS}


def test_near_spelled_remote_is_left_alone_with_a_warning(db, caplog):
    """The lookup engine matches the remote column EXACTLY at run time, so a
    field reading `` reoqty `` never yields a value: never reused (a silent
    dead mapping), never doubled; the operator is told."""
    company = _company(db, database="RO_CASE")
    lookup = copy.deepcopy(OLD_UOM_LOOKUP)
    lookup["fields"].append({"remote": " reoqty ", "as": "MyQty"})
    config = _task(db, company, lookups=[lookup])
    with caplog.at_level(logging.WARNING):
        _backfill()(db, schema=None)
    fields = _uom_fields(_source(db, config.id))
    assert [f["as"] for f in fields] == ["BaseUOMPrice", "MyQty", LEVEL_ALIAS]
    assert _rows(db, company.id, "reorder_qty") == []
    assert len(_rows(db, company.id, "reorder_level")) == 1
    assert len([r for r in caplog.records if config.id in r.getMessage()]) == 1


def test_non_list_compared_fields_is_left_alone(db):
    company = _company(db, database="RO_CMPBAD")
    config = _task(db, company, lookups=[copy.deepcopy(OLD_UOM_LOOKUP)], compared="Description")
    _backfill()(db, schema=None)
    source = _source(db, config.id)
    assert source["comparedFields"] == "Description"
    assert len(_uom_fields(source)) == 3


def test_explicit_compared_fields_gain_the_aliases(db):
    """A task whose operator picked the compared columns by hand would never
    see a reorder change on the reconcile: the aliases are appended."""
    company = _company(db, database="RO_CMP")
    config = _task(db, company, lookups=[copy.deepcopy(OLD_UOM_LOOKUP)],
                   compared=["Description", "BaseUOMPrice"])
    _backfill()(db, schema=None)
    assert _source(db, config.id)["comparedFields"] == [
        "Description", "BaseUOMPrice", LEVEL_ALIAS, QTY_ALIAS]


def test_operator_alias_is_added_to_explicit_compared_fields(db):
    company = _company(db, database="RO_CMP2")
    lookup = copy.deepcopy(OLD_UOM_LOOKUP)
    lookup["fields"].append({"remote": "ReOLevel", "as": "ReorderLevel"})
    config = _task(db, company, lookups=[lookup], compared=["Description", "ReorderLevel"])
    _backfill()(db, schema=None)
    assert _source(db, config.id)["comparedFields"] == ["Description", "ReorderLevel", QTY_ALIAS]


def test_empty_compared_fields_stay_empty(db):
    """Empty = every column, aliases included; writing a list would freeze it."""
    company = _company(db, database="RO_CMP3")
    config = _task(db, company, lookups=[copy.deepcopy(OLD_UOM_LOOKUP)], compared=[])
    _backfill()(db, schema=None)
    assert _source(db, config.id)["comparedFields"] == []


def test_task_without_the_unit_lookup_is_left_alone_with_one_warning(db, caplog):
    company = _company(db, database="RO_NOLK")
    config = _task(db, company, lookups=[])
    with caplog.at_level(logging.WARNING):
        _backfill()(db, schema=None)
    assert _source(db, config.id)["lookups"] == []
    assert _rows(db, company.id, "reorder_level") == []
    hits = [r for r in caplog.records if config.id in r.getMessage()]
    assert len(hits) == 1


def test_unit_lookup_joined_differently_is_left_alone(db, caplog):
    company = _company(db, database="RO_JOIN")
    lookup = copy.deepcopy(OLD_UOM_LOOKUP)
    lookup["on"] = [{"local": "ItemCode", "remote": "ItemCode"}]
    config = _task(db, company, lookups=[lookup])
    with caplog.at_level(logging.WARNING):
        _backfill()(db, schema=None)
    assert _uom_fields(_source(db, config.id)) == OLD_UOM_LOOKUP["fields"]
    assert _rows(db, company.id, "reorder_qty") == []
    assert len([r for r in caplog.records if config.id in r.getMessage()]) == 1


def test_alias_taken_by_another_field_is_skipped_with_a_warning(db, caplog):
    company = _company(db, database="RO_TAKEN")
    lookup = copy.deepcopy(OLD_UOM_LOOKUP)
    lookup["fields"].append({"remote": "Rate", "as": LEVEL_ALIAS})
    config = _task(db, company, lookups=[lookup])
    with caplog.at_level(logging.WARNING):
        _backfill()(db, schema=None)
    fields = _uom_fields(_source(db, config.id))
    assert [f["remote"] for f in fields] == ["Price", "Rate", "ReOQty"]
    assert _rows(db, company.id, "reorder_level") == []
    assert len(_rows(db, company.id, "reorder_qty")) == 1
    assert [r for r in caplog.records if config.id in r.getMessage()]


def test_fields_added_still_pass_the_lookup_save_gate(db):
    company = _company(db, database="RO_GATE")
    config = _task(db, company, lookups=[copy.deepcopy(OLD_UOM_LOOKUP)])
    _backfill()(db, schema=None)
    source = _source(db, config.id)
    assert validate_lookups(source["lookups"], ["ItemCode", "Description", "BaseUOM"]) == {}


def test_unmapped_task_gets_lookup_fields_but_no_rows(db):
    """A task with no header rows yet is seeded from the preset on first save;
    a lone backfilled row would block that seed (BL-SS-300)."""
    company = _company(db, database="RO_EMPTY")
    config = _task(db, company, lookups=[copy.deepcopy(OLD_UOM_LOOKUP)], mapped=False)
    _backfill()(db, schema=None)
    assert [f["as"] for f in _uom_fields(_source(db, config.id))] == [
        "BaseUOMPrice", LEVEL_ALIAS, QTY_ALIAS]
    assert _rows(db, company.id, "reorder_level") == []


def test_sql_and_custom_path_tasks_are_untouched(db):
    sql_company = _company(db, database="RO_SQL")
    sql = _task(db, sql_company, source_impl=SOURCE_IMPL_SQL_DB)
    path_company = _company(db, database="RO_PATH")
    custom = _task(db, path_company, lookups=[copy.deepcopy(OLD_UOM_LOOKUP)], path="/other")
    before_sql = copy.deepcopy(_source(db, sql.id))
    before_custom = copy.deepcopy(_source(db, custom.id))
    _backfill()(db, schema=None)
    assert _source(db, sql.id) == before_sql
    assert _source(db, custom.id) == before_custom
    assert _rows(db, sql_company.id, "reorder_level") == []
    assert _rows(db, path_company.id, "reorder_level") == []


def test_tenant_scope_is_respected(db):
    company = _company(db, database="RO_TEN")
    config = _task(db, company, lookups=[copy.deepcopy(OLD_UOM_LOOKUP)])
    assert _backfill()(db, schema=None, tenant_id="some-other-tenant") == 0
    assert _uom_fields(_source(db, config.id)) == OLD_UOM_LOOKUP["fields"]
    assert _rows(db, company.id, "reorder_level") == []


def test_other_entities_are_untouched(db):
    company = _company(db, database="RO_OTHER")
    config = AcEntityConfig(tenant_id=company.tenant_id, company_id=company.id,
                            entity_type="customer", source_impl=SOURCE_IMPL_AUTOCOUNT_HTTP)
    config.source_config = {"connectionId": "c", "path": "/itembypage",
                            "lookups": [copy.deepcopy(OLD_UOM_LOOKUP)]}
    db.add(config)
    db.commit()
    _backfill()(db, schema=None)
    assert _uom_fields(_source(db, config.id)) == OLD_UOM_LOOKUP["fields"]


# ═════════════════════════ wiring: update_tenant, manifest, migration ═══════


def test_manifest_version_is_bumped():
    manifest = json.loads((MODULE_ROOT / "manifest.json").read_text())
    assert tuple(int(p) for p in manifest["version"].split(".")) >= (0, 25, 0)


def test_update_tenant_runs_the_pass_from_below_0_25_0(db):
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, database="RO_UPD")
    config = _task(db, company, lookups=[copy.deepcopy(OLD_UOM_LOOKUP)])
    update_tenant(db, company.tenant_id, "0.24.0")
    db.commit()
    assert len(_uom_fields(_source(db, config.id))) == 3
    assert len(_rows(db, company.id, "reorder_qty")) == 1


def test_update_tenant_skips_the_pass_from_0_25_0(db):
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, database="RO_UPD2")
    config = _task(db, company, lookups=[copy.deepcopy(OLD_UOM_LOOKUP)])
    update_tenant(db, company.tenant_id, "0.25.0")
    db.commit()
    assert _uom_fields(_source(db, config.id)) == OLD_UOM_LOOKUP["fields"]


def _migration():
    path = VERSIONS_DIR / MIGRATION_FILE
    assert path.exists(), f"missing {MIGRATION_FILE}"
    spec = importlib.util.spec_from_file_location("m_reorder", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_revision_and_parent():
    module = _migration()
    assert module.revision == REVISION and len(module.revision) <= 32
    assert module.down_revision == PREVIOUS_REVISION


def test_migration_calls_the_backfill():
    source = (VERSIONS_DIR / MIGRATION_FILE).read_text()
    assert "backfill_product_reorder(" in source
    assert "commit" not in source.replace("does not commit", "")
