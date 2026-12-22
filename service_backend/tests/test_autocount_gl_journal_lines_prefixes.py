"""SS-GL-JOURNALS-FEED part B - the sales / return account prefixes are a mapping row.

Plan: `documentation/plans/sprint-5/81-autocount-gl-journal-lines-feed-b.md`.
The row `account_prefixes` (default `"500,510"`) on the `gl_journal_lines` task
decides which lines the record keeps; the queries carry no account text. RED
tests, written before the implementation. All values are fake.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, List, Optional

import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.connection import Connection
from app.secrets import encrypt_secret
from modules.autocount.canonical import documents as _documents
from modules.autocount.canonical.documents import (
    ENTITY_GL_JOURNAL_LINES,
    GL_JOURNAL_MAX_LINES,
    CanonicalGlJournalLines,
)
from modules.autocount.mapping import (
    SCOPE_HEADER,
    SCOPE_LINE,
    MappingEngine,
    MappingRow,
    flat_profile,
)
from modules.autocount.mapping_catalog import accepted_field_names
from modules.autocount.models import SOURCE_IMPL_SQL_DB, AcCompany, AcEntityConfig, AcFieldMapping
from modules.autocount.presets import DOCUMENT_PRESETS
from modules.autocount.sql_source.errors import SqlDocumentCapExceeded
from modules.autocount.sql_source.source import SqlDbSource

from tests.test_autocount_billing_feed import BOOK, DB
from tests.test_autocount_gl_journal_lines import _gl_row
from tests.test_autocount_gl_journal_lines_cap import _Conn, _Result, _lines, _source

# Read by attribute so a missing constant fails its own test, not the whole file.
GL_JOURNAL_DEFAULT_ACCOUNT_PREFIXES = getattr(_documents, "GL_JOURNAL_DEFAULT_ACCOUNT_PREFIXES", None)
GL_JOURNAL_MAX_RAW_LINES = getattr(_documents, "GL_JOURNAL_MAX_RAW_LINES", 50000)

GL = ENTITY_GL_JOURNAL_LINES
PRESET = DOCUMENT_PRESETS[GL]

# The part-A (module 0.29.0) stored texts, FROZEN (never read off the live preset).
_PART_A_HEADER_QUERY = "SELECT m.Period AS Period, m.DocDate AS DocDate, COALESCE(j.JeCount, 0) AS JeCount, COALESCE(j.JeAmount, 0) AS JeAmount, j.JeModified AS JeModified, COALESCE(j.JeModified, CAST('2000-01-01' AS datetime)) AS LastModified FROM (SELECT CONVERT(char(7), g.TransDate, 120) AS Period, CAST(CONCAT(CONVERT(char(7), g.TransDate, 120), '-01') AS date) AS DocDate FROM {database}.dbo.GLDTL AS g WHERE (g.AccNo LIKE '500%' OR g.AccNo LIKE '510%') GROUP BY CONVERT(char(7), g.TransDate, 120)) AS m OUTER APPLY (SELECT COUNT(*) AS JeCount, SUM(COALESCE(g.HomeCR, 0) - COALESCE(g.HomeDR, 0)) AS JeAmount, MAX(h.LastModified) AS JeModified FROM {database}.dbo.GLDTL AS g LEFT JOIN {database}.dbo.JE AS h ON h.DocKey = g.SourceKey WHERE g.SourceType = 'JE' AND (g.AccNo LIKE '500%' OR g.AccNo LIKE '510%') AND g.TransDate >= m.DocDate AND g.TransDate < DATEADD(month, 1, m.DocDate)) AS j"
_PART_A_LINE_QUERY = "SELECT CONCAT(g.SourceKey, ':', g.GLDtlKey) AS LineRef, h.DocNo AS JournalNo, g.TransDate AS TransDate, g.AccNo AS AccNo, COALESCE(NULLIF(LTRIM(RTRIM(g.Description)), ''), h.Description) AS Description, COALESCE(g.HomeCR, 0) - COALESCE(g.HomeDR, 0) AS Amount FROM {database}.dbo.GLDTL AS g LEFT JOIN {database}.dbo.JE AS h ON h.DocKey = g.SourceKey WHERE g.SourceType = 'JE' AND (g.AccNo LIKE '500%' OR g.AccNo LIKE '510%') AND g.TransDate >= CAST(CONCAT(:doc_key, '-01') AS date) AND g.TransDate < DATEADD(month, 1, CAST(CONCAT(:doc_key, '-01') AS date)) ORDER BY g.TransDate, g.SourceKey, g.GLDtlKey"
_PART_A_FINGERPRINT_QUERY = "SELECT m.Period AS DocKey, COALESCE(j.JeCount, 0) AS FpJeCount, COALESCE(j.JeAmount, 0) AS FpJeAmount, j.JeModified AS FpJeModified FROM (SELECT CONVERT(char(7), g.TransDate, 120) AS Period, CAST(CONCAT(CONVERT(char(7), g.TransDate, 120), '-01') AS date) AS DocDate FROM {database}.dbo.GLDTL AS g WHERE (g.AccNo LIKE '500%' OR g.AccNo LIKE '510%') GROUP BY CONVERT(char(7), g.TransDate, 120)) AS m OUTER APPLY (SELECT COUNT(*) AS JeCount, SUM(COALESCE(g.HomeCR, 0) - COALESCE(g.HomeDR, 0)) AS JeAmount, MAX(h.LastModified) AS JeModified FROM {database}.dbo.GLDTL AS g LEFT JOIN {database}.dbo.JE AS h ON h.DocKey = g.SourceKey WHERE g.SourceType = 'JE' AND (g.AccNo LIKE '500%' OR g.AccNo LIKE '510%') AND g.TransDate >= m.DocDate AND g.TransDate < DATEADD(month, 1, m.DocDate)) AS j WHERE m.DocDate >= :from_date"


def _line(ref: str, acc: str, amount: str, *, month: int = 11) -> dict:
    return {"LineRef": ref, "JournalNo": "JV-1", "TransDate": datetime(2026, month, 5),
            "AccNo": acc, "Description": None, "Amount": Decimal(amount), "SourceType": "JE"}


def _engine_with(prefixes: Optional[str], *, drop_row: bool = False) -> MappingEngine:
    """The preset's rows with the `account_prefixes` formula replaced (or the row dropped)."""
    rows: List[MappingRow] = []
    for scope, fields in ((SCOPE_HEADER, PRESET.header), (SCOPE_LINE, PRESET.line)):
        for spec in fields:
            formula = spec.formula
            if spec.canonical_field == "account_prefixes":
                if drop_row:
                    continue
                formula = prefixes
            rows.append(MappingRow(
                spec.source_path, spec.canonical_field, spec.transform, scope,
                is_required=spec.required, is_enabled=spec.enabled, formula=formula,
            ))
    return MappingEngine(
        rows, entity_type=GL, profile=flat_profile(GL, list(PRESET.key_columns)),
        database_name=DB, link_book=BOOK,
    )


def _accounts(mapped) -> List[str]:
    return [ln["account_no"] for ln in mapped.record.sink_payload()["lines"]]


# 1. default row

def test_the_default_prefixes_constants():
    # SS-GL-FEED-520 / crew ruling s1 (8 Dec) widened the default to 520.
    assert GL_JOURNAL_DEFAULT_ACCOUNT_PREFIXES == "500,510,520"
    assert GL_JOURNAL_MAX_RAW_LINES == 50000
    assert "account_prefixes" in CanonicalGlJournalLines.model_fields


def test_default_row_keeps_500_and_510_prefixed_lines_and_drops_the_rest():
    lines = [
        _line("1:1", "500-0000", "-100.00"), _line("2:1", "500-1000", "-50.00"),
        _line("3:1", "510-0000", "20.00"), _line("4:1", "400-0000", "-999.00"),
    ]
    mapped = _engine_with('"500,510"').map_document(_gl_row(_lines=lines))
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert _accounts(mapped) == ["500-0000", "500-1000", "510-0000"]


def test_account_prefixes_is_not_on_the_wire():
    mapped = _engine_with('"500,510"').map_document(_gl_row())
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert "account_prefixes" not in mapped.record.sink_payload()
    assert "account_prefixes" not in CanonicalGlJournalLines.SINK_FIELDS
    assert mapped.record.account_prefixes == "500,510"


def test_the_preset_row_alone_gives_the_default_behaviour():
    lines = [_line("1:1", "500-0000", "-1.00"), _line("2:1", "400-0000", "-2.00")]
    from tests.test_autocount_billing_feed import _engine

    mapped = _engine(GL).map_document(_gl_row(_lines=lines))
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert _accounts(mapped) == ["500-0000"]


# 2. net unchanged

def test_the_net_of_the_payload_equals_the_part_a_500_510_sum():
    lines = [
        _line("1:1", "500-0000", "-1000.00"), _line("2:1", "500-1000", "-250.25"),
        _line("3:1", "510-0000", "300.10"), _line("4:1", "510-0100", "5.00"),
        _line("5:1", "400-0000", "-77777.00"), _line("6:1", "120-0000", "42.00"),
        _line("7:1", "600-0000", "1.00"),
    ]
    part_a_sum = sum(
        ln["Amount"] for ln in lines if ln["AccNo"].startswith(("500", "510"))
    )
    mapped = _engine_with('"500,510"').map_document(_gl_row(_lines=lines))
    assert mapped.ok, [e.message() for e in mapped.errors]
    sent = sum(Decimal(str(ln["amount"])) for ln in mapped.record.sink_payload()["lines"])
    assert sent == part_a_sum == Decimal("-945.15")


# 3. edited / spacing / blank

def test_an_edited_row_500_drops_the_510_lines():
    lines = [_line("1:1", "500-0000", "-1.00"), _line("2:1", "510-0000", "2.00")]
    mapped = _engine_with('"500"').map_document(_gl_row(_lines=lines))
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert _accounts(mapped) == ["500-0000"]


def test_spaces_and_blank_parts_parse_like_the_default():
    lines = [_line("1:1", "500-0000", "-1.00"), _line("2:1", "510-0000", "2.00"),
             _line("3:1", "400-0000", "3.00")]
    spaced = _engine_with('" 500 , ,510 "').map_document(_gl_row(_lines=lines))
    default = _engine_with('"500,510"').map_document(_gl_row(_lines=lines))
    assert spaced.ok and default.ok
    assert _accounts(spaced) == _accounts(default) == ["500-0000", "510-0000"]


@pytest.mark.parametrize("formula", ['""', '"   "', '" , "'])
def test_a_blank_row_is_a_named_mapping_error(formula):
    mapped = _engine_with(formula).map_document(_gl_row())
    assert not mapped.ok
    assert any("prefix" in e.message().lower() for e in mapped.errors), [e.message() for e in mapped.errors]


def test_a_missing_row_is_a_named_mapping_error_never_send_everything():
    mapped = _engine_with(None, drop_row=True).map_document(_gl_row())
    assert not mapped.ok
    assert any("prefix" in e.message().lower() for e in mapped.errors), [e.message() for e in mapped.errors]


def test_the_catalog_accepts_account_prefixes_as_a_header_field():
    assert "account_prefixes" in accepted_field_names(GL)


def test_the_record_survives_the_staged_round_trip_with_the_prefixes():
    lines = [_line("1:1", "500-0000", "-1.00"), _line("2:1", "400-0000", "2.00")]
    record = _engine_with('"500"').map_document(_gl_row(_lines=lines)).record
    again = CanonicalGlJournalLines.model_validate_json(record.model_dump_json())
    assert again.sink_payload() == record.sink_payload()


# 4. cap counts kept lines

def test_5000_kept_plus_3000_dropped_maps_ok():
    lines = _lines(5000) + [
        {**ln, "LineRef": f"d{i}:1", "AccNo": "400-0000"} for i, ln in enumerate(_lines(3000))
    ]
    mapped = _engine_with('"500,510"').map_document(_gl_row(_lines=lines))
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert len(mapped.record.sink_payload()["lines"]) == GL_JOURNAL_MAX_LINES


def test_5001_kept_lines_are_refused_by_name():
    mapped = _engine_with('"500,510"').map_document(_gl_row(_lines=_lines(5001)))
    assert not mapped.ok
    assert any("5000" in e.message() and "lines" in e.message() for e in mapped.errors)


# 5. raw ceiling on the source read

def test_a_gl_month_is_read_bounded_at_the_raw_ceiling_plus_one():
    before = _Result.closed
    rows = _source(GL)._read_lines(_Conn(GL_JOURNAL_MAX_RAW_LINES + 500), "2026-11")
    assert len(rows) == GL_JOURNAL_MAX_RAW_LINES + 1
    assert _Result.closed == before + 1


def test_a_gl_month_between_the_old_cap_and_the_raw_ceiling_is_read_whole():
    rows = _source(GL)._read_lines(_Conn(GL_JOURNAL_MAX_LINES + 1000), "2026-11")
    assert len(rows) == GL_JOURNAL_MAX_LINES + 1000


def test_the_other_document_entities_still_raise_the_generic_cap():
    with pytest.raises(SqlDocumentCapExceeded):
        _source("invoice")._read_lines(_Conn(GL_JOURNAL_MAX_RAW_LINES + 10), "IV-1")


def test_raw_lines_over_the_ceiling_are_a_named_error_for_that_month():
    lines = _lines(GL_JOURNAL_MAX_RAW_LINES + 1)
    mapped = _engine_with('"500,510"').map_document(_gl_row(_lines=lines))
    assert not mapped.ok
    assert any(str(GL_JOURNAL_MAX_RAW_LINES) in e.message() for e in mapped.errors), [
        e.message() for e in mapped.errors
    ]


# 6. queries and preset shape

def _all_sql() -> List[str]:
    return [PRESET.header_query, PRESET.line_query, PRESET.fingerprint_query]


def test_the_queries_carry_no_account_text():
    for query in _all_sql():
        assert "500" not in query and "510" not in query
        assert "AccNo LIKE" not in query
        assert "{database}.dbo.GLDTL AS g" in query
        assert "g.SourceType = 'JE'" in query


def test_the_line_query_still_reads_the_month_window_and_every_je_line():
    line = PRESET.line_query
    assert ":doc_key" in line
    assert "g.TransDate >= " in line and "g.TransDate < DATEADD(month, 1, " in line
    assert "g.AccNo AS AccNo" in line


def test_the_queries_stay_read_only_and_pass_the_guard():
    from modules.autocount.sql_source.guard import assert_select_only

    for query in _all_sql():
        upper = query.upper()
        assert upper.lstrip().startswith("SELECT")
        for verb in ("INSERT ", "UPDATE ", "DELETE ", "MERGE ", "EXEC", "DROP ", "ALTER "):
            assert verb not in upper
        assert_select_only(query.replace("{database}", "FAKE_DB"))


def test_the_preset_has_exactly_one_enabled_account_prefixes_header_row():
    rows = [f for f in PRESET.header if f.canonical_field == "account_prefixes"]
    assert len(rows) == 1
    [row] = rows
    assert row.formula == '"500,510,520"'
    assert row.transform == "string" and row.required is True and row.enabled is True
    assert not [f for f in PRESET.line if f.canonical_field == "account_prefixes"]


# 7. backfill (module 0.30.0 / Alembic 0058)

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


def _stock(text: str, company: AcCompany) -> str:
    return text.replace("{database}", company.database_name)


def _config(db, company, *, query=None, line_query=None, fingerprint=None, entity_type=GL) -> str:
    config = AcEntityConfig(
        tenant_id=company.tenant_id, company_id=company.id, entity_type=entity_type,
        source_impl=SOURCE_IMPL_SQL_DB,
    )
    config.source_config = {
        "connectionId": "conn-x",
        "query": query if query is not None else _stock(_PART_A_HEADER_QUERY, company),
        "lineQuery": line_query if line_query is not None else _stock(_PART_A_LINE_QUERY, company),
        "fingerprintQuery": fingerprint if fingerprint is not None
        else _stock(_PART_A_FINGERPRINT_QUERY, company),
    }
    db.add(config)
    db.commit()
    return config.id


def _rows(db, company_id) -> List[AcFieldMapping]:
    return db.query(AcFieldMapping).filter(
        AcFieldMapping.company_id == company_id, AcFieldMapping.entity_type == GL,
        AcFieldMapping.scope == SCOPE_HEADER, AcFieldMapping.canonical_field == "account_prefixes",
    ).all()


def _run(db, **kwargs) -> int:
    from modules.autocount.backfill import backfill_gl_journal_account_prefixes

    touched = backfill_gl_journal_account_prefixes(db, schema=None, **kwargs)
    db.commit()
    db.expire_all()
    return touched


def _new(company: AcCompany) -> dict:
    return {
        "query": _stock(PRESET.header_query, company),
        "lineQuery": _stock(PRESET.line_query, company),
        "fingerprintQuery": _stock(PRESET.fingerprint_query, company),
    }


def test_the_frozen_part_a_texts_differ_from_the_new_preset():
    assert "AccNo LIKE" in _PART_A_HEADER_QUERY
    assert _PART_A_LINE_QUERY != PRESET.line_query
    assert _PART_A_HEADER_QUERY != PRESET.header_query
    assert _PART_A_FINGERPRINT_QUERY != PRESET.fingerprint_query


def test_a_stock_task_is_rewritten_and_gets_its_row(db):
    company = _company(db, "FAKE_DB_GLP_STOCK")
    config_id = _config(db, company)
    assert _run(db) >= 1
    after = db.get(AcEntityConfig, config_id).source_config
    expected = _new(company)
    for key, text in expected.items():
        assert after[key] == text, key
    assert after["connectionId"] == "conn-x"
    [row] = _rows(db, company.id)
    assert (row.formula, row.transform, row.is_enabled) == ('"500,510"', "string", True)


def test_a_second_run_changes_nothing(db):
    company = _company(db, "FAKE_DB_GLP_IDEM")
    _config(db, company)
    assert _run(db) >= 1
    assert _run(db) == 0
    assert len(_rows(db, company.id)) == 1


def test_a_customised_query_is_left_alone_with_one_warning(db, caplog):
    company = _company(db, "FAKE_DB_GLP_CUSTOM")
    custom = _stock(_PART_A_LINE_QUERY, company).replace("'JE'", "'JE' AND g.Foo = 1")
    config_id = _config(db, company, line_query=custom)
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        assert _run(db) == 1
    after = db.get(AcEntityConfig, config_id).source_config
    assert after["lineQuery"] == custom
    assert after["query"] == _stock(_PART_A_HEADER_QUERY, company)
    # F1: queries untouched, but the row is added (its own SQL still filters 500/510).
    [row] = _rows(db, company.id)
    assert (row.formula, row.transform, row.is_enabled) == ('"500,510"', "string", True)
    warnings = [r for r in caplog.records if config_id in r.getMessage() and r.levelno == logging.WARNING]
    assert len(warnings) == 1


def test_an_operator_row_is_never_duplicated(db):
    company = _company(db, "FAKE_DB_GLP_OWN")
    _config(db, company)
    db.add(AcFieldMapping(
        id=str(uuid.uuid4()), tenant_id=DEFAULT_TENANT_ID, company_id=company.id,
        entity_type=GL, scope=SCOPE_HEADER, source_path="Period",
        canonical_field="account_prefixes", transform="string", formula='"500"',
        is_required=True, is_enabled=True, sort_order=9,
    ))
    db.commit()
    _run(db)
    [row] = _rows(db, company.id)
    assert row.formula == '"500"'


def test_other_entities_are_never_touched(db):
    company = _company(db, "FAKE_DB_GLP_OTHER")
    config_id = _config(db, company, entity_type="invoice")
    assert _run(db) == 0
    assert db.get(AcEntityConfig, config_id).source_config["lineQuery"] == _stock(_PART_A_LINE_QUERY, company)


def test_the_pass_scopes_to_one_tenant(db):
    company = _company(db, "FAKE_DB_GLP_SCOPE")
    config_id = _config(db, company)
    assert _run(db, tenant_id="some-other-tenant") == 0
    assert "AccNo LIKE" in db.get(AcEntityConfig, config_id).source_config["lineQuery"]
    assert _run(db, tenant_id=DEFAULT_TENANT_ID) >= 1
    assert "AccNo LIKE" not in db.get(AcEntityConfig, config_id).source_config["lineQuery"]


@pytest.mark.parametrize("from_version,rewritten", [("0.28.0", True), ("0.29.0", True), ("0.30.0", False)])
def test_update_tenant_runs_the_pass_below_0_30_only(db, from_version, rewritten):
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, f"FAKE_DB_GLP_UPD_{from_version.replace('.', '')}")
    config_id = _config(db, company)
    update_tenant(db, DEFAULT_TENANT_ID, from_version)
    db.commit()
    db.expire_all()
    text = db.get(AcEntityConfig, config_id).source_config["lineQuery"]
    assert ("AccNo LIKE" not in text) is rewritten


def test_the_manifest_is_at_least_0_30_0():
    import json

    manifest = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "manifest.json"
    version = json.loads(manifest.read_text())["version"]
    assert tuple(int(p) for p in version.split(".")) >= (0, 30, 0)


def test_module_migration_0058_runs_the_pass():
    versions = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "alembic" / "versions"
    [path] = list(versions.glob("0058_*.py"))
    text = path.read_text()
    revision = re.search(r'^revision: str = "([^"]+)"', text, re.M).group(1)
    assert revision == "0058_autocount_gl_prefixes" and len(revision) <= 32
    assert re.search(r'^down_revision[^=]*= "0057_autocount_so_modified_by"', text, re.M)
    assert "backfill_gl_journal_account_prefixes" in text
    assert len(list(versions.glob("0058_*.py"))) == 1


def test_a_task_already_on_the_new_texts_without_a_row_gets_the_row(db):
    company = _company(db, "FAKE_DB_GLP_N5")
    new = _new(company)
    config_id = _config(db, company, query=new["query"], line_query=new["lineQuery"],
                        fingerprint=new["fingerprintQuery"])
    assert _run(db) >= 1
    assert len(_rows(db, company.id)) == 1
    assert db.get(AcEntityConfig, config_id).source_config["lineQuery"] == new["lineQuery"]
    assert _run(db) == 0


def test_the_months_list_has_no_source_type_or_account_filter():
    assert "SourceType" not in PRESET.header_query.split("OUTER APPLY")[0]
    months = PRESET.fingerprint_query.split("OUTER APPLY")[0]
    assert "SourceType" not in months and "WHERE" not in months and "GROUP BY" in months


def _staged(db, company, canonical, status="STAGED") -> str:
    from modules.autocount.models import AcStagedRecord

    row = AcStagedRecord(
        tenant_id=company.tenant_id, company_id=company.id, entity_type=GL, job_id="job-1",
        source_ref=f"{company.database_name}:JE:2026-11-{uuid.uuid4().hex[:4]}",
        canonical_json=canonical, status=status,
    )
    db.add(row)
    db.commit()
    return row.id


def test_staged_gl_rows_without_the_key_are_fixed_and_pushed_rows_are_not(db):
    from modules.autocount.models import AcStagedRecord

    company = _company(db, "FAKE_DB_GLP_STG")
    _config(db, company)
    base = {"entity_type": GL, "source_ref": "x:JE:2026-11", "period": "2026-11", "lines": []}
    staged_id = _staged(db, company, dict(base))
    has_key = _staged(db, company, {**base, "account_prefixes": "500"})
    pushed_id = _staged(db, company, dict(base), status="PUSHED")
    assert _run(db) >= 1
    got = {r.id: r for r in db.query(AcStagedRecord).all()}
    assert got[staged_id].canonical_json["account_prefixes"] == "500,510"
    assert got[has_key].canonical_json["account_prefixes"] == "500"
    assert "account_prefixes" not in got[pushed_id].canonical_json
    CanonicalGlJournalLines(**got[staged_id].canonical_json)
    assert _run(db) == 0
