"""GL-ACCOUNTS-SS - the AutoCount chart of accounts feed (CRM `gl_accounts`).

Contract of record: sorento-crm `documentation/plans/sales/CONTRACT-gl-accounts-feed.md`
(lane GL-ACCOUNTS-CRM). Plan: `documentation/plans/sprint-5/79-autocount-gl-accounts.md`.

ONE record per book = the WHOLE chart (`{db}:GL`), its accounts as the record's
list. Read-only SELECT on `GLMast` (no active flag, no LastModified, the
`AccType` table is not readable): account_no, name, account_type code,
parent_account_no. No deletions door: an account missing from a later record
is flagged by the CRM. The CRM's marking (Sales / Return ...) is never sent.
"""
from __future__ import annotations

import json
import re
from typing import List

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from modules.autocount.canonical.documents import (
    AR_SNAPSHOT_ENTITY_TYPES,
    DOCUMENT_ENTITY_TYPES,
    ENTITY_GL_ACCOUNTS,
    LINE_QUERY_DOC_KEY_PARAM,
    CanonicalGlAccounts,
    is_document_entity,
)
from modules.autocount.mapping import ENTITY_PROFILES, IdentityError, flat_source_ref
from modules.autocount.mapping_catalog import (
    accepted_field_names,
    line_required_field_names,
)
from modules.autocount.models import STAGED
from modules.autocount.presets import DOCUMENT_PRESETS, GL_JOURNAL_LINES_PRESET
from modules.autocount.services.company_service import DOCUMENT_PREREQUISITES
from modules.autocount.services.etl_service import ETL_ENTITY_TYPES
from modules.autocount.services.sync_service import CANONICAL_MODELS
from modules.autocount.sinks import SINK_LOGGING
from modules.autocount.sinks_sorento import (
    CONTRACT_GATED_ENTITIES,
    GL_ACCOUNTS_CONTRACT_VERSION,
    PUSH_REFUSES_LOGGING_FALLBACK,
    ContractVersion,
    SorentoContractInfo,
    SorentoSink,
    sorento_supports_entity,
)
from modules.autocount.sync import NO_DELETION_ENTITY_TYPES

from tests.test_autocount_billing_feed import DB, _engine, _ok
from tests.test_s13_stock_push_contract_gate import _stock_gate_rig  # noqa: F401

GLA = ENTITY_GL_ACCOUNTS
PRESET = DOCUMENT_PRESETS[GLA]


# ── gate ─────────────────────────────────────────────────────────────────────


def test_the_gate_is_2_20_with_gl_accounts_advertised():
    assert GLA == "gl_accounts"
    assert GL_ACCOUNTS_CONTRACT_VERSION == ContractVersion(2, 20)
    assert CONTRACT_GATED_ENTITIES[GLA] == (ContractVersion(2, 20), "gl_accounts")
    assert sorento_supports_entity(GLA) is False
    assert sorento_supports_entity(
        GLA, contract_version=ContractVersion.parse("2.19"), contract_entities=["gl_accounts"]
    ) is False
    assert sorento_supports_entity(
        GLA, contract_version=ContractVersion.parse("2.20"), contract_entities=["gl_journal_lines"]
    ) is False
    assert sorento_supports_entity(
        GLA, contract_version=ContractVersion.parse("2.20"), contract_entities=["gl_accounts"]
    ) is True


def test_no_deletions_door_and_never_the_logging_fallback():
    """A deleted account is a resend of the chart without it."""
    assert GLA in NO_DELETION_ENTITY_TYPES
    assert GLA in PUSH_REFUSES_LOGGING_FALLBACK


# ── registration ─────────────────────────────────────────────────────────────


def test_registered_in_every_catalogue():
    assert GLA in DOCUMENT_ENTITY_TYPES and is_document_entity(GLA)
    for catalogue in (ETL_ENTITY_TYPES, ENTITY_PROFILES, CANONICAL_MODELS, DOCUMENT_PRESETS):
        assert GLA in catalogue
    assert CANONICAL_MODELS[GLA] is CanonicalGlAccounts
    assert DOCUMENT_PREREQUISITES[GLA] == ()
    from modules.autocount.services.company_service import CompanyService

    assert CompanyService._CONTRACT_GATE_REQUIRED_VERSIONS[GLA] == ContractVersion(2, 20)


def test_scheduled_like_the_snapshots_never_on_the_docs_queue(monkeypatch):
    assert GLA in AR_SNAPSHOT_ENTITY_TYPES
    from app.config import settings
    from modules.autocount.schedule_tuning import _is_fast_document
    from modules.autocount.services.etl_service import seconds_cadence_allowed
    from modules.autocount.sync import _docs_queue_entity_types

    monkeypatch.setattr(settings, "autocount_docs_queue", "docs")
    assert seconds_cadence_allowed(GLA, has_watermark=True) is False
    assert GLA not in _docs_queue_entity_types()
    assert _is_fast_document(GLA) is False


# ── identity: `{db}:GL` ──────────────────────────────────────────────────────


@pytest.mark.parametrize("book", ["GL", " GL "])
def test_the_record_ref_is_db_gl(book):
    assert flat_source_ref({"Book": book}, database_name=DB, key_columns=["Book"],
                           entity_type=GLA) == f"{DB}:GL"


@pytest.mark.parametrize("book", ["JE", "", "GL:1", "gl2"])
def test_any_other_key_is_a_named_identity_error(book):
    with pytest.raises(IdentityError):
        flat_source_ref({"Book": book}, database_name=DB, key_columns=["Book"], entity_type=GLA)


def test_no_database_name_is_an_identity_error():
    with pytest.raises(IdentityError):
        flat_source_ref({"Book": "GL"}, database_name="", key_columns=["Book"], entity_type=GLA)


# ── preset SQL (read only, GLMast, no AccType join) ──────────────────────────


def _all_sql() -> List[str]:
    return [PRESET.header_query, PRESET.line_query, PRESET.fingerprint_query]


def test_preset_key_watermark_and_floor():
    assert PRESET.key_columns == ("Book",)
    assert PRESET.watermark_column == "LastModified"
    assert PRESET.doc_date_column == "DocDate"
    assert PRESET.from_date == "2000-01-01"
    assert PRESET.filter_formula is None


def test_every_query_is_read_only_and_passes_the_guard():
    from modules.autocount.sql_source.guard import assert_select_only

    for query in _all_sql():
        upper = query.upper()
        assert upper.lstrip().startswith("SELECT"), query[:40]
        for verb in ("INSERT ", "UPDATE ", "DELETE ", "MERGE ", "EXEC", "DROP ", "ALTER "):
            assert verb not in upper, verb
        assert_select_only(query.replace("{database}", "FAKE_DB"))


def test_every_query_reads_glmast_only():
    for query in _all_sql():
        assert "{database}.dbo.GLMast AS a" in query
        # The read-only login is denied SELECT on AccType: never joined.
        assert "AccType AS" not in query.replace("a.AccType AS", "")
        assert "dbo.AccType" not in query


def test_the_line_query_lists_every_account_ordered_and_binds_doc_key():
    line = PRESET.line_query
    assert f":{LINE_QUERY_DOC_KEY_PARAM}" in line
    assert "ORDER BY a.AccNo" in line
    for alias in ("LineRef", "AccNo", "Name", "AccType", "ParentAccNo"):
        assert f"AS {alias}" in line
    # Blank Description falls back to the account number; blank parent = NULL.
    assert "COALESCE(NULLIF(LTRIM(RTRIM(a.Description)), ''), LTRIM(RTRIM(a.AccNo))) AS Name" in line
    assert "NULLIF(LTRIM(RTRIM(a.ParentAccNo)), '') AS ParentAccNo" in line


def test_the_header_carries_change_detection_and_the_line_guard():
    header = PRESET.header_query
    assert "'GL' AS Book" in header
    assert "COUNT(*) AS LineCount" in header  # the zero-lines mismatch guard
    # BINARY_CHECKSUM: a case-only rename ("Sales" -> "SALES") must move it on
    # a case-insensitive AutoCount collation, where CHECKSUM would not.
    assert "CHECKSUM_AGG(BINARY_CHECKSUM(" in header and "AS AccountChecksum" in header
    assert "AS LastModified" in header


def test_the_fingerprint_sweep_sees_an_edited_or_deleted_account():
    fingerprint = PRESET.fingerprint_query
    match = re.match(r"SELECT \S+ AS (\w+)", fingerprint)
    assert match and match.group(1) == "DocKey"
    for column in ("FpCount", "FpChecksum"):
        assert f"AS {column}" in fingerprint
    assert "CHECKSUM_AGG(BINARY_CHECKSUM(" in fingerprint
    for column in ("a.AccNo", "a.ParentAccNo", "a.Description", "a.AccType"):
        assert column in fingerprint


def test_no_read_time_in_sql():
    for query in _all_sql():
        upper = query.upper()
        assert "GETDATE" not in upper and "CURRENT_TIMESTAMP" not in upper


def test_the_gl_journal_filter_is_untouched():
    """Owner rule: the 500 / 510 journal cut stays until the CRM page is live.
    SS-GL-JOURNALS-FEED B moved the cut from the query text into the
    `account_prefixes` mapping row (crew ruling 7 Dec); its default is still
    exactly 500 and 510, plus 520 since SS-GL-FEED-520 (crew ruling s1, 8 Dec:
    AutoCount Net Sales = 500 + 510 + 520 incl. journals)."""
    [row] = [f for f in GL_JOURNAL_LINES_PRESET.header if f.canonical_field == "account_prefixes"]
    assert row.formula == '"500,510,520"' and row.required and row.enabled


def test_catalog():
    assert line_required_field_names(GLA) == {"source_ref", "account_no", "name", "account_type"}
    assert "source_ref" not in accepted_field_names(GLA)


# ── mapping fake rows end to end ─────────────────────────────────────────────


def _account(acc_no, name, acc_type, parent=None):
    return {"LineRef": acc_no.strip(), "AccNo": acc_no, "Name": name, "AccType": acc_type,
            "ParentAccNo": parent}


def _gl_row(**overrides) -> dict:
    row = {
        "Book": "GL", "DocDate": "2000-01-01", "LineCount": 4, "AccountChecksum": 123,
        "LastModified": "2000-01-01T00:00:00",
        "_lines": [
            _account("152-0010", "MERGER DEFICIT", "RE", "152-0000"),
            _account("500-0000", "SALES", "SL"),
            _account(" 510-0000 ", "RETURN INWARDS", " SA "),
            _account("535-0000", "OTHER INCOME", "OI", "  "),
        ],
    }
    row.update(overrides)
    return row


def test_a_fake_book_maps_to_the_exact_contract_record():
    mapped = _engine(GLA).map_document(_gl_row())
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert isinstance(mapped.record, CanonicalGlAccounts)
    payload = mapped.record.sink_payload()
    modified = payload.pop("source_modified_at")
    assert modified.endswith("+08:00")  # the read time, MYT
    assert payload == {
        "source_ref": f"{DB}:GL",
        "accounts": [
            {"account_no": "152-0010", "name": "MERGER DEFICIT", "account_type": "RE",
             "parent_account_no": "152-0000"},
            {"account_no": "500-0000", "name": "SALES", "account_type": "SL",
             "parent_account_no": None},
            {"account_no": "510-0000", "name": "RETURN INWARDS", "account_type": "SA",
             "parent_account_no": None},
            {"account_no": "535-0000", "name": "OTHER INCOME", "account_type": "OI",
             "parent_account_no": None},
        ],
    }


def test_no_internal_ref_and_no_crm_marking_on_the_wire():
    payload = _engine(GLA).map_document(_gl_row()).record.sink_payload()
    assert set(payload) == {"source_ref", "source_modified_at", "accounts"}
    for account in payload["accounts"]:
        assert set(account) == {"account_no", "name", "account_type", "parent_account_no"}


def test_a_duplicate_account_after_trim_is_a_named_error():
    """Guards the account rule itself: the second line carries a DIFFERENT
    line ref (an operator-edited query), so the base duplicate-ref check
    cannot be what rejects it."""
    second = dict(_account("500-0000 ", "SALES 2", "SL"), LineRef="X1")
    lines = [_account("500-0000", "SALES", "SL"), second]
    mapped = _engine(GLA).map_document(_gl_row(_lines=lines, LineCount=2))
    assert not mapped.ok
    assert any("500-0000 is listed more than once" in e.message() for e in mapped.errors)


def test_a_long_name_is_cut_to_255():
    lines = [_account("500-0000", "n" * 300, "SL")]
    mapped = _engine(GLA).map_document(_gl_row(_lines=lines, LineCount=1))
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert len(mapped.record.sink_payload()["accounts"][0]["name"]) == 255


@pytest.mark.parametrize("field,value", [
    ("AccNo", None), ("AccNo", "  "), ("AccNo", "5" * 21), ("Name", None), ("AccType", None),
    ("AccType", "x" * 21), ("ParentAccNo", "5" * 21),
])
def test_a_missing_or_bad_account_field_is_a_named_error(field, value):
    line = dict(_account("500-0000", "SALES", "SL"), **{field: value})
    mapped = _engine(GLA).map_document(_gl_row(_lines=[line], LineCount=1))
    assert not mapped.ok


def test_survives_the_staged_round_trip():
    record = _engine(GLA).map_document(_gl_row()).record
    stored = json.loads(json.dumps(record.model_dump(mode="json")))
    assert CANONICAL_MODELS[GLA](**stored).sink_payload() == record.sink_payload()


# ── sink ─────────────────────────────────────────────────────────────────────


def test_posts_to_its_own_door_with_the_contract_envelope():
    requests: List[httpx.Request] = []

    def handle(request):
        requests.append(request)
        return _ok(request)

    sink = SorentoSink(base_url="http://x", api_key="k", entity_type=GLA, company_code="SRT",
                       transport=httpx.MockTransport(handle))
    record = _engine(GLA).map_document(_gl_row()).record
    [result] = sink.write_batch([record], request_id="t")
    assert requests[0].url.path == "/api/v1/external/ingest/gl_accounts"
    body = json.loads(requests[0].content)
    assert body["companyCode"] == "SRT" and set(body) == {"companyCode", "records"}
    assert set(body["records"][0]) == {"source_ref", "source_modified_at", "accounts"}
    assert result.delivered is True


def _staged(db, company_id):
    from app.models.background_job import JOB_RUNNING, BackgroundJob
    from modules.autocount.models import AcStagedRecord
    from modules.autocount.sync import AUTOCOUNT_SYNC

    job = BackgroundJob(
        tenant_id=DEFAULT_TENANT_ID, type=AUTOCOUNT_SYNC, status=JOB_RUNNING,
        payload_json={"companyId": company_id, "entityType": GLA},
    )
    db.add(job)
    db.commit()
    record = _engine(GLA).map_document(_gl_row()).record
    row = AcStagedRecord(
        tenant_id=DEFAULT_TENANT_ID, company_id=company_id, entity_type=GLA,
        job_id=job.id, source_ref=record.source_ref, doc_no="GL",
        raw_json={"Book": "GL"}, canonical_json=record.model_dump(mode="json"),
        status=STAGED,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row, job


@pytest.mark.parametrize("version,entities", [
    ("2.19", ["gl_accounts"]),
    ("2.20", ["gl_journal_lines"]),
])
def test_auto_push_refuses_a_shut_gate_and_leaves_the_chart_staged(
    monkeypatch, _stock_gate_rig, version, entities,
):
    """The held record lands on the first run after the CRM advertises it."""
    from modules.autocount.services.sync_service import SyncService

    monkeypatch.setattr(
        SorentoSink, "fetch_contract_detail",
        lambda self: SorentoContractInfo(version=ContractVersion.parse(version), entities=entities),
    )
    db, company = _stock_gate_rig
    row, job = _staged(db, company.id)
    summary = SyncService(db).auto_push(DEFAULT_TENANT_ID, company.id, GLA, job_id=job.id)
    assert summary.get("errorCode") == "CONTRACT_GATE", summary
    db.refresh(row)
    assert row.status == STAGED


def test_sink_for_company_opens_on_a_2_20_crm(monkeypatch, _stock_gate_rig):
    from modules.autocount.services.company_service import CompanyService

    monkeypatch.setattr(
        SorentoSink, "fetch_contract_detail",
        lambda self: SorentoContractInfo(version=ContractVersion(2, 20), entities=["gl_accounts"]),
    )
    db, company = _stock_gate_rig
    assert isinstance(CompanyService(db).sink_for_company(DEFAULT_TENANT_ID, company, GLA), SorentoSink)


def test_sink_for_company_falls_back_to_logging_on_a_2_19_crm(monkeypatch, _stock_gate_rig):
    from modules.autocount.services.company_service import CompanyService

    monkeypatch.setattr(
        SorentoSink, "fetch_contract_detail",
        lambda self: SorentoContractInfo(version=ContractVersion(2, 19), entities=["gl_accounts"]),
    )
    db, company = _stock_gate_rig
    assert CompanyService(db).sink_for_company(DEFAULT_TENANT_ID, company, GLA).name == SINK_LOGGING


# ── the line cap fits a whole chart (review B1) ──────────────────────────────


def _source_reading(entity_type, row_count):
    from modules.autocount.sql_source.source import SqlDbSource

    rows = [{"LineRef": f"{i:05d}", "AccNo": f"{i:05d}"} for i in range(row_count)]

    class _Row:
        def __init__(self, row):
            self._mapping = row

    class _Conn:
        def execute(self, *_a, **_k):
            class _Result:
                def fetchall(self_inner):
                    return [_Row(r) for r in rows]
            return _Result()

    source = SqlDbSource.__new__(SqlDbSource)
    source._line_query_exec = PRESET.line_query
    source._secrets = []
    source.entity_type = entity_type
    return source, _Conn()


def test_the_largest_live_chart_reads_through_the_line_cap():
    """~5,900 accounts on the largest book: over the 5,000 document default."""
    source, conn = _source_reading(GLA, 5900)
    assert len(source._read_lines(conn, "GL")) == 5900


def test_the_chart_cap_is_the_crm_limit_and_others_keep_the_default():
    from modules.autocount.sql_source.source import (
        MAX_DOCUMENT_LINES_PER_HEADER,
        SqlDocumentCapExceeded,
        document_line_cap,
    )

    assert document_line_cap(GLA) == 20000
    assert document_line_cap("sales_order") == MAX_DOCUMENT_LINES_PER_HEADER == 5000
    source, conn = _source_reading(GLA, 20001)
    with pytest.raises(SqlDocumentCapExceeded):
        source._read_lines(conn, "GL")
    source, conn = _source_reading("sales_order", 5001)
    with pytest.raises(SqlDocumentCapExceeded):
        source._read_lines(conn, "D1")
