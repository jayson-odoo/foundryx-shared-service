"""AR-DOCS-FEED-SS - every receivable document and what it paid (CRM contract 2.26).

UAC: `documentation/plans/autocount/ar-documents-acceptance-criteria.md`. This
file holds the gate, the registration, the record on the wire and the named
failures; the queries are in `test_autocount_ar_documents_queries.py`.
All codes, names and figures are made up.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import List

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from modules.autocount.canonical.documents import (
    AR_SNAPSHOT_ENTITY_TYPES,
    BILLING_DOCUMENT_ENTITY_TYPES,
    ENTITY_AR_DOCUMENTS,
    CanonicalArDocument,
    is_document_entity,
)
from modules.autocount.mapping import ENTITY_PROFILES, IdentityError, flat_source_ref
from modules.autocount.mapping_catalog import accepted_field_names
from modules.autocount.models import STAGED
from modules.autocount.presets import DOCUMENT_PRESETS
from modules.autocount.services.company_service import DOCUMENT_PREREQUISITES, CompanyService
from modules.autocount.services.etl_service import ETL_ENTITY_TYPES
from modules.autocount.services.sync_service import CANONICAL_MODELS, SyncService
from modules.autocount.sinks import SINK_LOGGING
from modules.autocount.sinks_sorento import (
    AR_DOCUMENTS_CONTRACT_VERSION,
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

AD = ENTITY_AR_DOCUMENTS


# 1. gate and registration

def test_the_gate_is_2_26_with_ar_documents_advertised():
    assert AR_DOCUMENTS_CONTRACT_VERSION == ContractVersion(2, 26)
    assert CONTRACT_GATED_ENTITIES[AD] == (ContractVersion(2, 26), "ar_documents")
    assert CompanyService._CONTRACT_GATE_REQUIRED_VERSIONS[AD] == ContractVersion(2, 26)


@pytest.mark.parametrize("version,entities,is_open", [
    ("2.25", ["ar_documents"], False),
    ("2.26", ["ar_documents"], True),
    ("2.26", ["ar_knockoffs"], False),
    ("2.30", ["ar_documents"], True),
    (None, ["ar_documents"], False),
])
def test_the_gate_at_each_version(version, entities, is_open):
    parsed = ContractVersion.parse(version) if version else None
    assert sorento_supports_entity(
        AD, contract_version=parsed, contract_entities=entities,
    ) is is_open


def test_registered_in_every_catalogue_ar_knockoffs_is():
    assert is_document_entity(AD) and AD in AR_SNAPSHOT_ENTITY_TYPES
    for catalogue in (ETL_ENTITY_TYPES, ENTITY_PROFILES, CANONICAL_MODELS, DOCUMENT_PRESETS,
                      DOCUMENT_PREREQUISITES, NO_DELETION_ENTITY_TYPES,
                      PUSH_REFUSES_LOGGING_FALLBACK):
        assert AD in catalogue
    assert CANONICAL_MODELS[AD] is CanonicalArDocument
    assert "as_of" not in accepted_field_names(AD)
    assert "source_ref" not in accepted_field_names(AD)


def test_pushed_after_every_billing_document():
    from modules.autocount.scheduler import sweep_order_key

    for entity_type in BILLING_DOCUMENT_ENTITY_TYPES:
        assert sweep_order_key(AD) > sweep_order_key(entity_type)


def test_never_on_the_seconds_queue(monkeypatch):
    from app.config import settings
    from modules.autocount.services.etl_service import seconds_cadence_allowed
    from modules.autocount.sync import _docs_queue_entity_types

    monkeypatch.setattr(settings, "autocount_docs_queue", "docs")
    assert seconds_cadence_allowed(AD, has_watermark=True) is False
    assert AD not in _docs_queue_entity_types()


# 2. identity

@pytest.mark.parametrize("doc_ref,expected", [
    ("IV:88213", f"{DB}:IV:88213"),
    ("CS:7", f"{DB}:CS:7"),
    ("DN:5", f"{DB}:DN:5"),
    ("CN:6", f"{DB}:CN:6"),
    ("OR:5001", f"{DB}:OR:5001"),
    (" or:0007 ", f"{DB}:OR:7"),
])
def test_the_ref_is_book_code_key(doc_ref, expected):
    assert flat_source_ref(
        {"DocRef": doc_ref}, database_name=DB, key_columns=["DocRef"], entity_type=AD,
    ) == expected


@pytest.mark.parametrize("doc_ref", ["XX:4", "OR:", "OR:12x", "88213", "OR:1:2", "OR:\u00b2"])
def test_a_bad_key_is_a_named_identity_error(doc_ref):
    with pytest.raises(IdentityError):
        flat_source_ref(
            {"DocRef": doc_ref}, database_name=DB, key_columns=["DocRef"], entity_type=AD,
        )


def test_no_database_name_is_an_identity_error():
    with pytest.raises(IdentityError):
        flat_source_ref(
            {"DocRef": "OR:1"}, database_name="", key_columns=["DocRef"], entity_type=AD,
        )


# 3. the record on the wire

def _payment(key: str = "1", **over) -> dict:
    return {
        "LineType": "payment", "LineRef": f"P:{key}", "LineKey": key,
        "Amount": Decimal("10000.00"), "ChequeNo": "000123", "PostDatedOn": None,
        "ReturnedOn": None, "Returned": "F", **over,
    }


def _match(key: str = "9001", **over) -> dict:
    return {
        "LineType": "match", "LineRef": f"M:{key}", "LineKey": key,
        "TargetKey": "IV:88213", "TargetKind": "invoice", "TargetDocNo": "IV-00001",
        "TargetDate": datetime(2026, 10, 3), "TargetAgentCode": "AGENT1",
        "MatchedOn": datetime(2026, 11, 12), "Cash": Decimal("6000.00"),
        "Discount": Decimal("0.00"), **over,
    }


def _row(**over) -> dict:
    return {
        "DocRef": "OR:5001", "Kind": "receipt", "DocNo": "OR-00001",
        "DocDate": datetime(2026, 11, 12), "ScopeDate": datetime(2026, 11, 12),
        "DebtorCode": "CUST-001", "Description": "Payment", "Cancelled": "F",
        "Debit": Decimal("0.00"), "Credit": Decimal("10000.00"),
        "Unapplied": Decimal("4000.00"), "SourceModified": datetime(2026, 11, 12, 9, 0, 0),
        "MatchCount": 1, "MatchCash": Decimal("6000.00"), "MatchDiscount": Decimal("0.00"),
        "ReturnedCount": 0, "LastModified": datetime(2026, 11, 12, 9, 0, 0),
        "_lines": [_payment(), _match()], **over,
    }


def _wire(**over) -> dict:
    mapped = _engine(AD).map_document(_row(**over))
    assert mapped.record is not None, mapped.errors
    return mapped.record.sink_payload()


def _failure(**over) -> str:
    mapped = _engine(AD).map_document(_row(**over))
    assert mapped.record is None
    assert mapped.errors
    return " | ".join(error.reason for error in mapped.errors)


def test_a_receipt_maps_to_the_exact_contract_record():
    before = datetime.now(timezone.utc)
    wire = _wire()
    as_of = datetime.fromisoformat(wire.pop("as_of"))
    assert as_of.utcoffset() == timedelta(hours=8)
    assert before - timedelta(seconds=1) <= as_of <= datetime.now(timezone.utc)
    assert wire == {
        "source_ref": f"{DB}:OR:5001", "kind": "receipt", "doc_no": "OR-00001",
        "doc_date": "2026-11-12", "debtor_code": "CUST-001", "description": "Payment",
        "cancelled": False, "debit": 0, "credit": 10000, "unapplied": 4000,
        "source_modified_at": "2026-11-12T09:00:00+08:00",
        "payments": [{
            "line_ref": "1", "amount": 10000, "cheque_no": "000123",
            "post_dated_on": None, "returned_on": None, "returned": False,
        }],
        "matches": [{
            "line_ref": "9001", "target_ref": f"{DB}:IV:88213", "target_kind": "invoice",
            "target_doc_no": "IV-00001", "target_date": "2026-10-03",
            "target_agent_code": "AGENT1", "matched_on": "2026-11-12",
            "cash": 6000, "discount": 0,
        }],
    }


@pytest.mark.parametrize("kind,doc_ref,debit,credit", [
    ("invoice", "IV:88213", "500.00", "0"),
    ("invoice", "CS:17", "500.00", "0"),
    ("debit_note", "DN:5", "500.00", "0"),
    ("credit_note", "CN:6", "0", "500.00"),
    ("receipt", "OR:5001", "0", "500.00"),
    ("refund", "RF:8", "500.00", "0"),
    ("contra", "CT:9", "0", "500.00"),
])
def test_one_record_per_kind_on_the_wire(kind, doc_ref, debit, credit):
    wire = _wire(Kind=kind, DocRef=doc_ref, Debit=Decimal(debit), Credit=Decimal(credit), _lines=[])
    assert wire["source_ref"] == f"{DB}:{doc_ref}" and wire["kind"] == kind
    assert (wire["debit"], wire["credit"]) == (float(debit), float(credit))
    assert wire["payments"] == [] and wire["matches"] == []


def test_any_other_kind_fails_the_record():
    assert "is not a receivable document kind" in _failure(Kind="journal", _lines=[])


def test_a_kind_that_does_not_fit_its_ref_fails_the_record():
    assert "does not fit" in _failure(Kind="invoice", _lines=[])


def test_a_cancelled_document_is_sent_flagged_with_no_matches():
    wire = _wire(Cancelled="T", _lines=[_payment()])
    assert wire["cancelled"] is True and wire["matches"] == []


def test_a_receipt_whose_cheque_came_back_keeps_its_line():
    wire = _wire(Credit=Decimal("0"), Unapplied=Decimal("0"), _lines=[
        _payment(Returned="T", ReturnedOn=datetime(2026, 11, 20)),
    ])
    assert wire["credit"] == 0 and wire["matches"] == []
    [line] = wire["payments"]
    assert line["returned"] is True and line["returned_on"] == "2026-11-20"
    assert line["amount"] == 10000


def test_a_partly_returned_receipt_that_adds_up_is_sent():
    wire = _wire(Credit=Decimal("7000"), Unapplied=Decimal("1000"), _lines=[
        _payment("1", Amount=Decimal("7000")),
        _payment("2", Amount=Decimal("3000"), Returned="T", ReturnedOn=datetime(2026, 11, 20)),
        _match(),
    ])
    assert [p["returned"] for p in wire["payments"]] == [False, True]


def test_the_paid_documents_salesperson_not_the_customers():
    """R25: the customer's own salesperson travels on no column at all, so a
    different default can never reach the wire."""
    wire = _wire(DebtorAgent="AGENT2")
    assert wire["matches"][0]["target_agent_code"] == "AGENT1"
    assert "AGENT2" not in json.dumps(wire)


def test_a_debit_note_paid_by_a_receipt_is_a_match_like_an_invoice():
    [match] = _wire(_lines=[_payment(), _match(TargetKey="DN:5", TargetKind="debit_note")])["matches"]
    assert match["target_ref"] == f"{DB}:DN:5" and match["target_kind"] == "debit_note"
    assert match["cash"] == 6000


def test_the_whole_match_list_is_sent_every_time():
    lines = [_payment(), _match("1", Cash=Decimal("4000")), _match("2", Cash=Decimal("6000"))]
    assert [m["line_ref"] for m in _wire(_lines=lines)["matches"]] == ["1", "2"]
    assert [m["line_ref"] for m in _wire(_lines=lines[:2])["matches"]] == ["1"]


def test_money_goes_to_the_cent():
    wire = _wire(Unapplied=Decimal("4000.0049"), _lines=[_payment(), _match(Cash=Decimal("5999.996"))])
    assert wire["unapplied"] == 4000 and wire["matches"][0]["cash"] == 6000


def test_the_staged_copy_rebuilds_the_same_record():
    record = _engine(AD).map_document(_row()).record
    again = CanonicalArDocument(**record.model_dump(mode="json"))
    assert again.sink_payload() == record.sink_payload()


# 4. named failures

@pytest.mark.parametrize("discount", ["0.01", "-5", "100"])
def test_a_discount_other_than_zero_fails_by_name(discount):
    reason = _failure(_lines=[_payment(), _match(Discount=Decimal(discount))])
    assert "discount" in reason and "9001" in reason


def test_cash_and_discount_are_never_added():
    # 6,000 cash + a discount would still be under the receipt's 10,000.
    assert "discount" in _failure(_lines=[_payment(), _match(Discount=Decimal("1"))])


def test_a_partly_returned_receipt_that_does_not_add_up_fails_by_name():
    reason = _failure(_lines=[
        _payment("1", Amount=Decimal("7000")),
        _payment("2", Amount=Decimal("3000"), Returned="T"),
    ])
    assert "returned" in reason and "10000" in reason and "7000" in reason


@pytest.mark.parametrize("cash,ok", [("10000.00", True), ("10000.01", True), ("10000.02", False)])
def test_cash_above_the_receipts_money(cash, ok):
    lines = [_payment(), _match(Cash=Decimal(cash))]
    if ok:
        assert _wire(_lines=lines)["matches"]
    else:
        assert "more than the receipt" in _failure(_lines=lines)


def test_a_receipt_match_below_zero_fails_by_name():
    assert "below 0" in _failure(_lines=[_payment(), _match(Cash=Decimal("-1"))])


def test_a_match_with_no_paid_document_fails_by_name():
    assert "paid document" in _failure(_lines=[_payment(), _match(TargetKey=None)])


def test_a_description_over_2000_characters_fails():
    assert _wire(Description="x" * 2000)["description"] == "x" * 2000
    assert "description" in _failure(Description="x" * 2001)


# 5. the sink

def test_posts_to_its_own_door_with_no_book():
    requests: List[httpx.Request] = []

    def handle(request):
        requests.append(request)
        return _ok(request)

    sink = SorentoSink(base_url="http://crm.example.test", api_key="k", entity_type=AD,
                       company_code="ABC", transport=httpx.MockTransport(handle))
    record = _engine(AD).map_document(_row()).record
    [result] = sink.write_batch([record], request_id="t")
    assert requests[0].url.path == "/api/v1/external/ingest/ar_documents"
    body = json.loads(requests[0].content)
    assert set(body) == {"companyCode", "records"}
    assert result.delivered is True


def _stage(db, company_id, rows):
    from app.models.background_job import JOB_RUNNING, BackgroundJob
    from modules.autocount.models import AcStagedRecord
    from modules.autocount.sync import AUTOCOUNT_SYNC

    job = BackgroundJob(
        tenant_id=DEFAULT_TENANT_ID, type=AUTOCOUNT_SYNC, status=JOB_RUNNING,
        payload_json={"companyId": company_id, "entityType": AD},
    )
    db.add(job)
    db.commit()
    staged = []
    for raw in rows:
        record = _engine(AD).map_document(raw).record
        staged.append(AcStagedRecord(
            tenant_id=DEFAULT_TENANT_ID, company_id=company_id, entity_type=AD, job_id=job.id,
            source_ref=record.source_ref, doc_no=record.doc_no, raw_json={"DocRef": raw["DocRef"]},
            canonical_json=record.model_dump(mode="json"), status=STAGED,
        ))
        db.add(staged[-1])
        db.commit()
    return job, staged


def _advertise(monkeypatch, version):
    parsed = ContractVersion.parse(version) if version else None
    monkeypatch.setattr(
        SorentoSink, "fetch_contract_detail",
        lambda self: SorentoContractInfo(version=parsed, entities=["ar_documents"]),
    )


@pytest.mark.parametrize("version", ["2.25", None])
def test_a_shut_gate_sends_nothing_and_leaves_rows_staged(monkeypatch, _stock_gate_rig, version):
    _advertise(monkeypatch, version)
    db, company = _stock_gate_rig
    assert CompanyService(db).sink_for_company(DEFAULT_TENANT_ID, company, AD).name == SINK_LOGGING
    job, [row] = _stage(db, company.id, [_row()])
    summary = SyncService(db).auto_push(DEFAULT_TENANT_ID, company.id, AD, job_id=job.id)
    assert summary["errorCode"] == "CONTRACT_GATE"
    db.refresh(row)
    assert row.status == STAGED


def _mixed(db, company_id):
    return _stage(db, company_id, [
        _row(DocRef="IV:1", Kind="invoice", _lines=[]),
        _row(DocRef="OR:2", _lines=[]),
        _row(DocRef="CN:3", Kind="credit_note", _lines=[]),
        _row(DocRef="RF:4", Kind="refund", _lines=[]),
    ])


@pytest.mark.parametrize("door", ["auto_push", "approve"])
def test_receipts_and_refunds_are_pushed_before_the_other_kinds(monkeypatch, _stock_gate_rig, door):
    from app.models.background_job import JOB_NEEDS_REVIEW

    _advertise(monkeypatch, "2.26")
    sent: List[str] = []

    def write_batch(self, records, *, request_id, on_chunk=None):
        sent.extend(record.kind for record in records)
        raise RuntimeError("stop after the order is known")

    monkeypatch.setattr(SorentoSink, "write_batch", write_batch)
    db, company = _stock_gate_rig
    job, _ = _mixed(db, company.id)
    if door == "auto_push":
        SyncService(db).auto_push(DEFAULT_TENANT_ID, company.id, AD, job_id=job.id)
    else:
        job.status = JOB_NEEDS_REVIEW
        db.commit()
        with pytest.raises(Exception):
            SyncService(db).approve(DEFAULT_TENANT_ID, job.id, actor_user_id="user-1")
    assert set(sent[:2]) == {"receipt", "refund"} and set(sent[2:]) == {"invoice", "credit_note"}


def test_a_backlog_over_the_limit_offers_receipts_and_refunds_first(_stock_gate_rig):
    from modules.autocount.repositories.autocount_repository import StagedRecordRepository
    from modules.autocount.sync import AUTOCOUNT_SYNC

    db, company = _stock_gate_rig
    _mixed(db, company.id)
    rows = StagedRecordRepository(db).list_pending_for_entity(
        DEFAULT_TENANT_ID, company.id, AD, job_type=AUTOCOUNT_SYNC, limit=2)
    assert {row.canonical_json["kind"] for row in rows} == {"receipt", "refund"}


# 6. nothing real in the output

def test_the_output_names_no_host():
    assert "example.test" not in json.dumps(_wire())
