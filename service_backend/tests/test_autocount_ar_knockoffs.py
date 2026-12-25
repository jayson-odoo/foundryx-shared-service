"""SS-AR-KNOCKOFFS - the AutoCount knock-off feed (CRM `ar_knockoffs`, beside 2.10).

Plan + UAC: `documentation/plans/sprint-5/ss-ar-knockoffs*.md`. One record per
knocked-off AR invoice / debit note, keyed by its billing document's 2.6 ref,
listing every paying document (payment or credit note) with ITS OWN date and
the amount it knocked off. The CRM derives `paid_on` from it (owner rulings
5 Dec 19:08); this side only reads AutoCount and sends the facts.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import List

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from modules.autocount.canonical.documents import (
    AR_SNAPSHOT_ENTITY_TYPES,
    DOCUMENT_ENTITY_TYPES,
    ENTITY_AR_KNOCKOFFS,
    ENTITY_AR_OUTSTANDING,
    LINE_QUERY_DOC_KEY_PARAM,
    CanonicalArKnockoffs,
    is_document_entity,
)
from modules.autocount.mapping import (
    ENTITY_PROFILES,
    IdentityError,
    flat_source_ref,
)
from modules.autocount.mapping_catalog import (
    accepted_field_names,
    line_required_field_names,
    required_field_names,
)
from modules.autocount.models import STAGED
from modules.autocount.presets import DOCUMENT_PRESETS
from modules.autocount.services.company_service import DOCUMENT_PREREQUISITES
from modules.autocount.services.etl_service import ETL_ENTITY_TYPES
from modules.autocount.services.sync_service import CANONICAL_MODELS
from modules.autocount.sinks import SINK_LOGGING
from modules.autocount.sinks_sorento import (
    AR_KNOCKOFFS_CONTRACT_VERSION,
    CONTRACT_GATED_ENTITIES,
    PUSH_REFUSES_LOGGING_FALLBACK,
    ContractVersion,
    SorentoContractInfo,
    SorentoSink,
    sorento_supports_entity,
)
from modules.autocount.sync import NO_DELETION_ENTITY_TYPES

from tests.test_autocount_billing_feed import DB, _engine, _ok
from tests.test_s13_stock_push_contract_gate import _stock_gate_rig  # noqa: F401

KO = ENTITY_AR_KNOCKOFFS
PRESET = DOCUMENT_PRESETS[KO]


# ── C. contract gate ─────────────────────────────────────────────────────────


def test_the_gate_is_2_17_with_ar_knockoffs_advertised():
    assert AR_KNOCKOFFS_CONTRACT_VERSION == ContractVersion(2, 17)
    assert CONTRACT_GATED_ENTITIES[KO] == (ContractVersion(2, 17), "ar_knockoffs")
    assert sorento_supports_entity(KO) is False
    assert sorento_supports_entity(
        KO, contract_version=ContractVersion.parse("2.16"), contract_entities=["ar_knockoffs"]
    ) is False
    assert sorento_supports_entity(
        KO, contract_version=ContractVersion.parse("2.17"), contract_entities=["ar_outstanding"]
    ) is False
    assert sorento_supports_entity(
        KO, contract_version=ContractVersion.parse("2.17"), contract_entities=["ar_knockoffs"]
    ) is True


def test_pushed_after_the_billing_documents_it_points_at():
    """CRM contract 5: `billing_documents` before `ar_knockoffs` (an unknown
    ref is skipped by the CRM, not held)."""
    from modules.autocount.canonical.documents import BILLING_DOCUMENT_ENTITY_TYPES
    from modules.autocount.scheduler import sweep_order_key

    for entity_type in BILLING_DOCUMENT_ENTITY_TYPES:
        assert sweep_order_key(KO) > sweep_order_key(entity_type)


def test_no_deletions_door_and_never_the_logging_fallback():
    assert KO in NO_DELETION_ENTITY_TYPES
    assert KO in PUSH_REFUSES_LOGGING_FALLBACK


# ── G. registration ──────────────────────────────────────────────────────────


def test_registered_in_every_catalogue_the_ar_snapshot_is():
    assert KO in DOCUMENT_ENTITY_TYPES and is_document_entity(KO)
    for catalogue in (ETL_ENTITY_TYPES, ENTITY_PROFILES, CANONICAL_MODELS, DOCUMENT_PRESETS,
                      DOCUMENT_PREREQUISITES):
        assert KO in catalogue
    assert CANONICAL_MODELS[KO] is CanonicalArKnockoffs
    from modules.autocount.services.company_service import CompanyService

    assert CompanyService._CONTRACT_GATE_REQUIRED_VERSIONS[KO] == ContractVersion(2, 17)


def test_scheduled_like_the_ar_snapshot_never_on_the_docs_queue(monkeypatch):
    # SS-GL-JOURNALS - the GL journal month record is a whole-ledger snapshot too.
    assert set(AR_SNAPSHOT_ENTITY_TYPES) == {
        ENTITY_AR_OUTSTANDING, KO, "ar_documents", "gl_journal_lines", "gl_accounts",
    }
    from app.config import settings
    from modules.autocount.schedule_tuning import _is_fast_document
    from modules.autocount.services.etl_service import (
        DEFAULT_INCREMENTAL_MINUTES,
        default_source_config,
        seconds_cadence_allowed,
    )
    from modules.autocount.sync import _docs_queue_entity_types

    monkeypatch.setattr(settings, "autocount_docs_queue", "docs")
    assert seconds_cadence_allowed(KO, has_watermark=True) is False
    assert KO not in _docs_queue_entity_types()
    assert _is_fast_document(KO) is False
    assert default_source_config(KO)["incrementalMinutes"] == DEFAULT_INCREMENTAL_MINUTES


# ── R. identity ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("doc_ref,expected", [
    ("IV:88213", f"{DB}:IV:88213"),
    ("DN:5", f"{DB}:DN:5"),
    (" iv:88213 ", f"{DB}:IV:88213"),
    # Security review nit - one document, one ref: leading zeros normalised.
    ("IV:007", f"{DB}:IV:7"),
])
def test_the_record_ref_is_the_billing_documents_own_2_6_ref(doc_ref, expected):
    assert flat_source_ref({"DocRef": doc_ref}, database_name=DB, key_columns=["DocRef"],
                           entity_type=KO) == expected


@pytest.mark.parametrize("doc_ref", ["CN:4", "CS:17", "IV:", "IV:12x", "88213", "IV:1:2", "IV:\u00b2", "IV:\u0663"])
def test_a_ref_that_is_not_an_iv_or_dn_key_is_a_named_identity_error(doc_ref):
    with pytest.raises(IdentityError):
        flat_source_ref({"DocRef": doc_ref}, database_name=DB, key_columns=["DocRef"],
                        entity_type=KO)


def test_no_database_name_is_an_identity_error():
    with pytest.raises(IdentityError):
        flat_source_ref({"DocRef": "IV:1"}, database_name="", key_columns=["DocRef"],
                        entity_type=KO)


# ── S. preset SQL shape ──────────────────────────────────────────────────────


def _all_sql() -> List[str]:
    return [PRESET.header_query, PRESET.line_query, PRESET.fingerprint_query]


def test_preset_keys_watermark_and_floor():
    assert PRESET.key_columns == ("DocRef",)
    assert PRESET.watermark_column == "LastModified"
    assert PRESET.doc_date_column == "DocDate"
    # The earliest open target window (CRM contract 5: the 2026 schemes);
    # operator-editable on the task before its first run (D6).
    assert PRESET.from_date == "2026-01-01"
    assert PRESET.filter_formula is None


def test_every_query_is_read_only():
    for query in _all_sql():
        upper = query.upper()
        assert upper.lstrip().startswith("SELECT"), query[:40]
        for verb in ("INSERT ", "UPDATE ", "DELETE ", "MERGE ", "EXEC", "DROP ", "ALTER "):
            assert verb not in upper, verb


def test_the_knocked_off_documents_are_ar_invoices_and_debit_notes_matched_to_billing():
    header = PRESET.header_query
    for table in ("ARInvoice", "ARDN", "IV", "CS", "DN"):
        assert f"{{database}}.dbo.{table} AS" in header, table
    # One-to-one both ways, exactly the 2.10 rule; an ARInvoice row of a cash
    # sale is not a bill (CRM contract 2: IV | DN only).
    assert "m.IvHits = 1 AND m.CsHits = 0" in header and "m.DnHits = 1" in header
    assert header.count("m.ArHits = 1") == 2
    # Crew ruling s4 - a cancelled AR document IS sent, flagged (AC-KO-R5).
    assert "COALESCE(i.Cancelled, 'F') <> 'T'" not in header
    assert "COALESCE(n.Cancelled, 'F') <> 'T'" not in header
    assert "COALESCE(i.Cancelled, 'F') AS Cancelled" in header
    assert "COALESCE(n.Cancelled, 'F')" in header
    assert "x.Cancelled AS Cancelled" in header
    # The gross total AutoCount knocks off against (D4) and AutoCount's own
    # outstanding (crew ruling s4: fully paid = Outstanding 0).
    assert "i.NetTotal AS Total" in header
    assert "i.Outstanding AS Outstanding" in header and "n.Outstanding" in header
    assert "x.Outstanding AS Outstanding" in header


def test_the_paying_documents_are_payments_and_credit_notes_with_their_own_date():
    for query in _all_sql():
        for table in ("ARPaymentKnockOff", "ARPayment", "ARCNKnockOff", "ARCN"):
            assert f"{{database}}.dbo.{table} AS" in query, (table, query[:60])
        # Only invoice / debit-note knock-offs attach (AC-KO-R6).
        assert "'RI'" in query and "'RD'" in query
        # A cancelled paying document is left out (AC-KO-R5).
        assert "COALESCE(p.Cancelled, 'F') <> 'T'" in query
        assert "COALESCE(r.Cancelled, 'F') <> 'T'" in query
        # A draft paying document settles nothing (the billing `D` rule).
        assert "COALESCE(p.DocStatus, '') <> 'D'" in query
        assert "COALESCE(r.DocStatus, '') <> 'D'" in query
        # A payment's settlement discount settles the bill too (Outstanding
        # = NetTotal - Amount - DiscountAmt); a NULL amount is 0.
        assert "COALESCE(ko.Amount, 0) + COALESCE(ko.DiscountAmt, 0)" in query
    line = PRESET.line_query
    assert "'payment'" in line and "'credit_note'" in line
    assert "p.DocDate" in line and "r.DocDate" in line
    # One line per paying document (AC-KO-R3).
    assert "GROUP BY" in line and "SUM(" in line
    # The CRM refuses a non-positive amount (contract 2): never sent.
    assert "HAVING SUM(o.Amount) > 0" in line


def test_the_line_query_finds_its_one_document_by_parsing_doc_key():
    line = PRESET.line_query
    assert f":{LINE_QUERY_DOC_KEY_PARAM}" in line
    # Seekable on the billing table's DocKey, never a whole-table CASE match.
    # SS-KNOCKOFFS-NULL-KEY: the key is typed first (a NULL bind is not Msg
    # 8116) and no TRY_ function; pinned in test_autocount_ar_knockoffs_null_key.
    key = "CAST(:doc_key AS nvarchar(40))"
    tail = f"SUBSTRING({key}, 4, 20)"
    assert f"b.DocKey = CAST(CASE WHEN {tail} NOT LIKE '%[^0-9]%' THEN {tail} END AS bigint)" in line
    assert "TRY_" not in line.upper()
    for code in ("IV", "DN"):
        assert f"LEFT({key}, 3) = '{code}:'" in line
    assert "'CS:'" not in line


def test_the_watermark_moves_with_a_new_payment_and_the_sweep_sees_a_deleted_one():
    header = PRESET.header_query
    assert "AS LastModified" in header
    assert "k.KoModified" in header and "x.ArModified" in header
    for column in ("KoCount", "KoAmount"):
        assert f"AS {column}" in header
    fingerprint = PRESET.fingerprint_query
    match = re.match(r"SELECT \S+ AS (\w+)", fingerprint)
    assert match and match.group(1) == "DocKey"  # `fetch_fingerprints` reads that name
    # Crew ruling s4 - a contra / journal settlement moves Outstanding and
    # maybe no LastModified; a cancel flips Cancelled.
    for column in ("FpKoCount", "FpKoAmount", "FpKoModified", "FpTotal", "FpOutstanding", "FpCancelled"):
        assert f"AS {column}" in fingerprint
    assert ":from_date" in fingerprint


def test_as_of_is_never_a_sql_column_and_no_line_count_guard():
    for query in _all_sql():
        upper = query.upper()
        assert "GETDATE" not in upper and "CURRENT_TIMESTAMP" not in upper
    assert "AS LineCount" not in PRESET.header_query  # a doc with no knock-off has 0 lines


def test_a_null_last_modified_reads_as_the_floor_date():
    for alias in ("i", "n", "p", "r"):
        assert f"COALESCE({alias}.LastModified, CAST('2000-01-01' AS datetime))" in (
            PRESET.header_query
        ), alias


def test_catalog():
    assert required_field_names(KO) == {"gross_total", "outstanding", "cancelled"}
    assert line_required_field_names(KO) == {"kind", "doc_no", "doc_date", "amount"}
    assert "as_of" not in accepted_field_names(KO)
    assert "source_ref" not in accepted_field_names(KO)


# ── R. mapping fake rows end to end ──────────────────────────────────────────


def _ko_row(**overrides) -> dict:
    row = {
        "DocRef": "IV:88213", "DocNo": "IV-2603/0001", "DocDate": datetime(2026, 3, 1),
        "Total": Decimal("2000.00"), "Outstanding": Decimal("0.00"), "Cancelled": "F", "KoCount": 2, "KoAmount": Decimal("2000.00"),
        "LastModified": datetime(2026, 4, 15, 9, 0, 0),
        "_lines": [
            {"KoRef": "PAY:5501", "Kind": "payment", "PayingDocNo": "OR-2603/0010",
             "PayingDate": datetime(2026, 3, 10), "Amount": Decimal("1200.00")},
            {"KoRef": "CN:4410", "Kind": "credit_note", "PayingDocNo": "CN-2604/0002",
             "PayingDate": datetime(2026, 4, 15), "Amount": Decimal("800.00")},
        ],
    }
    row.update(overrides)
    return row


def test_a_fake_row_maps_to_the_exact_contract_record():
    before = datetime.now(timezone.utc)
    mapped = _engine(KO).map_document(_ko_row())
    after = datetime.now(timezone.utc)
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert isinstance(mapped.record, CanonicalArKnockoffs)
    payload = mapped.record.sink_payload()
    as_of = payload.pop("as_of")
    assert payload == {
        "source_ref": f"{DB}:IV:88213",
        "gross_total": 2000,
        "outstanding": 0,
        "cancelled": False,
        "knockoffs": [
            {"kind": "payment", "doc_no": "OR-2603/0010", "date": "2026-03-10", "amount": 1200},
            {"kind": "credit_note", "doc_no": "CN-2604/0002", "date": "2026-04-15", "amount": 800},
        ],
    }
    assert as_of.endswith("+08:00")
    assert before - timedelta(seconds=1) <= datetime.fromisoformat(as_of) <= after + timedelta(seconds=1)


def test_a_payment_dated_before_its_invoice_is_sent_with_its_own_date():
    """AC-3.F4 shape: the CRM decides; this side never moves or drops the date."""
    row = _ko_row(DocDate=datetime(2026, 1, 2), _lines=[
        {"KoRef": "PAY:7", "Kind": "payment", "PayingDocNo": "OR-1",
         "PayingDate": datetime(2025, 12, 25), "Amount": Decimal("2000")},
    ])
    payload = _engine(KO).map_document(row).record.sink_payload()
    assert payload["knockoffs"] == [
        {"kind": "payment", "doc_no": "OR-1", "date": "2025-12-25", "amount": 2000},
    ]


def test_a_document_with_no_knock_off_sends_an_empty_list():
    """AC-3.F2: a reversed payment re-sends the shorter (here empty) list."""
    mapped = _engine(KO).map_document(_ko_row(KoCount=0, KoAmount=Decimal("0"), _lines=[]))
    assert mapped.ok, [e.message() for e in mapped.errors]
    payload = mapped.record.sink_payload()
    assert payload["knockoffs"] == []
    assert payload["gross_total"] == 2000


def test_a_fractional_amount_stays_exact():
    row = _ko_row(Total=Decimal("1100.10"), _lines=[
        {"KoRef": "PAY:1", "Kind": "payment", "PayingDocNo": "OR-9",
         "PayingDate": datetime(2026, 3, 10), "Amount": Decimal("1100.10")},
    ])
    payload = _engine(KO).map_document(row).record.sink_payload()
    assert payload["gross_total"] == 1100.1 and payload["knockoffs"][0]["amount"] == 1100.1


def test_an_unknown_kind_is_a_named_error():
    row = _ko_row(_lines=[{"KoRef": "X:1", "Kind": "refund", "PayingDocNo": "RF-1",
                           "PayingDate": datetime(2026, 3, 10), "Amount": Decimal("1")}])
    mapped = _engine(KO).map_document(row)
    assert not mapped.ok


def test_settled_outside_the_knock_off_tables_sends_autocount_outstanding():
    """Crew ruling s4 (63 live-book docs): Outstanding 0 while the knock-offs
    stay below NetTotal - the record carries AutoCount's own figure."""
    row = _ko_row(Outstanding=Decimal("0"), _lines=[
        {"KoRef": "PAY:1", "Kind": "payment", "PayingDocNo": "OR-9",
         "PayingDate": datetime(2026, 3, 10), "Amount": Decimal("500.00")},
    ])
    payload = _engine(KO).map_document(row).record.sink_payload()
    assert payload["outstanding"] == 0 and payload["gross_total"] == 2000
    assert sum(k["amount"] for k in payload["knockoffs"]) == 500


def test_a_cancelled_document_is_sent_flagged():
    payload = _engine(KO).map_document(
        _ko_row(Cancelled="T", Outstanding=Decimal("2000.00"), _lines=[])
    ).record.sink_payload()
    assert payload["cancelled"] is True and payload["outstanding"] == 2000
    assert payload["knockoffs"] == []


def test_a_null_outstanding_is_a_named_error_never_read_as_paid():
    mapped = _engine(KO).map_document(_ko_row(Outstanding=None))
    assert not mapped.ok
    assert any(e.field == "outstanding" for e in mapped.errors)


def test_a_missing_total_is_a_named_mapping_error():
    mapped = _engine(KO).map_document(_ko_row(Total=None))
    assert not mapped.ok
    assert any(e.field == "gross_total" for e in mapped.errors)


def test_as_of_survives_the_staged_round_trip():
    record = _engine(KO).map_document(_ko_row()).record
    stored = json.loads(json.dumps(record.model_dump(mode="json")))
    assert CANONICAL_MODELS[KO](**stored).sink_payload() == record.sink_payload()


# ── C. sink ──────────────────────────────────────────────────────────────────


def test_posts_to_its_own_door_with_no_book():
    requests: List[httpx.Request] = []

    def handle(request):
        requests.append(request)
        return _ok(request)

    sink = SorentoSink(base_url="http://x", api_key="k", entity_type=KO, company_code="ABC",
                       transport=httpx.MockTransport(handle))
    record = _engine(KO).map_document(_ko_row()).record
    [result] = sink.write_batch([record], request_id="t")
    assert requests[0].url.path == "/api/v1/external/ingest/ar_knockoffs"
    body = json.loads(requests[0].content)
    assert set(body) == {"companyCode", "records"}
    assert set(body["records"][0]) == {
        "source_ref", "as_of", "gross_total", "outstanding", "cancelled", "knockoffs",
    }
    assert result.delivered is True


def _staged(db, company_id, entity_type):
    """A STAGED knock-off row (the billing feed helper's shape, this record)."""
    from app.models.background_job import JOB_RUNNING, BackgroundJob
    from modules.autocount.models import AcStagedRecord
    from modules.autocount.sync import AUTOCOUNT_SYNC

    job = BackgroundJob(
        tenant_id=DEFAULT_TENANT_ID, type=AUTOCOUNT_SYNC, status=JOB_RUNNING,
        payload_json={"companyId": company_id, "entityType": entity_type},
    )
    db.add(job)
    db.commit()
    record = _engine(entity_type).map_document(_ko_row()).record
    row = AcStagedRecord(
        tenant_id=DEFAULT_TENANT_ID, company_id=company_id, entity_type=entity_type,
        job_id=job.id, source_ref=record.source_ref, doc_no=record.doc_no,
        raw_json={"DocRef": "IV:88213"}, canonical_json=record.model_dump(mode="json"),
        status=STAGED,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row, job


@pytest.mark.parametrize("version,entities", [
    ("2.16", ["ar_knockoffs", "ar_outstanding"]),
    ("2.17", ["ar_outstanding"]),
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
    row, job = _staged(db, company.id, KO)
    summary = SyncService(db).auto_push(DEFAULT_TENANT_ID, company.id, KO, job_id=job.id)
    assert summary.get("errorCode") == "CONTRACT_GATE", summary
    db.refresh(row)
    assert row.status == STAGED


def test_sink_for_company_opens_on_a_2_17_crm(monkeypatch, _stock_gate_rig):
    from modules.autocount.services.company_service import CompanyService

    monkeypatch.setattr(
        SorentoSink, "fetch_contract_detail",
        lambda self: SorentoContractInfo(version=ContractVersion(2, 17), entities=["ar_knockoffs"]),
    )
    db, company = _stock_gate_rig
    sink = CompanyService(db).sink_for_company(DEFAULT_TENANT_ID, company, KO)
    assert isinstance(sink, SorentoSink)
    assert sink.book is None


def test_sink_for_company_falls_back_to_logging_on_a_2_16_crm(monkeypatch, _stock_gate_rig):
    from modules.autocount.services.company_service import CompanyService

    monkeypatch.setattr(
        SorentoSink, "fetch_contract_detail",
        lambda self: SorentoContractInfo(version=ContractVersion(2, 16), entities=["ar_knockoffs"]),
    )
    db, company = _stock_gate_rig
    assert CompanyService(db).sink_for_company(DEFAULT_TENANT_ID, company, KO).name == SINK_LOGGING


def test_the_fingerprint_sweep_finds_a_document(monkeypatch):
    """`fetch_fingerprints` end to end: a row shaped like the sweep's own
    output yields that document's billing ref."""
    import contextlib

    from modules.autocount.sql_source import source as source_module
    from modules.autocount.sql_source.source import SqlDbSource

    query = PRESET.fingerprint_query
    aliases = re.findall(r" AS (\w+)(?:,| FROM)", query.split(" FROM (", 1)[0] + " FROM")
    row = dict(zip(aliases, ["IV:88213", 2, Decimal("2000"), datetime(2026, 4, 1), Decimal("2000")]))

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
    source.from_date = date(2023, 1, 1)
    source.key_columns = ["DocRef"]
    source.entity_type = KO
    source._identity_scope_cache = DB
    assert list(source.fetch_fingerprints()) == [f"{DB}:IV:88213"]
