"""SALES-CN-AGENT-8DEC (shared-service half) - the GL feed names the debtor and the salesperson.

Plan: `documentation/plans/sprint-5/83-autocount-gl-feed-agent.md`; CRM contract 2.21
(`CONTRACT-gl-journal-lines-feed.md` revision 2). Each A/R credit note (`RC`) line carries
the debtor and the salesperson of the invoices the note was knocked off against (a note
knocked off against two salespeople splits into one line per salesperson, in proportion
to the knock-off amounts, exact to the cent); an A/R debit note (`RD`) line its own
`SalesAgent`; a journal line neither. The fields travel only to a CRM advertising 2.21.
RED tests, written before the implementation. All values are fake.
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

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from modules.autocount.canonical import documents as _documents
from modules.autocount.canonical.documents import (
    ENTITY_GL_JOURNAL_LINES,
    CanonicalGlJournalLine,
    CanonicalGlJournalLines,
)
from modules.autocount.mapping import SCOPE_LINE
from modules.autocount.models import AcEntityConfig, AcFieldMapping
from modules.autocount.presets import DOCUMENT_PRESETS
from modules.autocount.sinks_sorento import ContractVersion, SorentoSink

from tests.test_autocount_billing_feed import DB, _ok
from tests.test_autocount_gl_journal_lines import _gl_row
from tests.test_autocount_gl_journal_lines_notes_520 import _engine_with
from tests.test_autocount_gl_journal_lines_prefixes import _company, _config, db  # noqa: F401

GL = ENTITY_GL_JOURNAL_LINES
PRESET = DOCUMENT_PRESETS[GL]

OLD = ContractVersion(2, 20)
NEW = ContractVersion(2, 21)

# The stored texts a 0.35.0 task holds (0063), FROZEN (never read off the live preset).
_FROZEN_0063_HEADER_QUERY = "SELECT m.Period AS Period, m.DocDate AS DocDate, COALESCE(j.JeCount, 0) AS JeCount, COALESCE(j.JeAmount, 0) AS JeAmount, j.JeModified AS JeModified, COALESCE(j.JeModified, CAST('2000-01-01' AS datetime)) AS LastModified FROM (SELECT CONVERT(char(7), g.TransDate, 120) AS Period, CAST(CONCAT(CONVERT(char(7), g.TransDate, 120), '-01') AS date) AS DocDate FROM {database}.dbo.GLDTL AS g GROUP BY CONVERT(char(7), g.TransDate, 120)) AS m OUTER APPLY (SELECT COUNT(*) AS JeCount, SUM(COALESCE(g.HomeCR, 0) - COALESCE(g.HomeDR, 0)) AS JeAmount, MAX(COALESCE(h.LastModified, c.LastModified, d.LastModified)) AS JeModified FROM {database}.dbo.GLDTL AS g LEFT JOIN {database}.dbo.JE AS h ON g.SourceType = 'JE' AND h.DocKey = g.SourceKey LEFT JOIN {database}.dbo.ARCN AS c ON g.SourceType = 'RC' AND c.DocKey = g.SourceKey LEFT JOIN {database}.dbo.ARDN AS d ON g.SourceType = 'RD' AND d.DocKey = g.SourceKey WHERE g.SourceType IN ('JE', 'RC', 'RD') AND g.TransDate >= m.DocDate AND g.TransDate < DATEADD(month, 1, m.DocDate)) AS j"
_FROZEN_0063_LINE_QUERY = "SELECT CONCAT(g.SourceKey, ':', g.GLDtlKey) AS LineRef, COALESCE(h.DocNo, c.DocNo, d.DocNo) AS JournalNo, g.SourceType AS SourceType, g.TransDate AS TransDate, g.AccNo AS AccNo, COALESCE(NULLIF(LTRIM(RTRIM(g.Description)), ''), h.Description) AS Description, COALESCE(g.HomeCR, 0) - COALESCE(g.HomeDR, 0) AS Amount FROM {database}.dbo.GLDTL AS g LEFT JOIN {database}.dbo.JE AS h ON g.SourceType = 'JE' AND h.DocKey = g.SourceKey LEFT JOIN {database}.dbo.ARCN AS c ON g.SourceType = 'RC' AND c.DocKey = g.SourceKey LEFT JOIN {database}.dbo.ARDN AS d ON g.SourceType = 'RD' AND d.DocKey = g.SourceKey WHERE g.SourceType IN ('JE', 'RC', 'RD') AND g.TransDate >= CASE WHEN :doc_key IS NULL THEN NULL ELSE CAST(CONCAT(:doc_key, '-01') AS date) END AND g.TransDate < DATEADD(month, 1, CASE WHEN :doc_key IS NULL THEN NULL ELSE CAST(CONCAT(:doc_key, '-01') AS date) END) ORDER BY g.TransDate, g.SourceKey, g.GLDtlKey"
_FROZEN_0063_FINGERPRINT_QUERY = "SELECT m.Period AS DocKey, COALESCE(j.JeCount, 0) AS FpJeCount, COALESCE(j.JeAmount, 0) AS FpJeAmount, j.JeModified AS FpJeModified FROM (SELECT CONVERT(char(7), g.TransDate, 120) AS Period, CAST(CONCAT(CONVERT(char(7), g.TransDate, 120), '-01') AS date) AS DocDate FROM {database}.dbo.GLDTL AS g GROUP BY CONVERT(char(7), g.TransDate, 120)) AS m OUTER APPLY (SELECT COUNT(*) AS JeCount, SUM(COALESCE(g.HomeCR, 0) - COALESCE(g.HomeDR, 0)) AS JeAmount, MAX(COALESCE(h.LastModified, c.LastModified, d.LastModified)) AS JeModified FROM {database}.dbo.GLDTL AS g LEFT JOIN {database}.dbo.JE AS h ON g.SourceType = 'JE' AND h.DocKey = g.SourceKey LEFT JOIN {database}.dbo.ARCN AS c ON g.SourceType = 'RC' AND c.DocKey = g.SourceKey LEFT JOIN {database}.dbo.ARDN AS d ON g.SourceType = 'RD' AND d.DocKey = g.SourceKey WHERE g.SourceType IN ('JE', 'RC', 'RD') AND g.TransDate >= m.DocDate AND g.TransDate < DATEADD(month, 1, m.DocDate)) AS j WHERE m.DocDate >= :from_date"


def _row(ref: str, acc: str, amount: str, source_type: str = "RC", doc_no: str = "CN-1", *,
         debtor: Optional[str] = "D-001", agent: Optional[str] = None,
         ko: Optional[str] = None, total: Optional[str] = None) -> dict:
    """One row of the line query: one per (GL line, salesperson)."""
    return {
        "LineRef": ref, "JournalNo": doc_no, "SourceType": source_type,
        "TransDate": datetime(2026, 11, 5), "AccNo": acc, "Description": None,
        "Amount": Decimal(amount), "DebtorCode": debtor, "AgentCode": agent,
        "KoAmount": Decimal(ko) if ko is not None else None,
        "KoTotal": Decimal(total) if total is not None else None,
    }


def _lines(rows: List[dict], advertised=NEW) -> List[dict]:
    mapped = _engine_with().map_document(_gl_row(_lines=rows))
    assert mapped.ok, [e.message() for e in mapped.errors]
    return mapped.record.sink_payload(advertised_contract=advertised)["lines"]


def _refs_amounts(lines: List[dict]) -> List[tuple]:
    return [(ln["source_ref"], ln.get("agent_code"), Decimal(str(ln["amount"]))) for ln in lines]


# 1. the new fields and the gate constant

def test_the_line_model_and_the_gate_constants():
    for name in ("debtor_code", "agent_code", "ko_amount", "ko_total"):
        assert name in CanonicalGlJournalLine.model_fields, name
    assert getattr(_documents, "GL_JOURNAL_AGENT_MIN_CONTRACT", None) == (2, 21)
    gate = getattr(_documents, "advertises_gl_journal_agent", None)
    assert gate is not None
    assert gate(NEW) is True and gate(OLD) is False and gate(None) is False


def test_the_catalog_accepts_the_new_line_fields():
    from modules.autocount.mapping_catalog import SORENTO_LINE_FIELDS

    fields = {f.field for f in SORENTO_LINE_FIELDS[GL]}
    assert {"debtor_code", "agent_code", "ko_amount", "ko_total"} <= fields


# 2. AC-14 - one agent, and the split

def test_ac14_one_agent_is_one_line_with_the_ref_unchanged():
    lines = _lines([_row("7:1", "520-0000", "-100.00", agent="AG1", ko="40.00", total="40.00")])
    assert lines == [{
        "source_ref": f"{DB}:JE:7:1", "journal_no": "CN-1", "trans_date": "2026-11-05",
        "account_no": "520-0000", "description": None, "amount": -100,
        "debtor_code": "D-001", "agent_code": "AG1",
    }]


def test_ac14_two_agents_split_70_30_exact_with_numbered_refs():
    rows = [
        _row("7:1", "520-0000", "-100.00", agent="AG2", ko="30.00", total="100.00"),
        _row("7:1", "520-0000", "-100.00", agent="AG1", ko="70.00", total="100.00"),
    ]
    lines = _lines(rows)
    assert _refs_amounts(lines) == [
        (f"{DB}:JE:7:1:1", "AG1", Decimal("-70.00")),
        (f"{DB}:JE:7:1:2", "AG2", Decimal("-30.00")),
    ]
    assert all(ln["debtor_code"] == "D-001" and ln["account_no"] == "520-0000" for ln in lines)


def test_ac14_the_remainder_goes_to_the_largest_share_so_the_parts_sum_to_the_line():
    rows = [_row("7:1", "520-0000", "-10.00", agent=a, ko="1.00", total="3.00") for a in ("AG1", "AG2", "AG3")]
    amounts = [a for _r, _g, a in _refs_amounts(_lines(rows))]
    assert sum(amounts) == Decimal("-10.00")
    assert sorted(amounts) == [Decimal("-3.34"), Decimal("-3.33"), Decimal("-3.33")]
    assert amounts[0] == Decimal("-3.34")  # equal shares: the first agent takes the cent


def test_ac14_an_uneven_split_rounds_each_part_and_still_sums_exactly():
    rows = [
        _row("7:1", "520-0000", "-351.00", agent="AG1", ko="70.00", total="100.00"),
        _row("7:1", "520-0000", "-351.00", agent="AG2", ko="30.00", total="100.00"),
        _row("8:1", "520-0000", "0.73", "RD", "DN-1", debtor="D-009", agent="AG9"),
    ]
    got = _refs_amounts(_lines(rows))
    assert got[:2] == [(f"{DB}:JE:7:1:1", "AG1", Decimal("-245.70")), (f"{DB}:JE:7:1:2", "AG2", Decimal("-105.30"))]
    assert got[2] == (f"{DB}:JE:8:1", "AG9", Decimal("0.73"))


def test_ac14_every_gl_line_of_the_note_splits_on_its_own_and_other_lines_keep_their_refs():
    rows = [
        _row("7:1", "520-0000", "-33.33", agent="AG1", ko="1.00", total="3.00"),
        _row("7:1", "520-0000", "-33.33", agent="AG2", ko="2.00", total="3.00"),
        _row("7:2", "520-0000", "-1.00", agent="AG1", ko="1.00", total="3.00"),
        _row("7:2", "520-0000", "-1.00", agent="AG2", ko="2.00", total="3.00"),
        _row("9:1", "500-0000", "-5.00", "JE", "JV-1", debtor=None),
    ]
    lines = _lines(rows)
    by_ref = {ln["source_ref"]: Decimal(str(ln["amount"])) for ln in lines}
    assert by_ref[f"{DB}:JE:7:1:1"] + by_ref[f"{DB}:JE:7:1:2"] == Decimal("-33.33")
    assert by_ref[f"{DB}:JE:7:2:1"] + by_ref[f"{DB}:JE:7:2:2"] == Decimal("-1.00")
    assert by_ref[f"{DB}:JE:9:1"] == Decimal("-5.00")
    assert by_ref[f"{DB}:JE:7:1:2"] == Decimal("-22.22") and by_ref[f"{DB}:JE:7:1:1"] == Decimal("-11.11")


def test_ac14_a_split_with_no_knock_off_total_is_a_named_error_for_the_month():
    rows = [
        _row("7:1", "520-0000", "-100.00", agent="AG1", ko="70.00", total="0.00"),
        _row("7:1", "520-0000", "-100.00", agent="AG2", ko="30.00", total="0.00"),
    ]
    mapped = _engine_with().map_document(_gl_row(_lines=rows))
    assert not mapped.ok
    assert "knock" in " ".join(e.message() for e in mapped.errors).lower()


# 3. AC-15 - unapplied, debit note, journal

def test_ac15_an_unapplied_note_line_carries_the_agent_the_query_gave_it():
    [line] = _lines([_row("7:1", "520-0000", "-12.50", agent="DEBTAG")])
    assert line["agent_code"] == "DEBTAG" and line["debtor_code"] == "D-001"
    assert line["source_ref"] == f"{DB}:JE:7:1"


def test_ac15_a_debit_note_line_carries_its_own_agent_and_debtor():
    [line] = _lines([_row("8:1", "520-0000", "0.73", "RD", "DN-1", debtor="D-009", agent="AG9")])
    assert (line["agent_code"], line["debtor_code"]) == ("AG9", "D-009")


def test_ac15_a_journal_line_carries_neither_key_even_at_2_21():
    [line] = _lines([_row("1:1", "500-0000", "-300.00", "JE", "JV-1", debtor=None)])
    assert "agent_code" not in line and "debtor_code" not in line


def test_ac15_a_blank_agent_or_debtor_is_left_off_the_line():
    [line] = _lines([_row("7:1", "520-0000", "-1.00", debtor="  ", agent="  ")])
    assert "agent_code" not in line and "debtor_code" not in line


def test_ac15_the_line_query_resolves_the_agent_by_the_owner_rules():
    q = PRESET.line_query
    assert "dbo.ARCNKnockOff" in q and "k.KnockOffDocType IN ('RI', 'RD')" in q
    assert "dbo.ARInvoice" in q and "dbo.IV " in q and "dbo.CS " in q and "dbo.Debtor" in q
    assert "WHEN 'IV' THEN iv.SalesAgent" in q and "WHEN 'CS' THEN cs.SalesAgent" in q
    assert "ELSE ri.SalesAgent" in q and "rd.SalesAgent" in q
    assert "d.SalesAgent" in q and "db.SalesAgent" in q
    assert "NULLIF(LTRIM(RTRIM(" in q
    for column in ("AS DebtorCode", "AS AgentCode", "AS KoAmount", "AS KoTotal"):
        assert column in q


def test_ac15_the_preset_maps_the_four_columns_as_optional_line_rows():
    got = {f.canonical_field: (f.source_path, f.transform, f.required) for f in PRESET.line}
    assert got["debtor_code"] == ("DebtorCode", "string", False)
    assert got["agent_code"] == ("AgentCode", "string", False)
    assert got["ko_amount"] == ("KoAmount", "decimal", False)
    assert got["ko_total"] == ("KoTotal", "decimal", False)


def test_the_queries_stay_read_only_and_carry_no_newer_functions():
    from modules.autocount.sql_source.guard import assert_select_only

    for query in (PRESET.header_query, PRESET.line_query, PRESET.fingerprint_query):
        assert_select_only(query.replace("{database}", "FAKE_DB"))
        assert not re.search(r"\bTRY_|\bFORMAT\(|\bIIF\(|\bSTRING_AGG\(", query, re.I)
        assert "500" not in query and "510" not in query and "520" not in query


# 4. AC-16 - the fingerprint sees a new knock-off

def test_ac16_the_fingerprint_also_covers_the_months_credit_note_knock_offs():
    q = PRESET.fingerprint_query
    assert "dbo.ARCNKnockOff" in q
    for column in ("AS FpKoCount", "AS FpKoAmount", "AS FpKoKeys"):
        assert column in q
    assert q.index("AS DocKey") < q.index("AS FpKoCount")
    assert "WHERE m.DocDate >= :from_date" in q


def test_ac16_the_fingerprint_is_still_a_single_keyed_select_the_engine_can_read():
    q = PRESET.fingerprint_query
    assert q.startswith("SELECT m.Period AS DocKey")
    assert q.count("AS DocKey") == 1


# 5. AC-17 - sent only at 2.21

@pytest.mark.parametrize("advertised", [None, OLD, 2.2, ContractVersion(2, 6)])
def test_ac17_below_2_21_the_wire_is_the_old_one_with_the_split_folded_back(advertised):
    rows = [
        _row("7:1", "520-0000", "-100.00", agent="AG1", ko="70.00", total="100.00"),
        _row("7:1", "520-0000", "-100.00", agent="AG2", ko="30.00", total="100.00"),
        _row("8:1", "520-0000", "0.73", "RD", "DN-1", debtor="D-009", agent="AG9"),
    ]
    lines = _lines(rows, advertised=advertised)
    assert [ln["source_ref"] for ln in lines] == [f"{DB}:JE:7:1", f"{DB}:JE:8:1"]
    assert [Decimal(str(ln["amount"])) for ln in lines] == [Decimal("-100.00"), Decimal("0.73")]
    for line in lines:
        assert set(line) == {"source_ref", "journal_no", "trans_date", "account_no", "description", "amount"}


def test_ac17_a_bare_payload_is_the_old_wire():
    mapped = _engine_with().map_document(_gl_row(_lines=[_row("7:1", "520-0000", "-1.00", agent="AG1")]))
    [line] = mapped.record.sink_payload()["lines"]
    assert "agent_code" not in line and "debtor_code" not in line


def test_ac17_internal_fields_are_never_on_the_wire():
    rows = [
        _row("7:1", "520-0000", "-100.00", agent="AG1", ko="70.00", total="100.00"),
        _row("7:1", "520-0000", "-100.00", agent="AG2", ko="30.00", total="100.00"),
    ]
    for line in _lines(rows):
        assert not {"ko_amount", "ko_total", "source_type", "agent_parts"} & set(line)


def test_the_staged_record_round_trips_the_split():
    rows = [
        _row("7:1", "520-0000", "-100.00", agent="AG1", ko="70.00", total="100.00"),
        _row("7:1", "520-0000", "-100.00", agent="AG2", ko="30.00", total="100.00"),
    ]
    record = _engine_with().map_document(_gl_row(_lines=rows)).record
    again = CanonicalGlJournalLines.model_validate_json(record.model_dump_json())
    for adv in (None, NEW):
        assert again.sink_payload(advertised_contract=adv) == record.sink_payload(advertised_contract=adv)


@pytest.mark.parametrize("advertised,expected", [(None, False), (OLD, False), (NEW, True)])
def test_ac17_the_sorento_sink_sends_the_fields_on_the_advertised_contract(advertised, expected):
    requests: List[httpx.Request] = []

    def handle(request):
        requests.append(request)
        return _ok(request)

    record = _engine_with().map_document(_gl_row(_lines=[
        _row("7:1", "520-0000", "-100.00", agent="AG1", ko="70.00", total="100.00"),
        _row("7:1", "520-0000", "-100.00", agent="AG2", ko="30.00", total="100.00"),
    ])).record
    sink = SorentoSink(base_url="http://x", api_key="k", entity_type=GL, company_code="ABC",
                       contract_version=2, transport=httpx.MockTransport(handle))
    sink.advertised_contract_version = advertised
    [result] = sink.write_batch([record], request_id="t")
    assert result.delivered is True
    sent = json.loads(requests[0].content)["records"][0]["lines"]
    assert ("agent_code" in sent[0]) is expected
    assert len(sent) == (2 if expected else 1)


# 6. backfill (module 0.37.0 / Alembic 0066)

def _stock(text: str, company) -> str:
    return text.replace("{database}", company.database_name)


def _old(company) -> dict:
    return {
        "query": _stock(_FROZEN_0063_HEADER_QUERY, company),
        "lineQuery": _stock(_FROZEN_0063_LINE_QUERY, company),
        "fingerprintQuery": _stock(_FROZEN_0063_FINGERPRINT_QUERY, company),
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


def _rows_of(db, company_id, field: str) -> List[AcFieldMapping]:  # noqa: F811
    return db.query(AcFieldMapping).filter(
        AcFieldMapping.company_id == company_id, AcFieldMapping.entity_type == GL,
        AcFieldMapping.scope == SCOPE_LINE, AcFieldMapping.canonical_field == field,
    ).all()


def _run(db, **kwargs) -> int:  # noqa: F811
    from modules.autocount.backfill import backfill_gl_journal_agents

    touched = backfill_gl_journal_agents(db, schema=None, **kwargs)
    db.commit()
    db.expire_all()
    return touched


def test_the_frozen_texts_match_this_file():
    from modules.autocount import backfill

    assert backfill._PRE_AGENT_GL_HEADER_QUERY == _FROZEN_0063_HEADER_QUERY
    assert backfill._PRE_AGENT_GL_LINE_QUERY == _FROZEN_0063_LINE_QUERY
    assert backfill._PRE_AGENT_GL_FINGERPRINT_QUERY == _FROZEN_0063_FINGERPRINT_QUERY


def test_the_new_queries_differ_from_the_frozen_ones():
    assert PRESET.line_query != _FROZEN_0063_LINE_QUERY
    assert PRESET.fingerprint_query != _FROZEN_0063_FINGERPRINT_QUERY


def test_a_stock_task_moves_onto_the_new_preset_and_gets_the_four_rows(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLA_STOCK")
    config_id = _cfg(db, company)
    assert _run(db) >= 1
    after = _stored(db, config_id)
    for key, text in _new(company).items():
        assert after[key] == text, key
    assert after["connectionId"] == "conn-x"
    for field, path, transform in (("debtor_code", "DebtorCode", "string"), ("agent_code", "AgentCode", "string"),
                                   ("ko_amount", "KoAmount", "decimal"), ("ko_total", "KoTotal", "decimal")):
        [row] = _rows_of(db, company.id, field)
        assert (row.source_path, row.transform, row.is_enabled, row.is_required) == (path, transform, True, False)


def test_a_second_run_changes_nothing(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLA_IDEM")
    _cfg(db, company)
    assert _run(db) >= 1
    assert _run(db) == 0
    for field in ("debtor_code", "agent_code", "ko_amount", "ko_total"):
        assert len(_rows_of(db, company.id, field)) == 1


def test_a_customised_task_keeps_its_queries_with_one_warning_and_gets_the_rows(db, caplog):  # noqa: F811
    company = _company(db, "FAKE_DB_GLA_CUSTOM")
    custom = _old(company)["lineQuery"] + " /* mine */"
    config_id = _cfg(db, company, lineQuery=custom)
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        assert _run(db) == 4
    after = _stored(db, config_id)
    assert after["lineQuery"] == custom
    assert after["query"] == _old(company)["query"]
    assert len(_rows_of(db, company.id, "agent_code")) == 1
    warnings = [r for r in caplog.records if config_id in r.getMessage() and r.levelno == logging.WARNING]
    assert len(warnings) == 1


def test_an_operator_row_is_never_duplicated(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLA_OWN")
    _cfg(db, company)
    db.add(AcFieldMapping(
        id=str(uuid.uuid4()), tenant_id=DEFAULT_TENANT_ID, company_id=company.id,
        entity_type=GL, scope=SCOPE_LINE, source_path="MyAgent", canonical_field="agent_code",
        transform="string", is_required=False, is_enabled=True, sort_order=9,
    ))
    db.commit()
    _run(db)
    [row] = _rows_of(db, company.id, "agent_code")
    assert row.source_path == "MyAgent"


def test_other_entities_are_never_touched(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLA_OTHER")
    config_id = _config(db, company, entity_type="invoice", line_query="SELECT 1")
    assert _run(db) == 0
    assert _stored(db, config_id)["lineQuery"] == "SELECT 1"


def test_the_pass_scopes_to_one_tenant(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLA_SCOPE")
    config_id = _cfg(db, company)
    assert _run(db, tenant_id="some-other-tenant") == 0
    assert "KoTotal" not in _stored(db, config_id)["lineQuery"]
    assert _run(db, tenant_id=DEFAULT_TENANT_ID) >= 1
    assert "KoTotal" in _stored(db, config_id)["lineQuery"]


def test_the_pass_does_not_commit(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLA_NOCOMMIT")
    config_id = _cfg(db, company)
    from modules.autocount.backfill import backfill_gl_journal_agents

    backfill_gl_journal_agents(db, schema=None)
    db.rollback()
    assert _stored(db, config_id)["lineQuery"] == _old(company)["lineQuery"]


@pytest.mark.parametrize("from_version,rewritten", [("0.34.0", True), ("0.35.0", True), ("0.36.0", True), ("0.37.0", False)])
def test_update_tenant_runs_the_pass_below_0_37_only(db, from_version, rewritten):  # noqa: F811
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, f"FAKE_DB_GLA_UPD_{from_version.replace('.', '')}")
    config_id = _cfg(db, company)
    update_tenant(db, DEFAULT_TENANT_ID, from_version)
    db.commit()
    db.expire_all()
    assert ("KoTotal" in _stored(db, config_id)["lineQuery"]) is rewritten


def test_module_migration_0066_runs_the_pass():
    versions = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "alembic" / "versions"
    [path] = list(versions.glob("0066_*.py"))
    text = path.read_text()
    revision = re.search(r'^revision: str = "([^"]+)"', text, re.M).group(1)
    assert revision == path.stem and len(revision) <= 32
    assert re.search(r'^down_revision[^=]*= "0065_autocount_till_order"', text, re.M)
    assert "backfill_gl_journal_agents" in text


def test_the_manifest_and_user_agent_are_at_least_0_37_0():
    root = Path(__file__).resolve().parents[1] / "modules" / "autocount"
    version = json.loads((root / "manifest.json").read_text())["version"]
    assert tuple(int(p) for p in version.split(".")) >= (0, 37, 0)
    assert f"Foundryx-AutoCount-ESB/{version}" in (root / "http_source" / "client.py").read_text()


# 7. review round

def _je(ref: str, amount: str = "-1.00", acc: str = "500-0000") -> dict:
    return _row(ref, acc, amount, "JE", "JV-1", debtor=None)


def _split(ref: str = "7:1") -> List[dict]:
    return [
        _row(ref, "520-0000", "-100.00", agent="AG1", ko="70.00", total="100.00"),
        _row(ref, "520-0000", "-100.00", agent="AG2", ko="30.00", total="100.00"),
    ]


def test_review_the_raw_ceiling_counts_rows_before_the_fold():
    raw = _documents.GL_JOURNAL_MAX_RAW_LINES
    rows = [_je(f"j{i}:1") for i in range(raw - 1)] + _split()
    assert len(rows) == raw + 1
    mapped = _engine_with().map_document(_gl_row(_lines=rows))
    assert not mapped.ok
    assert "can be read before" in " ".join(e.message() for e in mapped.errors)


def test_review_the_crm_line_cap_counts_wire_lines_of_a_split():
    cap = _documents.GL_JOURNAL_MAX_LINES
    rows = [_je(f"j{i}:1") for i in range(cap - 1)] + _split()
    mapped = _engine_with().map_document(_gl_row(_lines=rows))
    assert not mapped.ok
    ok = _engine_with().map_document(_gl_row(_lines=[_je(f"j{i}:1") for i in range(cap - 2)] + _split()))
    assert ok.ok, [e.message() for e in ok.errors]


def test_review_rows_that_differ_beyond_the_agent_are_not_folded():
    rows = [_je("7:1", "-100.00"), _je("7:1", "-999.00")]
    mapped = _engine_with().map_document(_gl_row(_lines=rows))
    assert not mapped.ok
    assert "duplicate line source_ref" in " ".join(e.message() for e in mapped.errors)


def test_review_over_long_codes_are_left_off_and_the_month_maps():
    [line] = _lines([_row("7:1", "520-0000", "-1.00", debtor="D" * 65, agent="A" * 101)])
    assert "debtor_code" not in line and "agent_code" not in line
    [line] = _lines([_row("7:1", "520-0000", "-1.00", debtor="D" * 64, agent="A" * 100)])
    assert len(line["debtor_code"]) == 64 and len(line["agent_code"]) == 100


def test_review_half_cents_round_away_from_zero():
    rows = [_row("7:1", "520-0000", "-0.05", agent=a, ko="1.00", total="2.00") for a in ("AG1", "AG2")]
    amounts = [a for _r, _g, a in _refs_amounts(_lines(rows))]
    # each half is -0.025 -> -0.03 (half up, away from zero); the extra cent comes off the first (tied largest) share
    assert amounts == [Decimal("-0.02"), Decimal("-0.03")]
    assert sum(amounts) == Decimal("-0.05")


def test_review_the_sink_gate_constant_is_pinned_to_the_documents_one():
    from modules.autocount.sinks_sorento import GL_JOURNAL_AGENT_CONTRACT_VERSION

    assert GL_JOURNAL_AGENT_CONTRACT_VERSION == ContractVersion(*_documents.GL_JOURNAL_AGENT_MIN_CONTRACT)
