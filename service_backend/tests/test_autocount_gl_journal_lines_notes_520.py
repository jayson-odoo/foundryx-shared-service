"""SS-GL-FEED-520 - the GL journal lines feed carries 520 Discount Allowed from A/R notes.

Plan: `documentation/plans/sprint-5/82-autocount-gl-feed-discount-allowed.md`.
AutoCount posts `520-0000 Discount Allowed` only on standalone A/R credit notes
(`GLDTL.SourceType = 'RC'`, `SourceKey` = `ARCN.DocKey`; debit notes `RD` /
`ARDN`). The feed now reads JE + RC + RD rows; JE lines keep the
`account_prefixes` row (500,510,520 since crew ruling s1, 8 Dec: AutoCount Net
Sales is the GL sum of 500+510+520 incl. journals), A/R note lines keep only the new
`note_account_prefixes` row (520), never their 500 / 510 rows (the Sales CN /
DN returns the CRM already counts). RED tests, written before the
implementation. All values are fake.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import List, Optional

import pytest

from app.models import DEFAULT_TENANT_ID
from modules.autocount.canonical import documents as _documents
from modules.autocount.canonical.documents import (
    ENTITY_GL_JOURNAL_LINES,
    CanonicalGlJournalLine,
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
from modules.autocount.models import AcEntityConfig, AcFieldMapping
from modules.autocount.presets import DOCUMENT_PRESETS

from tests.test_autocount_billing_feed import BOOK, DB
from tests.test_autocount_gl_journal_lines import _gl_row
from tests.test_autocount_gl_journal_lines_prefixes import _company, _config, db  # noqa: F401

GL = ENTITY_GL_JOURNAL_LINES
PRESET = DOCUMENT_PRESETS[GL]

# The stored texts a 0.32.0 task holds (0058 header + fingerprint, 0060 line),
# FROZEN (origin/main 0da3c83c, never read off the live preset).
_FROZEN_0060_HEADER_QUERY = "SELECT m.Period AS Period, m.DocDate AS DocDate, COALESCE(j.JeCount, 0) AS JeCount, COALESCE(j.JeAmount, 0) AS JeAmount, j.JeModified AS JeModified, COALESCE(j.JeModified, CAST('2000-01-01' AS datetime)) AS LastModified FROM (SELECT CONVERT(char(7), g.TransDate, 120) AS Period, CAST(CONCAT(CONVERT(char(7), g.TransDate, 120), '-01') AS date) AS DocDate FROM {database}.dbo.GLDTL AS g GROUP BY CONVERT(char(7), g.TransDate, 120)) AS m OUTER APPLY (SELECT COUNT(*) AS JeCount, SUM(COALESCE(g.HomeCR, 0) - COALESCE(g.HomeDR, 0)) AS JeAmount, MAX(h.LastModified) AS JeModified FROM {database}.dbo.GLDTL AS g LEFT JOIN {database}.dbo.JE AS h ON h.DocKey = g.SourceKey WHERE g.SourceType = 'JE' AND g.TransDate >= m.DocDate AND g.TransDate < DATEADD(month, 1, m.DocDate)) AS j"
_FROZEN_0060_LINE_QUERY = "SELECT CONCAT(g.SourceKey, ':', g.GLDtlKey) AS LineRef, h.DocNo AS JournalNo, g.TransDate AS TransDate, g.AccNo AS AccNo, COALESCE(NULLIF(LTRIM(RTRIM(g.Description)), ''), h.Description) AS Description, COALESCE(g.HomeCR, 0) - COALESCE(g.HomeDR, 0) AS Amount FROM {database}.dbo.GLDTL AS g LEFT JOIN {database}.dbo.JE AS h ON h.DocKey = g.SourceKey WHERE g.SourceType = 'JE' AND g.TransDate >= CASE WHEN :doc_key IS NULL THEN NULL ELSE CAST(CONCAT(:doc_key, '-01') AS date) END AND g.TransDate < DATEADD(month, 1, CASE WHEN :doc_key IS NULL THEN NULL ELSE CAST(CONCAT(:doc_key, '-01') AS date) END) ORDER BY g.TransDate, g.SourceKey, g.GLDtlKey"
_FROZEN_0060_FINGERPRINT_QUERY = "SELECT m.Period AS DocKey, COALESCE(j.JeCount, 0) AS FpJeCount, COALESCE(j.JeAmount, 0) AS FpJeAmount, j.JeModified AS FpJeModified FROM (SELECT CONVERT(char(7), g.TransDate, 120) AS Period, CAST(CONCAT(CONVERT(char(7), g.TransDate, 120), '-01') AS date) AS DocDate FROM {database}.dbo.GLDTL AS g GROUP BY CONVERT(char(7), g.TransDate, 120)) AS m OUTER APPLY (SELECT COUNT(*) AS JeCount, SUM(COALESCE(g.HomeCR, 0) - COALESCE(g.HomeDR, 0)) AS JeAmount, MAX(h.LastModified) AS JeModified FROM {database}.dbo.GLDTL AS g LEFT JOIN {database}.dbo.JE AS h ON h.DocKey = g.SourceKey WHERE g.SourceType = 'JE' AND g.TransDate >= m.DocDate AND g.TransDate < DATEADD(month, 1, m.DocDate)) AS j WHERE m.DocDate >= :from_date"


def _line(ref: str, acc: str, amount: str, source_type: Optional[str] = "JE", doc_no: str = "JV-1") -> dict:
    row = {"LineRef": ref, "JournalNo": doc_no, "TransDate": datetime(2026, 11, 5),
           "AccNo": acc, "Description": None, "Amount": Decimal(amount)}
    if source_type is not None:
        row["SourceType"] = source_type
    return row


def _engine_with(
    note_prefixes: Optional[str] = '"520"', *, drop_note_row: bool = False, drop_source_type_row: bool = False,
) -> MappingEngine:
    rows: List[MappingRow] = []
    for scope, fields in ((SCOPE_HEADER, PRESET.header), (SCOPE_LINE, PRESET.line)):
        for spec in fields:
            formula = spec.formula
            if spec.canonical_field == "source_type" and drop_source_type_row:
                continue
            if spec.canonical_field == "note_account_prefixes":
                if drop_note_row:
                    continue
                formula = note_prefixes
            rows.append(MappingRow(
                spec.source_path, spec.canonical_field, spec.transform, scope,
                is_required=spec.required, is_enabled=spec.enabled, formula=formula,
            ))
    return MappingEngine(
        rows, entity_type=GL, profile=flat_profile(GL, list(PRESET.key_columns)),
        database_name=DB, link_book=BOOK,
    )


def _sent(mapped) -> List[tuple]:
    return [(ln["account_no"], ln["journal_no"]) for ln in mapped.record.sink_payload()["lines"]]


# A fake month shaped like the live Nov book: JE on 500, a Sales-CN return
# posted through its A/R CN on 500 + 510 (already counted from the CN
# document), a standalone A/R CN on 520, a debit note on 520 and on 500, and the
# debtor control side of each note.
_MONTH = [
    _line("1:1", "500-0000", "-300.00", "JE", "JV-1"),
    _line("2:1", "500-0000", "-46.00", "RC", "CN-1"),
    _line("2:2", "510-0000", "-85.00", "RC", "CN-1"),
    _line("2:3", "300-A001", "131.00", "RC", "CN-1"),
    _line("3:1", "520-0000", "-351.00", "RC", "CN-2"),
    _line("3:2", "300-A002", "351.00", "RC", "CN-2"),
    _line("4:1", "520-0000", "0.73", "RD", "DN-1"),
    _line("5:1", "500-0000", "2.00", "RD", "DN-2"),
]


# 1. the record keeps JE on 500/510 and A/R notes on 520 only

def test_the_constants_and_fields():
    assert getattr(_documents, "GL_JOURNAL_DEFAULT_ACCOUNT_PREFIXES", None) == "500,510,520"
    assert getattr(_documents, "GL_JOURNAL_DEFAULT_NOTE_ACCOUNT_PREFIXES", None) == "520"
    assert getattr(_documents, "GL_JOURNAL_NOTE_SOURCE_TYPES", None) == ("RC", "RD")
    assert "note_account_prefixes" in CanonicalGlJournalLines.model_fields
    assert "source_type" in CanonicalGlJournalLine.model_fields


def test_a_month_keeps_je_sales_and_the_note_520_lines_only():
    mapped = _engine_with().map_document(_gl_row(_lines=list(_MONTH)))
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert _sent(mapped) == [("500-0000", "JV-1"), ("520-0000", "CN-2"), ("520-0000", "DN-1")]


def test_the_kept_amounts_are_the_autocount_net_of_je_plus_discount_allowed():
    mapped = _engine_with().map_document(_gl_row(_lines=list(_MONTH)))
    total = sum(Decimal(str(ln["amount"])) for ln in mapped.record.sink_payload()["lines"])
    assert total == Decimal("-300.00") + Decimal("-351.00") + Decimal("0.73")


def test_source_type_and_note_prefixes_are_not_on_the_wire():
    mapped = _engine_with().map_document(_gl_row(_lines=list(_MONTH)))
    payload = mapped.record.sink_payload()
    assert "note_account_prefixes" not in payload
    for line in payload["lines"]:
        assert set(line) == {"source_ref", "journal_no", "trans_date", "account_no", "description", "amount"}


def test_note_line_refs_keep_the_contract_shape():
    mapped = _engine_with().map_document(_gl_row(_lines=list(_MONTH)))
    refs = [ln["source_ref"] for ln in mapped.record.sink_payload()["lines"]]
    assert refs == [f"{DB}:JE:1:1", f"{DB}:JE:3:1", f"{DB}:JE:4:1"]


def test_a_hand_journal_on_520_is_kept_by_the_je_default():
    """Crew ruling s1 (8 Dec): AutoCount Net Sales sums 500+510+520 incl. JE."""
    lines = [_line("1:1", "520-0000", "-5.00", "JE"), _line("2:1", "400-0000", "-9.00", "JE")]
    mapped = _engine_with().map_document(_gl_row(_lines=lines))
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert _sent(mapped) == [("520-0000", "JV-1")]


def test_a_je_line_follows_the_je_row_not_the_note_row():
    """A JE line on 521 is dropped even when the note row would keep 521."""
    lines = [_line("1:1", "521-0000", "-5.00", "JE"), _line("2:1", "521-0000", "-1.00", "RC")]
    mapped = _engine_with('"520,521"').map_document(_gl_row(_lines=lines))
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert _sent(mapped) == [("521-0000", "JV-1")]
    assert [ln["source_ref"] for ln in mapped.record.sink_payload()["lines"]] == [f"{DB}:JE:2:1"]


def test_a_line_without_a_source_type_reads_as_je_only_on_a_pre_0_33_record():
    """Rows staged before the deploy: no note row, no source type."""
    lines = [_line("1:1", "500-0000", "-5.00", None), _line("2:1", "400-0000", "-1.00", None)]
    mapped = _engine_with(drop_note_row=True).map_document(_gl_row(_lines=lines))
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert _sent(mapped) == [("500-0000", "JV-1")]


def test_a_line_without_a_source_type_is_a_named_error_once_the_note_row_exists():
    """Review R1: a note's 500 / 510 row must never read as JE (double count)."""
    lines = [_line("1:1", "500-0000", "-5.00", None), _line("2:1", "510-0000", "-1.00", None)]
    mapped = _engine_with().map_document(_gl_row(_lines=lines))
    assert not mapped.ok
    assert any("source_type" in e.message() for e in mapped.errors), [e.message() for e in mapped.errors]


def test_a_disabled_source_type_row_is_a_named_error_never_a_double_count():
    mapped = _engine_with(drop_source_type_row=True).map_document(_gl_row(_lines=list(_MONTH)))
    assert not mapped.ok
    assert any("source_type" in e.message() for e in mapped.errors), [e.message() for e in mapped.errors]


def test_source_type_is_trimmed_and_case_folded():
    lines = [_line("1:1", "520-0000", "-1.00", " rc ")]
    mapped = _engine_with().map_document(_gl_row(_lines=lines))
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert _sent(mapped) == [("520-0000", "JV-1")]


@pytest.mark.parametrize("formula", ['""', '" , "'])
def test_a_note_line_with_a_blank_note_row_is_a_named_error(formula):
    mapped = _engine_with(formula).map_document(_gl_row(_lines=list(_MONTH)))
    assert not mapped.ok
    assert any("note_account_prefixes" in e.message() for e in mapped.errors), [e.message() for e in mapped.errors]


def test_a_note_line_with_no_note_row_is_a_named_error_never_dropped_silently():
    mapped = _engine_with(drop_note_row=True).map_document(_gl_row(_lines=list(_MONTH)))
    assert not mapped.ok
    assert any("note_account_prefixes" in e.message() for e in mapped.errors)


def test_a_je_only_month_maps_without_the_note_row():
    """Rows staged before the deploy carry no note row and no note lines."""
    mapped = _engine_with(drop_note_row=True).map_document(_gl_row())
    assert mapped.ok, [e.message() for e in mapped.errors]


def test_the_record_survives_the_staged_round_trip():
    record = _engine_with().map_document(_gl_row(_lines=list(_MONTH))).record
    again = CanonicalGlJournalLines.model_validate_json(record.model_dump_json())
    assert again.sink_payload() == record.sink_payload()


def test_the_catalog_accepts_the_new_fields():
    names = accepted_field_names(GL)
    assert "note_account_prefixes" in names


# 2. preset rows and queries

def test_the_preset_je_row_default_is_500_510_520():
    [row] = [f for f in PRESET.header if f.canonical_field == "account_prefixes"]
    assert row.formula == '"500,510,520"' and row.required and row.enabled


def test_the_preset_has_one_note_prefix_row_and_one_source_type_line_row():
    [row] = [f for f in PRESET.header if f.canonical_field == "note_account_prefixes"]
    assert row.formula == '"520"' and row.transform == "string" and row.enabled
    [line] = [f for f in PRESET.line if f.canonical_field == "source_type"]
    assert line.source_path == "SourceType" and line.transform == "string" and not line.required


def _all_sql() -> List[str]:
    return [PRESET.header_query, PRESET.line_query, PRESET.fingerprint_query]


def test_every_query_reads_je_and_the_ar_notes():
    for query in _all_sql():
        assert "g.SourceType IN ('JE', 'RC', 'RD')" in query
        assert "g.SourceType = 'JE'" not in query.replace("ON g.SourceType = 'JE'", "")
        assert "LEFT JOIN {database}.dbo.ARCN AS c ON g.SourceType = 'RC' AND c.DocKey = g.SourceKey" in query
        assert "LEFT JOIN {database}.dbo.ARDN AS d ON g.SourceType = 'RD' AND d.DocKey = g.SourceKey" in query
        assert "LEFT JOIN {database}.dbo.JE AS h ON g.SourceType = 'JE' AND h.DocKey = g.SourceKey" in query


def test_the_line_query_names_each_doc_and_its_source_type():
    line = PRESET.line_query
    assert "COALESCE(h.DocNo, c.DocNo, d.DocNo) AS JournalNo" in line
    assert "g.SourceType AS SourceType" in line
    assert "CONCAT(g.SourceKey, ':', g.GLDtlKey) AS LineRef" in line


def test_the_watermark_covers_the_note_headers():
    for query in (PRESET.header_query, PRESET.fingerprint_query):
        assert "MAX(COALESCE(h.LastModified, c.LastModified, d.LastModified)) AS JeModified" in query


def test_the_queries_carry_no_account_text_and_no_newer_functions():
    for query in _all_sql():
        assert "500" not in query and "510" not in query and "520" not in query
        assert not re.search(r"\bTRY_|\bFORMAT\(|\bIIF\(", query, re.I)


def test_the_queries_stay_read_only():
    from modules.autocount.sql_source.guard import assert_select_only

    for query in _all_sql():
        assert_select_only(query.replace("{database}", "FAKE_DB"))


# 3. backfill (module 0.34.0 / Alembic 0062)

def _stock(text: str, company) -> str:
    return text.replace("{database}", company.database_name)


def _old(company) -> dict:
    return {
        "query": _stock(_FROZEN_0060_HEADER_QUERY, company),
        "lineQuery": _stock(_FROZEN_0060_LINE_QUERY, company),
        "fingerprintQuery": _stock(_FROZEN_0060_FINGERPRINT_QUERY, company),
    }


def _new(company) -> dict:
    return {
        "query": _stock(PRESET.header_query, company),
        "lineQuery": _stock(PRESET.line_query, company),
        "fingerprintQuery": _stock(PRESET.fingerprint_query, company),
    }


def _cfg(db, company, **override) -> str:  # noqa: F811
    texts = {**_old(company), **override}
    return _config(db, company, query=texts["query"], line_query=texts["lineQuery"],
                   fingerprint=texts["fingerprintQuery"])


def _stored(db, config_id) -> dict:  # noqa: F811
    db.expire_all()
    return db.get(AcEntityConfig, config_id).source_config


def _rows(db, company_id, field: str, scope: str) -> List[AcFieldMapping]:  # noqa: F811
    return db.query(AcFieldMapping).filter(
        AcFieldMapping.company_id == company_id, AcFieldMapping.entity_type == GL,
        AcFieldMapping.scope == scope, AcFieldMapping.canonical_field == field,
    ).all()


def _run(db, **kwargs) -> int:  # noqa: F811
    from modules.autocount.backfill import backfill_gl_journal_ar_notes

    touched = backfill_gl_journal_ar_notes(db, schema=None, **kwargs)
    db.commit()
    db.expire_all()
    return touched


def test_the_backfill_frozen_texts_match_this_file():
    from modules.autocount import backfill

    assert backfill._PRE_AR_NOTES_GL_HEADER_QUERY == _FROZEN_0060_HEADER_QUERY
    assert backfill._PRE_AR_NOTES_GL_LINE_QUERY == _FROZEN_0060_LINE_QUERY
    assert backfill._PRE_AR_NOTES_GL_FINGERPRINT_QUERY == _FROZEN_0060_FINGERPRINT_QUERY


def test_a_stock_task_is_rewritten_and_gets_both_rows(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_STOCK")
    config_id = _cfg(db, company)
    assert _run(db) >= 1
    after = _stored(db, config_id)
    for key, text in _new(company).items():
        assert after[key] == text, key
    assert after["connectionId"] == "conn-x"
    [head] = _rows(db, company.id, "note_account_prefixes", SCOPE_HEADER)
    assert (head.source_path, head.formula, head.transform, head.is_enabled) == ("Period", '"520"', "string", True)
    [line] = _rows(db, company.id, "source_type", SCOPE_LINE)
    assert (line.source_path, line.transform, line.is_enabled, line.is_required) == (
        "SourceType", "string", True, False)
    [je] = _rows(db, company.id, "account_prefixes", SCOPE_HEADER)
    assert je.formula == '"500,510,520"'


def _je_row(db, company, formula: str) -> None:  # noqa: F811
    db.add(AcFieldMapping(
        id=str(uuid.uuid4()), tenant_id=DEFAULT_TENANT_ID, company_id=company.id,
        entity_type=GL, scope=SCOPE_HEADER, source_path="Period",
        canonical_field="account_prefixes", transform="string", formula=formula,
        is_required=True, is_enabled=True, sort_order=2,
    ))
    db.commit()


@pytest.mark.parametrize("stock", ['"500,510"', '" 500 , 510 "'])
def test_a_stock_je_row_is_widened_to_520(db, stock):  # noqa: F811
    company = _company(db, f"FAKE_DB_GLN_JE_{len(stock)}")
    _cfg(db, company)
    _je_row(db, company, stock)
    assert _run(db) >= 1
    [je] = _rows(db, company.id, "account_prefixes", SCOPE_HEADER)
    assert je.formula == '"500,510,520"'
    assert _run(db) == 0


def test_an_operator_edited_je_row_is_left_alone_with_one_warning(db, caplog):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_JE_OWN")
    config_id = _cfg(db, company)
    _je_row(db, company, '"500"')
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        _run(db)
    [je] = _rows(db, company.id, "account_prefixes", SCOPE_HEADER)
    assert je.formula == '"500"'
    warnings = [r for r in caplog.records if config_id in r.getMessage() and "520" in r.getMessage()]
    assert len(warnings) == 1


def test_a_je_row_that_already_has_520_is_left_alone(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_JE_HAS")
    _cfg(db, company)
    _je_row(db, company, '"500,510,520,530"')
    _run(db)
    [je] = _rows(db, company.id, "account_prefixes", SCOPE_HEADER)
    assert je.formula == '"500,510,520,530"'


def test_a_half_rewritten_task_is_finished(db):  # noqa: F811
    """A 0.31 task: the 0.32 line pass already wrote today's line query."""
    company = _company(db, "FAKE_DB_GLN_HALF")
    config_id = _cfg(db, company, lineQuery=_new(company)["lineQuery"])
    assert _run(db) >= 1
    assert _stored(db, config_id) == {**_new(company), "connectionId": "conn-x"}


def test_a_second_run_changes_nothing(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_IDEM")
    _cfg(db, company)
    assert _run(db) >= 1
    assert _run(db) == 0
    assert len(_rows(db, company.id, "account_prefixes", SCOPE_HEADER)) == 1
    assert len(_rows(db, company.id, "note_account_prefixes", SCOPE_HEADER)) == 1
    assert len(_rows(db, company.id, "source_type", SCOPE_LINE)) == 1


def test_a_customised_task_keeps_its_queries_with_one_warning_and_gets_the_rows(db, caplog):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_CUSTOM")
    custom = _old(company)["lineQuery"].replace("'JE' AND", "'JE' AND g.Foo = 1 AND")
    config_id = _cfg(db, company, lineQuery=custom)
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        assert _run(db) == 3
    after = _stored(db, config_id)
    assert after["lineQuery"] == custom
    assert after["query"] == _old(company)["query"]
    assert len(_rows(db, company.id, "note_account_prefixes", SCOPE_HEADER)) == 1
    assert len(_rows(db, company.id, "source_type", SCOPE_LINE)) == 1
    warnings = [r for r in caplog.records if config_id in r.getMessage() and r.levelno == logging.WARNING]
    assert len(warnings) == 1


def test_an_operator_row_is_never_duplicated(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_OWN")
    _cfg(db, company)
    db.add(AcFieldMapping(
        id=str(uuid.uuid4()), tenant_id=DEFAULT_TENANT_ID, company_id=company.id,
        entity_type=GL, scope=SCOPE_HEADER, source_path="Period",
        canonical_field="note_account_prefixes", transform="string", formula='"520,521"',
        is_required=False, is_enabled=True, sort_order=9,
    ))
    db.commit()
    _run(db)
    [row] = _rows(db, company.id, "note_account_prefixes", SCOPE_HEADER)
    assert row.formula == '"520,521"'


def test_other_entities_are_never_touched(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_OTHER")
    config_id = _config(db, company, entity_type="invoice", line_query="SELECT 1")
    assert _run(db) == 0
    assert _stored(db, config_id)["lineQuery"] == "SELECT 1"


def test_the_pass_scopes_to_one_tenant(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_SCOPE")
    config_id = _cfg(db, company)
    assert _run(db, tenant_id="some-other-tenant") == 0
    assert "'RC'" not in _stored(db, config_id)["lineQuery"]
    assert _run(db, tenant_id=DEFAULT_TENANT_ID) >= 1
    assert "'RC'" in _stored(db, config_id)["lineQuery"]


def test_the_pass_does_not_commit(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_NOCOMMIT")
    config_id = _cfg(db, company)
    from modules.autocount.backfill import backfill_gl_journal_ar_notes

    backfill_gl_journal_ar_notes(db, schema=None)
    db.rollback()
    assert _stored(db, config_id)["lineQuery"] == _old(company)["lineQuery"]


@pytest.mark.parametrize("from_version,rewritten", [("0.30.0", True), ("0.33.0", True), ("0.34.0", False)])
def test_update_tenant_runs_the_pass_below_0_34_only(db, from_version, rewritten):  # noqa: F811
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, f"FAKE_DB_GLN_UPD_{from_version.replace('.', '')}")
    config_id = _cfg(db, company)
    update_tenant(db, DEFAULT_TENANT_ID, from_version)
    db.commit()
    db.expire_all()
    stored = _stored(db, config_id)
    assert ("'RC'" in stored["lineQuery"]) is rewritten
    assert ("'RC'" in stored["query"]) is rewritten


def test_module_migration_0062_runs_the_pass():
    versions = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "alembic" / "versions"
    [path] = list(versions.glob("0062_*.py"))
    text = path.read_text()
    revision = re.search(r'^revision: str = "([^"]+)"', text, re.M).group(1)
    assert revision == path.stem and len(revision) <= 32
    assert re.search(r'^down_revision[^=]*= "0061_autocount_spo_shipinfo"', text, re.M)
    assert "backfill_gl_journal_ar_notes" in text


def test_the_manifest_is_at_least_0_34_0():
    manifest = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "manifest.json"
    version = json.loads(manifest.read_text())["version"]
    assert tuple(int(p) for p in version.split(".")) >= (0, 34, 0)
