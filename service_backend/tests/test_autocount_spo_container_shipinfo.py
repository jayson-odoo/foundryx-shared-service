"""SPO container falls back to AutoCount ``PO.ShipInfo`` (lane SS-SPO-CONTAINER-SHIPINFO).

Some SPOs carry no ``PO.Ref`` but hold the container number in the header
``PO.ShipInfo`` (an SPO from June 2026 in the Mocha book: Ref NULL, ShipInfo
``CSNU7568570``). The SPO preset only selected ``h.Ref``, so those SPOs reach
the CRM with no ``container_number``.

Contract (red tests written before the fix):

1. The SPO header query's ``Ref`` column becomes: ``h.Ref`` when it is not
   blank (byte-identical to today, so no other SPO's row hash moves), else the
   first container-shaped token (ISO 6346: 3 letters + U/J/Z + 7 digits, not
   inside a longer code) found in ``h.ShipInfo``, uppercased, else ``h.Ref``.
   Free text such as "BY COURIER" never becomes a container. The column keeps
   its name, so the existing ``Ref -> container_number`` row, the task's
   ``result_columns`` and the compared-column set are unchanged: only an SPO
   whose container actually changes gets a new row hash and re-stages.
2. The PO preset (a PO is not a container booking) stays exactly as it is.
3. The SQL only uses built-ins that exist below compatibility level 110
   (no TRY_*, FORMAT, IIF, TRIM, CONCAT_WS, STRING_*) and passes the SELECT
   guard.
4. Backfill (module Alembic 0061 + ``update_tenant`` < 0.33.0): an SPO task
   whose stored header query is byte-identical to the company's substitution
   of the previous SPO text (today's ``_PO_HEADER_QUERY``) is rewritten to the
   new text; ``result_columns`` and mapping rows are not touched; a customised
   query is left alone with one WARNING naming the task; PO tasks are never
   touched; idempotent and tenant-scopable. The older SPO backfills (0016
   container, 0018 line linkage) stay silent on a task already on the new
   text.
All values below are fake.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import pathlib
import re
from typing import Optional

import pytest

import modules.autocount as autocount_module
from app.models import DEFAULT_TENANT_ID
from app.models.connection import Connection
from app.secrets import encrypt_secret
from modules.autocount.canonical.documents import (
    ENTITY_PURCHASE_ORDER,
    ENTITY_SHIPPING_ORDER,
)
from modules.autocount.mapping import SCOPE_HEADER
from modules.autocount.models import (
    SOURCE_IMPL_SQL_DB,
    AcCompany,
    AcEntityConfig,
    AcFieldMapping,
)
from modules.autocount.presets import PO_PRESET, SPO_PRESET, _PO_HEADER_QUERY
from modules.autocount.sql_source.guard import assert_select_only

MODULE_ROOT = pathlib.Path(autocount_module.__file__).resolve().parent
VERSIONS_DIR = MODULE_ROOT / "alembic" / "versions"
HELPER_NAME = "backfill_shipping_order_container_shipinfo"
PREVIOUS_REVISION = "0060_autocount_gl_case_key"

# The SPO header text BEFORE this lane: the generic PO header query both
# presets shared. The real freeze is `backfill._PRE_SHIPINFO_SPO_HEADER_QUERY`,
# pinned equal to it by `test_frozen_shipinfo_texts_are_todays_preset`.
PRE_LANE_SPO_HEADER_QUERY = _PO_HEADER_QUERY


# ── 1 + 2: the preset ──────────────────────────────────────────────────────


def test_spo_header_query_differs_from_po_only_in_the_ref_column():
    assert "ShipInfo" in SPO_PRESET.header_query
    assert SPO_PRESET.header_query != _PO_HEADER_QUERY
    head, _, tail = _PO_HEADER_QUERY.partition("h.Ref AS Ref, ")
    assert SPO_PRESET.header_query.startswith(head)
    assert SPO_PRESET.header_query.endswith(tail)
    assert SPO_PRESET.header_query.count(" AS Ref, ") == 1
    # The column keeps its name: one Ref column, no extra ShipInfo column.
    assert " AS ShipInfo" not in SPO_PRESET.header_query


def test_po_preset_is_untouched():
    assert PO_PRESET.header_query == _PO_HEADER_QUERY
    assert "ShipInfo" not in PO_PRESET.header_query


def test_spo_preset_still_maps_ref_to_container_number():
    rows = [f for f in SPO_PRESET.header if f.canonical_field == "container_number"]
    assert len(rows) == 1 and rows[0].source_path == "Ref"
    assert not [f for f in SPO_PRESET.header if f.source_path == "ShipInfo"]


def test_spo_header_query_passes_the_select_guard():
    assert assert_select_only(SPO_PRESET.header_query.replace("{database}", "AED_X"))


@pytest.mark.parametrize(
    "banned", ["TRY_", "FORMAT(", "IIF(", " TRIM(", "(TRIM(", "CONCAT_WS", "STRING_", "TRANSLATE("],
)
def test_spo_header_query_uses_no_function_missing_below_compat_110(banned):
    assert banned not in SPO_PRESET.header_query.upper()


# A tiny emulator of exactly the T-SQL the preset emits for the Ref column:
# reads the LIKE pattern out of the preset text itself, so the behaviour
# below is pinned against the real string, not a second copy of it.


def _ref_expression() -> str:
    match = re.search(r"(CASE WHEN .*? END) AS Ref, ", SPO_PRESET.header_query)
    assert match, SPO_PRESET.header_query
    return match.group(1)


def _like_to_regex(pattern: str) -> "re.Pattern[str]":
    out = []
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "%":
            out.append(".*?")
        elif ch == "_":
            out.append(".")
        elif ch == "[":
            end = pattern.index("]", i)
            body = pattern[i + 1:end]
            out.append("[^" + body[1:] + "]" if body.startswith("^") else "[" + body + "]")
            i = end
        else:
            out.append(re.escape(ch))
        i += 1
    # AutoCount books run a case-insensitive collation.
    return re.compile("".join(out), re.S | re.I)


def _patindex(pattern: str, text: Optional[str]) -> Optional[int]:
    if text is None:
        return None
    body = pattern
    assert body.startswith("%") and body.endswith("%")
    match = _like_to_regex(body[1:-1]).search(text)
    return match.start() + 1 if match else 0


def _evaluate(ref: Optional[str], ship_info: Optional[str]) -> Optional[str]:
    expr = _ref_expression()
    patterns = set(re.findall(r"PATINDEX\('([^']*)'", expr))
    assert len(patterns) == 1, expr
    pattern = patterns.pop()
    # Structure the preset emits (pinned by the asserts below):
    #   CASE WHEN LTRIM(RTRIM(ISNULL(h.Ref, ''))) <> '' THEN h.Ref
    #        WHEN PATINDEX(p, ' ' + h.ShipInfo + ' ') > 0
    #        THEN UPPER(SUBSTRING(' ' + h.ShipInfo + ' ', PATINDEX(p, ' ' + h.ShipInfo + ' ') + 1, 11))
    #        ELSE h.Ref END
    assert expr.startswith("CASE WHEN LTRIM(RTRIM(ISNULL(h.Ref, ''))) <> '' THEN h.Ref WHEN PATINDEX(")
    assert "' ' + h.ShipInfo + ' '" in expr
    assert ") + 1, 11))" in expr and expr.endswith("ELSE h.Ref END")
    if (ref or "").strip() != "":
        return ref
    padded = None if ship_info is None else " " + ship_info + " "
    pos = _patindex(pattern, padded)
    if pos:
        return padded[pos:pos + 11].upper()
    return ref


@pytest.mark.parametrize(
    "ref, ship_info, expected",
    [
        # the owner's SPO: Ref NULL, ShipInfo holds the container
        (None, "CSNU7568570", "CSNU7568570"),
        ("", "CSNU7568570", "CSNU7568570"),
        ("   ", "18.06.26 CSNU7568570", "CSNU7568570"),
        (None, "F-SEGU5174658", "SEGU5174658"),
        (None, "csnu7568570 (mocha)", "CSNU7568570"),
        # Ref present: byte-identical to today, ShipInfo ignored
        ("CMAU4422230 (SORENTO)", "TGHU1111111", "CMAU4422230 (SORENTO)"),
        ("F-SEGU5174658", None, "F-SEGU5174658"),
        ("BY SEA", "TGHU1111111", "BY SEA"),
        # nothing container-shaped: stays as Ref was (blank never invented)
        (None, "01.12.26 BY COURIER", None),
        ("", "BY COURIER", ""),
        (None, None, None),
        (None, "", None),
        # not inside a longer code
        (None, "XCSNU7568570", None),
        (None, "CSNU75685701", None),
        (None, "CSNU756857", None),
        # 4th letter must be U, J or Z (ISO 6346 equipment category)
        (None, "CSNA7568570", None),
    ],
)
def test_ref_column_falls_back_to_a_container_in_ship_info(ref, ship_info, expected):
    assert _evaluate(ref, ship_info) == expected


# ── 4: backfill ────────────────────────────────────────────────────────────


def _backfill():
    from modules.autocount import backfill

    helper = getattr(backfill, HELPER_NAME, None)
    if helper is None:
        pytest.fail(f"modules.autocount.backfill has no `{HELPER_NAME}` helper yet")
    return helper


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


RESULT_COLUMNS = ["DocKey", "DocNo", "Cancelled", "DocDate", "LastModified", "Ref"]


def _task(db, company: AcCompany, entity_type: str, *, query: str) -> str:
    config = AcEntityConfig(
        tenant_id=company.tenant_id, company_id=company.id, entity_type=entity_type,
        source_impl=SOURCE_IMPL_SQL_DB,
    )
    config.source_config = {
        "connectionId": "conn-x",
        "query": query,
        "keyColumns": ["DocKey"],
        "watermarkColumn": "LastModified",
        "comparedColumns": [],
    }
    config.result_columns = list(RESULT_COLUMNS)
    db.add(config)
    db.commit()
    return config.id


def _mapping_count(db, company_id: str) -> int:
    return db.query(AcFieldMapping).filter(AcFieldMapping.company_id == company_id).count()


@pytest.fixture
def db(session_factory):
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


def test_backfill_rewrites_a_stock_spo_task_and_keeps_columns_and_rows(db):
    helper = _backfill()
    company = _company(db, database="AED_SPO_A")
    config_id = _task(
        db, company, ENTITY_SHIPPING_ORDER,
        query=PRE_LANE_SPO_HEADER_QUERY.replace("{database}", "AED_SPO_A"),
    )
    rows_before = _mapping_count(db, company.id)
    db.expire_all()

    assert helper(db, schema=None) == 1
    db.commit()
    db.expire_all()

    after = db.get(AcEntityConfig, config_id)
    assert after.source_config["query"] == SPO_PRESET.header_query.replace("{database}", "AED_SPO_A")
    assert list(after.result_columns) == RESULT_COLUMNS
    assert _mapping_count(db, company.id) == rows_before

    # idempotent: a second pass changes nothing and logs nothing
    assert helper(db, schema=None) == 0


def test_backfill_never_touches_a_purchase_order_task(db, caplog):
    helper = _backfill()
    company = _company(db, database="AED_PO_ONLY")
    stock = PRE_LANE_SPO_HEADER_QUERY.replace("{database}", "AED_PO_ONLY")
    config_id = _task(db, company, ENTITY_PURCHASE_ORDER, query=stock)
    db.expire_all()

    with caplog.at_level(logging.WARNING):
        assert helper(db, schema=None) == 0
    db.expire_all()

    assert db.get(AcEntityConfig, config_id).source_config["query"] == stock
    assert not [r for r in caplog.records if config_id in r.getMessage()]


def test_backfill_leaves_a_customised_query_alone_and_warns(db, caplog):
    helper = _backfill()
    company = _company(db, database="AED_SPO_C")
    custom = PRE_LANE_SPO_HEADER_QUERY.replace("{database}", "AED_SPO_C") + " WHERE h.DocNo LIKE 'SPO-%'"
    config_id = _task(db, company, ENTITY_SHIPPING_ORDER, query=custom)
    db.expire_all()

    with caplog.at_level(logging.WARNING):
        assert helper(db, schema=None) == 0
    db.expire_all()

    assert db.get(AcEntityConfig, config_id).source_config["query"] == custom
    warnings = [r for r in caplog.records if config_id in r.getMessage()]
    assert len(warnings) == 1, [r.getMessage() for r in caplog.records]
    assert "ShipInfo" in warnings[0].getMessage()


def test_backfill_ignores_a_sibling_companys_substitution(db):
    helper = _backfill()
    company = _company(db, database="AED_MINE")
    sibling = PRE_LANE_SPO_HEADER_QUERY.replace("{database}", "AED_OTHER")
    config_id = _task(db, company, ENTITY_SHIPPING_ORDER, query=sibling)
    db.expire_all()

    helper(db, schema=None)
    db.expire_all()

    assert db.get(AcEntityConfig, config_id).source_config["query"] == sibling


def test_backfill_scopes_to_one_tenant(db):
    helper = _backfill()
    mine = _company(db, database="AED_T1")
    other = _company(db, database="AED_T2", tenant_id="tenant-two")
    mine_id = _task(db, mine, ENTITY_SHIPPING_ORDER, query=PRE_LANE_SPO_HEADER_QUERY.replace("{database}", "AED_T1"))
    other_query = PRE_LANE_SPO_HEADER_QUERY.replace("{database}", "AED_T2")
    other_id = _task(db, other, ENTITY_SHIPPING_ORDER, query=other_query)
    db.expire_all()

    assert helper(db, schema=None, tenant_id=DEFAULT_TENANT_ID) == 1
    db.expire_all()

    assert "ShipInfo" in db.get(AcEntityConfig, mine_id).source_config["query"]
    assert db.get(AcEntityConfig, other_id).source_config["query"] == other_query


def test_older_spo_backfills_stay_silent_on_a_task_already_on_the_new_text(db, caplog):
    from modules.autocount.backfill import (
        backfill_document_line_linkage,
        backfill_shipping_order_container_number,
    )

    company = _company(db, database="AED_SPO_NEW")
    new_text = SPO_PRESET.header_query.replace("{database}", "AED_SPO_NEW")
    config_id = _task(db, company, ENTITY_SHIPPING_ORDER, query=new_text)
    # the line/fingerprint statements on today's stock text too
    config = db.get(AcEntityConfig, config_id)
    fresh = dict(config.source_config)
    fresh["lineQuery"] = SPO_PRESET.line_query.replace("{database}", "AED_SPO_NEW")
    fresh["fingerprintQuery"] = SPO_PRESET.fingerprint_query.replace("{database}", "AED_SPO_NEW")
    config.source_config = fresh
    db.commit()
    db.expire_all()

    with caplog.at_level(logging.WARNING):
        backfill_shipping_order_container_number(db, schema=None)
        backfill_document_line_linkage(db, schema=None)
    db.expire_all()

    assert db.get(AcEntityConfig, config_id).source_config["query"] == new_text
    noisy = [r.getMessage() for r in caplog.records if config_id in r.getMessage()]
    assert not noisy, noisy


def test_update_tenant_from_0_32_0_runs_the_backfill(db):
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, database="AED_UPD_SHIP")
    config_id = _task(
        db, company, ENTITY_SHIPPING_ORDER,
        query=PRE_LANE_SPO_HEADER_QUERY.replace("{database}", "AED_UPD_SHIP"),
    )
    db.expire_all()

    update_tenant(db, DEFAULT_TENANT_ID, "0.32.0")
    db.commit()
    db.expire_all()

    assert db.get(AcEntityConfig, config_id).source_config["query"] == (
        SPO_PRESET.header_query.replace("{database}", "AED_UPD_SHIP")
    )


def test_manifest_version_is_0_33_0_or_later():
    manifest = json.loads((MODULE_ROOT / "manifest.json").read_text())
    version = tuple(int(part) for part in manifest["version"].split("."))
    assert version >= (0, 33, 0), manifest["version"]


def test_revision_0061_chains_onto_0060_and_calls_the_helper():
    candidates = sorted(VERSIONS_DIR.glob("0061_*.py"))
    assert len(candidates) == 1, [p.name for p in candidates]
    text = candidates[0].read_text()
    revision = re.search(r'^revision[^=]*=\s*"([^"]+)"', text, re.M)
    assert revision and len(revision.group(1)) <= 32
    assert HELPER_NAME in text
    spec = importlib.util.spec_from_file_location("_ac_rev_0061", candidates[0])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.down_revision == PREVIOUS_REVISION


def test_frozen_shipinfo_texts_are_todays_preset():
    from modules.autocount import backfill

    assert backfill._PRE_SHIPINFO_SPO_HEADER_QUERY == _PO_HEADER_QUERY
    assert backfill._SHIPINFO_SPO_HEADER_QUERY == SPO_PRESET.header_query
