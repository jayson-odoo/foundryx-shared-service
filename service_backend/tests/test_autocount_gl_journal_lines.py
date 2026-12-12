"""SS-GL-JOURNALS - the AutoCount GL journal lines feed (CRM `gl_journal_lines`, contract 2.19).

Contract of record: sorento-crm `documentation/plans/sales/CONTRACT-gl-journal-lines-feed.md`.
Plan: `documentation/plans/sprint-5/76-autocount-gl-journal-lines-feed.md`.

FETCH ONLY (owner 6 Dec): one record per company-month carrying every GL line of
that month with source type `JE` on the sales / return accounts (500, 510),
pushed raw. No totals, no include / exclude rules here: the CRM decides.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal
from typing import List

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from modules.autocount.canonical.documents import (
    AR_SNAPSHOT_ENTITY_TYPES,
    DOCUMENT_ENTITY_TYPES,
    ENTITY_GL_JOURNAL_LINES,
    LINE_QUERY_DOC_KEY_PARAM,
    CanonicalGlJournalLines,
    is_document_entity,
)
from modules.autocount.mapping import ENTITY_PROFILES, IdentityError, flat_source_ref
from modules.autocount.mapping_catalog import (
    accepted_field_names,
    line_required_field_names,
    required_field_names,
)
from modules.autocount.models import STAGED
from modules.autocount import presets
from modules.autocount.presets import DOCUMENT_PRESETS
from modules.autocount.services.company_service import DOCUMENT_PREREQUISITES
from modules.autocount.services.etl_service import ETL_ENTITY_TYPES
from modules.autocount.services.sync_service import CANONICAL_MODELS
from modules.autocount.sinks import SINK_LOGGING
from modules.autocount.sinks_sorento import (
    CONTRACT_GATED_ENTITIES,
    GL_JOURNAL_LINES_CONTRACT_VERSION,
    PUSH_REFUSES_LOGGING_FALLBACK,
    ContractVersion,
    SorentoContractInfo,
    SorentoSink,
    sorento_supports_entity,
)
from modules.autocount.sync import NO_DELETION_ENTITY_TYPES

from tests.test_autocount_billing_feed import DB, _engine, _ok
from tests.test_s13_stock_push_contract_gate import _stock_gate_rig  # noqa: F401

GL = ENTITY_GL_JOURNAL_LINES
PRESET = DOCUMENT_PRESETS[GL]


# ── gate (contract section 1) ────────────────────────────────────────────────


def test_the_gate_is_2_19_with_gl_journal_lines_advertised():
    assert GL == "gl_journal_lines"
    assert GL_JOURNAL_LINES_CONTRACT_VERSION == ContractVersion(2, 19)
    assert CONTRACT_GATED_ENTITIES[GL] == (ContractVersion(2, 19), "gl_journal_lines")
    assert sorento_supports_entity(GL) is False
    assert sorento_supports_entity(
        GL, contract_version=ContractVersion.parse("2.18"), contract_entities=["gl_journal_lines"]
    ) is False
    assert sorento_supports_entity(
        GL, contract_version=ContractVersion.parse("2.19"), contract_entities=["ar_knockoffs"]
    ) is False
    assert sorento_supports_entity(
        GL, contract_version=ContractVersion.parse("2.19"), contract_entities=["gl_journal_lines"]
    ) is True


def test_no_deletions_door_and_never_the_logging_fallback():
    """A deleted journal is a resend of its month without it (contract 1)."""
    assert GL in NO_DELETION_ENTITY_TYPES
    assert GL in PUSH_REFUSES_LOGGING_FALLBACK


# ── registration ─────────────────────────────────────────────────────────────


def test_registered_in_every_catalogue():
    assert GL in DOCUMENT_ENTITY_TYPES and is_document_entity(GL)
    for catalogue in (ETL_ENTITY_TYPES, ENTITY_PROFILES, CANONICAL_MODELS, DOCUMENT_PRESETS):
        assert GL in catalogue
    assert CANONICAL_MODELS[GL] is CanonicalGlJournalLines
    # A journal line names no master or document: nothing to wait for.
    assert DOCUMENT_PREREQUISITES[GL] == ()
    from modules.autocount.services.company_service import CompanyService

    assert CompanyService._CONTRACT_GATE_REQUIRED_VERSIONS[GL] == ContractVersion(2, 19)


def test_scheduled_like_the_ar_snapshot_never_on_the_docs_queue(monkeypatch):
    assert GL in AR_SNAPSHOT_ENTITY_TYPES
    from app.config import settings
    from modules.autocount.schedule_tuning import _is_fast_document
    from modules.autocount.services.etl_service import (
        DEFAULT_INCREMENTAL_MINUTES,
        default_source_config,
        seconds_cadence_allowed,
    )
    from modules.autocount.sync import _docs_queue_entity_types

    monkeypatch.setattr(settings, "autocount_docs_queue", "docs")
    assert seconds_cadence_allowed(GL, has_watermark=True) is False
    assert GL not in _docs_queue_entity_types()
    assert _is_fast_document(GL) is False
    assert default_source_config(GL)["incrementalMinutes"] == DEFAULT_INCREMENTAL_MINUTES


# ── identity: `{db}:JE:{YYYY-MM}` ────────────────────────────────────────────


@pytest.mark.parametrize("period,expected", [
    ("2026-11", f"{DB}:JE:2026-11"),
    (" 2025-11 ", f"{DB}:JE:2025-11"),
])
def test_the_record_ref_is_db_je_period(period, expected):
    assert flat_source_ref({"Period": period}, database_name=DB, key_columns=["Period"],
                           entity_type=GL) == expected


@pytest.mark.parametrize("period", ["2026-13", "2026-1", "202611", "2026-11-01", "abcd-ef", "2026-00",
                                    "٢026-11"])
def test_a_key_that_is_not_a_month_is_a_named_identity_error(period):
    with pytest.raises(IdentityError):
        flat_source_ref({"Period": period}, database_name=DB, key_columns=["Period"],
                        entity_type=GL)


def test_no_database_name_is_an_identity_error():
    with pytest.raises(IdentityError):
        flat_source_ref({"Period": "2026-11"}, database_name="", key_columns=["Period"],
                        entity_type=GL)


# ── preset SQL shape (read only, GLDTL, JE, 500 / 510) ───────────────────────


def _all_sql() -> List[str]:
    return [PRESET.header_query, PRESET.line_query, PRESET.fingerprint_query]


def test_preset_keys_watermark_and_floor():
    assert PRESET.key_columns == ("Period",)
    assert PRESET.watermark_column == "LastModified"
    assert PRESET.doc_date_column == "DocDate"
    # Covers the contract's resend (Nov 2025 .. Nov 2026); operator-editable.
    assert PRESET.from_date == "2025-11-01"
    assert PRESET.filter_formula is None


def test_every_query_is_read_only_and_passes_the_guard():
    from modules.autocount.sql_source.guard import assert_select_only

    for query in _all_sql():
        upper = query.upper()
        assert upper.lstrip().startswith("SELECT"), query[:40]
        for verb in ("INSERT ", "UPDATE ", "DELETE ", "MERGE ", "EXEC", "DROP ", "ALTER "):
            assert verb not in upper, verb
        assert_select_only(query.replace("{database}", "FAKE_DB"))


def test_every_query_reads_je_lines_on_the_sales_and_return_accounts():
    for query in _all_sql():
        assert "{database}.dbo.GLDTL AS g" in query
        assert "g.SourceType = 'JE'" in query
        assert "AccNo LIKE" not in query and "500" not in query and "510" not in query


def test_the_line_query_reads_one_month_from_doc_key_raw():
    line = PRESET.line_query
    assert f":{LINE_QUERY_DOC_KEY_PARAM}" in line
    # Seekable month window on TransDate, never a per-row CONVERT compare.
    assert "g.TransDate >= " in line and "g.TransDate < DATEADD(month, 1, " in line
    # Raw amount, credit plus (contract: HomeCR - HomeDR); no sums, no rules.
    assert "COALESCE(g.HomeCR, 0) - COALESCE(g.HomeDR, 0) AS Amount" in line
    # (SALES-CN-AGENT-8DEC: only the credit note salesperson shares are summed, in the OUTER APPLY.)
    outer = line.replace(presets._GL_AGENT_SHARES, "")
    assert "GROUP BY" not in outer and "SUM(" not in outer
    # The journal's own number from the JE header (SS-GL-FEED-520: or the A/R note's).
    assert "{database}.dbo.JE AS h ON g.SourceType = 'JE' AND h.DocKey = g.SourceKey" in line
    assert "CONCAT(g.SourceKey, ':', g.GLDtlKey) AS LineRef" in line


def test_every_month_with_sales_postings_is_a_record_even_without_journals():
    """A month whose journals were all deleted must still be re-sent, empty."""
    header = PRESET.header_query
    assert "OUTER APPLY" in header
    assert "AS LastModified" in header
    for column in ("JeCount", "JeAmount"):
        assert f"AS {column}" in header
    assert "AS LineCount" not in header  # a month with no journal has 0 lines


def test_the_fingerprint_sweep_sees_a_deleted_journal():
    fingerprint = PRESET.fingerprint_query
    match = re.match(r"SELECT \S+ AS (\w+)", fingerprint)
    assert match and match.group(1) == "DocKey"  # `fetch_fingerprints` reads that name
    for column in ("FpJeCount", "FpJeAmount", "FpJeModified"):
        assert f"AS {column}" in fingerprint
    assert ":from_date" in fingerprint


def test_no_read_time_in_sql():
    for query in _all_sql():
        upper = query.upper()
        assert "GETDATE" not in upper and "CURRENT_TIMESTAMP" not in upper


def test_catalog():
    assert required_field_names(GL) == {"period", "account_prefixes"}
    assert line_required_field_names(GL) == {
        "source_ref", "journal_no", "trans_date", "account_no", "amount",
    }
    assert "source_ref" not in accepted_field_names(GL)


# ── mapping fake rows end to end ─────────────────────────────────────────────


def _gl_row(**overrides) -> dict:
    row = {
        "Period": "2026-11", "DocDate": datetime(2026, 11, 1), "JeCount": 2,
        "JeAmount": Decimal("-1500.00"), "JeModified": datetime(2026, 12, 4, 17, 25, 0),
        "LastModified": datetime(2026, 12, 4, 17, 25, 0),
        "_lines": [
            {"LineRef": "9001:77", "JournalNo": "JV-00001", "TransDate": datetime(2026, 11, 30),
             "AccNo": "500-0000", "Description": "Revenue recognition", "Amount": Decimal("-1000.00"),
             "SourceType": "JE"},
            {"LineRef": "9002:78", "JournalNo": "JV-00002", "TransDate": datetime(2026, 11, 15),
             "AccNo": " 510-0000 ", "Description": None, "Amount": Decimal("-500.50"), "SourceType": "JE"},
        ],
    }
    row.update(overrides)
    return row


def test_a_fake_row_maps_to_the_exact_contract_record():
    mapped = _engine(GL).map_document(_gl_row())
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert isinstance(mapped.record, CanonicalGlJournalLines)
    assert mapped.record.sink_payload() == {
        "source_ref": f"{DB}:JE:2026-11",
        "period": "2026-11",
        "source_modified_at": "2026-12-04T17:25:00+08:00",
        "lines": [
            {"source_ref": f"{DB}:JE:9001:77", "journal_no": "JV-00001", "trans_date": "2026-11-30",
             "account_no": "500-0000", "description": "Revenue recognition", "amount": -1000},
            {"source_ref": f"{DB}:JE:9002:78", "journal_no": "JV-00002", "trans_date": "2026-11-15",
             "account_no": "510-0000", "description": None, "amount": -500.5},
        ],
    }


def test_a_month_with_no_journal_sends_an_empty_list_and_the_read_time():
    mapped = _engine(GL).map_document(
        _gl_row(JeCount=0, JeAmount=Decimal("0"), JeModified=None,
                LastModified=datetime(2000, 1, 1), _lines=[])
    )
    assert mapped.ok, [e.message() for e in mapped.errors]
    payload = mapped.record.sink_payload()
    assert payload["lines"] == []
    assert payload["source_ref"] == f"{DB}:JE:2026-11"
    # Contract: "latest change among the month's GL lines (or the read time)".
    assert payload["source_modified_at"] and payload["source_modified_at"].endswith("+08:00")


def test_an_amount_is_sent_to_the_cent():
    row = _gl_row(_lines=[{"LineRef": "1:1", "JournalNo": "JV-1", "TransDate": datetime(2026, 11, 2),
                           "AccNo": "500-0000", "Description": "x", "Amount": Decimal("306793.4000"), "SourceType": "JE"}])
    [line] = _engine(GL).map_document(row).record.sink_payload()["lines"]
    assert line["amount"] == 306793.4


def test_a_long_description_is_cut_to_255():
    row = _gl_row(_lines=[{"LineRef": "1:1", "JournalNo": "JV-1", "TransDate": datetime(2026, 11, 2),
                           "AccNo": "500-0000", "Description": "d" * 300, "Amount": Decimal("1"), "SourceType": "JE"}])
    mapped = _engine(GL).map_document(row)
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert len(mapped.record.sink_payload()["lines"][0]["description"]) == 255


@pytest.mark.parametrize("field,value", [
    ("JournalNo", None), ("TransDate", None), ("AccNo", None), ("AccNo", "  "), ("Amount", None),
    ("AccNo", "5" * 21),
])
def test_a_missing_or_bad_line_field_is_a_named_error(field, value):
    line = dict(_gl_row()["_lines"][0], **{field: value})
    mapped = _engine(GL).map_document(_gl_row(_lines=[line]))
    assert not mapped.ok


def test_survives_the_staged_round_trip():
    record = _engine(GL).map_document(_gl_row()).record
    stored = json.loads(json.dumps(record.model_dump(mode="json")))
    assert CANONICAL_MODELS[GL](**stored).sink_payload() == record.sink_payload()


# ── sink ─────────────────────────────────────────────────────────────────────


def test_posts_to_its_own_door_with_the_contract_envelope():
    requests: List[httpx.Request] = []

    def handle(request):
        requests.append(request)
        return _ok(request)

    sink = SorentoSink(base_url="http://x", api_key="k", entity_type=GL, company_code="SRT",
                       transport=httpx.MockTransport(handle))
    record = _engine(GL).map_document(_gl_row()).record
    [result] = sink.write_batch([record], request_id="t")
    assert requests[0].url.path == "/api/v1/external/ingest/gl_journal_lines"
    body = json.loads(requests[0].content)
    assert body["companyCode"] == "SRT" and set(body) == {"companyCode", "records"}
    assert set(body["records"][0]) == {"source_ref", "period", "source_modified_at", "lines"}
    assert set(body["records"][0]["lines"][0]) == {
        "source_ref", "journal_no", "trans_date", "account_no", "description", "amount",
    }
    assert result.delivered is True


def _staged(db, company_id):
    from app.models.background_job import JOB_RUNNING, BackgroundJob
    from modules.autocount.models import AcStagedRecord
    from modules.autocount.sync import AUTOCOUNT_SYNC

    job = BackgroundJob(
        tenant_id=DEFAULT_TENANT_ID, type=AUTOCOUNT_SYNC, status=JOB_RUNNING,
        payload_json={"companyId": company_id, "entityType": GL},
    )
    db.add(job)
    db.commit()
    record = _engine(GL).map_document(_gl_row()).record
    row = AcStagedRecord(
        tenant_id=DEFAULT_TENANT_ID, company_id=company_id, entity_type=GL,
        job_id=job.id, source_ref=record.source_ref, doc_no="2026-11",
        raw_json={"Period": "2026-11"}, canonical_json=record.model_dump(mode="json"),
        status=STAGED,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row, job


@pytest.mark.parametrize("version,entities", [
    ("2.18", ["gl_journal_lines"]),
    ("2.19", ["ar_knockoffs"]),
])
def test_auto_push_refuses_a_shut_gate_and_leaves_rows_staged(
    monkeypatch, _stock_gate_rig, version, entities,
):
    from modules.autocount.services.sync_service import SyncService

    monkeypatch.setattr(
        SorentoSink, "fetch_contract_detail",
        lambda self: SorentoContractInfo(version=ContractVersion.parse(version), entities=entities),
    )
    db, company = _stock_gate_rig
    row, job = _staged(db, company.id)
    summary = SyncService(db).auto_push(DEFAULT_TENANT_ID, company.id, GL, job_id=job.id)
    assert summary.get("errorCode") == "CONTRACT_GATE", summary
    db.refresh(row)
    assert row.status == STAGED


def test_sink_for_company_opens_on_a_2_19_crm(monkeypatch, _stock_gate_rig):
    from modules.autocount.services.company_service import CompanyService

    monkeypatch.setattr(
        SorentoSink, "fetch_contract_detail",
        lambda self: SorentoContractInfo(version=ContractVersion(2, 19), entities=["gl_journal_lines"]),
    )
    db, company = _stock_gate_rig
    sink = CompanyService(db).sink_for_company(DEFAULT_TENANT_ID, company, GL)
    assert isinstance(sink, SorentoSink)
    assert sink.book is None


def test_sink_for_company_falls_back_to_logging_on_a_2_18_crm(monkeypatch, _stock_gate_rig):
    from modules.autocount.services.company_service import CompanyService

    monkeypatch.setattr(
        SorentoSink, "fetch_contract_detail",
        lambda self: SorentoContractInfo(version=ContractVersion(2, 18), entities=["gl_journal_lines"]),
    )
    db, company = _stock_gate_rig
    assert CompanyService(db).sink_for_company(DEFAULT_TENANT_ID, company, GL).name == SINK_LOGGING


def test_the_fingerprint_sweep_finds_a_month(monkeypatch):
    import contextlib

    from modules.autocount.sql_source import source as source_module
    from modules.autocount.sql_source.source import SqlDbSource

    query = PRESET.fingerprint_query
    aliases = re.findall(r" AS (\w+)(?:,| FROM)", query.split(" FROM (", 1)[0] + " FROM")
    row = dict(zip(aliases, ["2026-11", 4, Decimal("-306793.40"), datetime(2026, 12, 1)]))

    class _Row:
        _mapping = row

    class _Conn:
        def execute(self, *_a, **_k):
            class _Result:
                def fetchall(self_inner):
                    return [_Row()]
            return _Result()

    monkeypatch.setattr(source_module, "open_readonly", lambda *a, **k: contextlib.nullcontext(_Conn()))
    source = SqlDbSource.__new__(SqlDbSource)
    source._fingerprint_query_exec = query
    source._engine = None
    source.timeout_s = 1
    source._secrets = []
    source.from_date = date(2025, 11, 1)
    source.key_columns = ["Period"]
    source.entity_type = GL
    source._identity_scope_cache = DB
    assert list(source.fetch_fingerprints()) == [f"{DB}:JE:2026-11"]


def test_a_line_outside_its_period_is_a_named_error():
    """Contract 2.19: the CRM refuses such a record; the query is operator-
    editable, so this side names it at mapping instead of pushing it."""
    line = dict(_gl_row()["_lines"][0], TransDate=datetime(2026, 12, 1))
    mapped = _engine(GL).map_document(_gl_row(_lines=[line]))
    assert not mapped.ok
    assert any("2026-12-01" in e.message() for e in mapped.errors)
