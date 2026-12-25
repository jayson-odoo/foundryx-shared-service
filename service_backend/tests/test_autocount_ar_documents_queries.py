"""AR-DOCS-FEED-SS - the receivable documents queries, run for real.

A made-up AutoCount book holds only the columns crew confirmed, so a query
naming any other column fails here. The preset's own SQL runs end to end (fetch,
map, stage) on SQLite in CI; set `AR_DOCUMENTS_MSSQL_URL` to a THROWAWAY local SQL
Server (never a live book) to run the same tests on the real dialect:

    AR_DOCUMENTS_MSSQL_URL=mssql+pymssql://sa:<pw>@127.0.0.1:14333/master pytest <this file>
"""
from __future__ import annotations

import dataclasses
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Optional

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

from app.jobs.service import JobService
from app.models import DEFAULT_TENANT_ID
from app.models.background_job import JOB_DONE, JOB_NEEDS_REVIEW
from app.models.connection import Connection
from app.secrets import encrypt_secret
from modules.autocount.canonical.documents import ENTITY_AR_DOCUMENTS, CanonicalArDocument
from modules.autocount.mapping import SCOPE_HEADER, SCOPE_LINE
from modules.autocount.models import (
    ETL_STATUS_ACTIVE,
    RUN_MODE_INCREMENTAL,
    RUN_MODE_MANUAL,
    RUN_MODE_RECONCILE,
    SOURCE_IMPL_SQL_DB,
    STAGED_FAILED,
    AcEntityConfig,
    AcFieldMapping,
    AcStagedRecord,
    AcSyncRun,
    AcWatermark,
)
from modules.autocount.presets import DOCUMENT_PRESETS
from modules.autocount.sql_source.guard import assert_select_only
from modules.autocount.sql_source.runtime import RUNTIME
from modules.autocount.sync import AUTOCOUNT_SYNC

from tests.test_autocount_line_fingerprint_sweep import _api_company

AD = ENTITY_AR_DOCUMENTS
PRESET = DOCUMENT_PRESETS[AD]
MSSQL_URL = os.environ.get("AR_DOCUMENTS_MSSQL_URL", "")
if MSSQL_URL and sa.engine.make_url(MSSQL_URL).host not in ("127.0.0.1", "localhost"):
    # These tests drop and create databases.
    raise RuntimeError("AR_DOCUMENTS_MSSQL_URL must be a throwaway server on this machine")
BOOKS = ("BOOK_A", "BOOK_B")

_KO = ("KnockOffKey bigint, DocKey bigint, KnockOffDocType varchar(10), KnockOffDocKey bigint, "
       "Amount decimal(19, 2), GainLossDate datetime")
_HEAD = ("DocKey bigint, DocNo varchar(30), DebtorCode varchar(12), DocDate datetime, "
         "Description varchar(80)")
_TAIL = ("Cancelled varchar(1), DocStatus varchar(1), LastModified datetime")
_BILL = "SourceType varchar(10), SourceKey bigint"
TABLES: Dict[str, str] = {
    "ARInvoice": f"{_HEAD}, SalesAgent varchar(12), NetTotal decimal(19, 2), LocalNetTotal decimal(19, 2), "
                 f"Outstanding decimal(19, 2), {_TAIL}, {_BILL}",
    "ARDN": f"{_HEAD}, SalesAgent varchar(12), NetTotal decimal(19, 2), LocalNetTotal decimal(19, 2), "
            f"Outstanding decimal(19, 2), {_TAIL}, {_BILL}",
    "ARCN": f"{_HEAD}, NetTotal decimal(19, 2), LocalNetTotal decimal(19, 2), "
            f"KnockOffAmt decimal(19, 2), RefundAmt decimal(19, 2), {_TAIL}, {_BILL}",
    "ARPayment": f"{_HEAD}, PaymentAmt decimal(19, 2), "
                 f"LocalPaymentAmt decimal(19, 2), KnockOffAmt decimal(19, 2), "
                 f"LocalUnappliedAmount decimal(19, 2), RefundAmt decimal(19, 2), {_TAIL}",
    "ARPaymentDTL": "DtlKey bigint, DocKey bigint, Seq int, ChequeNo varchar(20), "
                    "LocalPaymentAmt decimal(19, 2), IsRCHQ varchar(1), RCHQDate datetime",
    "ARRefund": f"{_HEAD}, PaymentAmt decimal(19, 2), LocalPaymentAmt decimal(19, 2), "
                f"KnockOffAmt decimal(19, 2), {_TAIL}",
    "ARRefundDTL": "DtlKey bigint, DocKey bigint, Seq int, ChequeNo varchar(20), "
                   "LocalPaymentAmt decimal(19, 2), IsRCHQ varchar(1), RCHQDate datetime",
    "ARAPContra": f"{_HEAD}, NetTotal decimal(19, 2), ARLocalNetTotal decimal(19, 2), "
                  f"ARKnockOffAmt decimal(19, 2), {_TAIL}",
    "ARPaymentKnockOff": f"{_KO}, DiscountAmt decimal(19, 2)",
    "ARRefundKnockOff": _KO,
    "ARCNKnockOff": _KO,
    "ARContraKnockOff": _KO,
    "IV": "DocKey bigint, SalesAgent varchar(12), LastModified datetime",
    "DN": "DocKey bigint, SalesAgent varchar(12), LastModified datetime",
    "CN": "DocKey bigint, SalesAgent varchar(12), LastModified datetime",
    "CS": "DocKey bigint, DocNo varchar(30), DocDate datetime, Cancelled varchar(1), "
          "SalesAgent varchar(12), LastModified datetime",
    "Debtor": "AccNo varchar(12), SalesAgent varchar(12)",
}
OLD, NEW = "2026-11-12 00:00:00", "2026-11-12 09:00:00"


def _portable(sql: str, book: str) -> str:
    """The preset's text on SQLite: no three-part names, and the few T-SQL
    spellings SQLite lacks, one to one (as the knock-off null-key test does)."""
    if MSSQL_URL:
        return sql.replace("{database}", book)
    sql = sql.replace("{database}.dbo.", "")
    sql = re.sub(r"CAST\('(\d{4}-\d\d-\d\d)' AS datetime\)", r"'\1 00:00:00'", sql)
    sql = re.sub(r"\bLEFT\((CAST\(:doc_key AS nvarchar\(40\)\)), (\d+)\)", r"substr(\1, 1, \2)", sql)
    sql = re.sub(r"DATEDIFF\(day, '2000-01-01', ([\w.]+)\)",
                 r"CAST(julianday(\1) - julianday('2000-01-01') AS integer)", sql)
    return sql.replace("SUBSTRING(", "substr(").replace("NOT LIKE '%[^0-9]%'", "NOT GLOB '*[^0-9]*'")


class _Book:
    """A made-up book, one receipt paying one invoice, plus one of every kind."""

    def __init__(self, name: str):
        self.name = name
        if MSSQL_URL:
            master = sa.create_engine(MSSQL_URL, isolation_level="AUTOCOMMIT")
            with master.connect() as conn:
                conn.exec_driver_sql(f"IF DB_ID('{name}') IS NOT NULL BEGIN ALTER DATABASE {name} "
                                     f"SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE {name} END")
                conn.exec_driver_sql(f"CREATE DATABASE {name}")
            master.dispose()
            self.engine = sa.create_engine(sa.engine.make_url(MSSQL_URL).set(database=name))
        else:
            self.engine = sa.create_engine(
                "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        with self.engine.begin() as conn:
            for table, columns in TABLES.items():
                conn.exec_driver_sql(f"CREATE TABLE {table} ({columns})")
        self.invoice(1, sold=88213, total=6000, open_=0)
        self.debit_note(2, sold=5, total=300, open_=300)
        self.credit_note(3, sold=6, total=200, matched=200)
        self.match("ARCNKnockOff", 9003, 3, "RD", 2, 200)
        self.receipt(5001, amount=10000, matched=6000)
        self.match("ARPaymentKnockOff", 9001, 5001, "RI", 1, 6000)
        self.add("ARRefund", DocKey=8, DocNo="RF-00001", DebtorCode="CUST-001", DocDate=OLD,
                 PaymentAmt=1000, LocalPaymentAmt=1000, KnockOffAmt=1000, Cancelled="F",
                 LastModified=NEW)
        self.payment_line("ARRefundDTL", 81, 8, 1000)
        self.match("ARRefundKnockOff", 9008, 8, "RP", 5001, 1000)
        self.add("ARAPContra", DocKey=9, DocNo="CT-00001", DebtorCode="CUST-001", DocDate=OLD,
                 Description="Set off", NetTotal=50, ARLocalNetTotal=50, ARKnockOffAmt=50,
                 Cancelled="F", LastModified=NEW)
        self.match("ARContraKnockOff", 9009, 9, "RD", 2, 50)
        self.add("Debtor", AccNo="CUST-001", SalesAgent="AGENT2")

    def sql(self, text: str, **params):
        with self.engine.begin() as conn:
            conn.execute(sa.text(text), params)

    def add(self, table: str, **row):
        self.sql(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join(':' + c for c in row)})", **row)

    def invoice(self, key, *, sold: Optional[int], total, open_, day=OLD, table="ARInvoice",
                code="IV", modified=NEW, billed=True, **over):
        self.add(table, **{**dict(
            DocKey=key, DocNo=f"{code}-{key:05d}", DebtorCode="CUST-001", DocDate=day,
            SalesAgent="AGENT1", NetTotal=total, LocalNetTotal=total, Outstanding=open_,
            Cancelled="F", LastModified=modified, SourceType=code if sold else None,
            SourceKey=sold), **over})
        if sold and billed:
            self.add(over.get("SourceType", code), DocKey=sold, SalesAgent="AGENT1", LastModified=NEW)

    def debit_note(self, key, **kwargs):
        self.invoice(key, table="ARDN", code="DN", **kwargs)

    def credit_note(self, key, *, sold, total, matched, billed=True, **over):
        self.add("ARCN", **{**dict(
            DocKey=key, DocNo=f"CN-{key:05d}", DebtorCode="CUST-001", DocDate=OLD, NetTotal=total,
            LocalNetTotal=total, KnockOffAmt=matched, RefundAmt=0, Cancelled="F", LastModified=NEW,
            SourceType="CN" if sold else None, SourceKey=sold), **over})
        if sold and billed:
            self.add("CN", DocKey=sold, SalesAgent="AGENT1", LastModified=NEW)

    def receipt(self, key, *, amount, matched, day=OLD, lines=None, **over):
        self.add("ARPayment", **{**dict(
            DocKey=key, DocNo=f"OR-{key:05d}", DebtorCode="CUST-001", DocDate=day,
            Description="Payment", PaymentAmt=amount, LocalPaymentAmt=amount, KnockOffAmt=matched,
            LocalUnappliedAmount=amount - matched, RefundAmt=0, Cancelled="F", LastModified=NEW),
            **over})
        for n, value in enumerate(lines or [amount], start=1):
            self.payment_line("ARPaymentDTL", key * 10 + n, key, value)

    def payment_line(self, table, key, doc_key, amount):
        self.add(table, DtlKey=key, DocKey=doc_key, Seq=1, ChequeNo="000123",
                 LocalPaymentAmt=amount, IsRCHQ="F")

    def match(self, table, key, payer, kind, target, amount, on=OLD, **over):
        self.add(table, KnockOffKey=key, DocKey=payer, KnockOffDocType=kind, KnockOffDocKey=target,
                 Amount=amount, GainLossDate=on, **over)


class _Rig:
    def __init__(self, session_factory, book: str):
        self.db = session_factory()
        self.book = _Book(book)
        self.company = _api_company(self.db, database=book)
        row = Connection(
            tenant_id=DEFAULT_TENANT_ID, provider="sql_database", type="erp", name=f"Source {book}",
            config_json={"dbType": "mssql" if MSSQL_URL else "postgresql", "host": "sql.example.test",
                         "port": "1433", "database": book, "username": "readonly"},
            credentials_json=encrypt_secret({"password": "not-a-real-one"}), is_active=True)
        self.db.add(row)
        self.db.commit()
        RUNTIME.put_engine(row.id, self.book.engine)
        with self.book.engine.connect() as conn:
            columns = list(conn.execute(sa.text(_portable(PRESET.header_query, book))).keys())
        self.db.add(AcEntityConfig(
            tenant_id=DEFAULT_TENANT_ID, company_id=self.company.id, entity_type=AD,
            source_impl=SOURCE_IMPL_SQL_DB, etl_status=ETL_STATUS_ACTIVE, result_columns=columns,
            source_config={
                "connectionId": row.id, "query": _portable(PRESET.header_query, book),
                "lineQuery": _portable(PRESET.line_query, book),
                "fingerprintQuery": _portable(PRESET.fingerprint_query, book),
                "keyColumns": list(PRESET.key_columns), "watermarkColumn": PRESET.watermark_column,
                "comparedColumns": [], "fromDate": PRESET.from_date,
                "docDateColumn": PRESET.doc_date_column, "incrementalMinutes": 60,
                "reconcileMode": "dailyAt", "reconcileAt": "02:00"}))
        for scope, fields in ((SCOPE_HEADER, PRESET.header), (SCOPE_LINE, PRESET.line)):
            for spec in fields:
                self.db.add(AcFieldMapping(
                    tenant_id=DEFAULT_TENANT_ID, company_id=self.company.id, entity_type=AD,
                    scope=scope, source_path=spec.source_path, canonical_field=spec.canonical_field,
                    transform=spec.transform, is_required=spec.required, is_enabled=True))
        self.db.commit()

    def run(self, mode: str = RUN_MODE_MANUAL):
        # The full line check every time: the task has no DocKey key to window on.
        self.db.expire_all()
        mark = self.db.query(AcWatermark).filter(AcWatermark.company_id == self.company.id).first()
        if mark is not None and mark.last_fingerprint_sweep_at is not None:
            mark.last_fingerprint_sweep_at = datetime.now(timezone.utc) - timedelta(hours=2)
            self.db.commit()
        self.job = JobService(self.db).create_and_enqueue(
            type=AUTOCOUNT_SYNC, tenant_id=DEFAULT_TENANT_ID,
            payload={"companyId": self.company.id, "entityType": AD, "mode": mode})
        self.db.refresh(self.job)
        assert self.job.status in (JOB_DONE, JOB_NEEDS_REVIEW), (self.job.error, self.job.logs_json)
        self.result = self.job.result_json or {}
        self.run_row = self.db.query(AcSyncRun).filter(AcSyncRun.job_id == self.job.id).one()
        return self.staged()

    def rows(self):
        return self.db.query(AcStagedRecord).filter(AcStagedRecord.job_id == self.job.id).all()

    def staged(self) -> Dict[str, dict]:
        out = {}
        for row in self.rows():
            if row.canonical_json:
                wire = CanonicalArDocument(**row.canonical_json).sink_payload()
                book, _, ref = wire["source_ref"].partition(":")
                assert book == self.book.name
                out[ref] = wire
        return out

    def failures(self) -> str:
        return " | ".join(str(row.errors_json) for row in self.rows() if row.status == STAGED_FAILED)

    def settle(self):
        """First load, then one line check that only seeds: nothing is left to send."""
        self.run()
        self.run(RUN_MODE_INCREMENTAL)
        assert self.run(RUN_MODE_INCREMENTAL) == {}

    def close(self):
        self.db.close()
        RUNTIME.dispose_all()


@pytest.fixture
def make_rig(session_factory, monkeypatch):
    rigs = []

    def make(book: str = BOOKS[0]) -> _Rig:
        monkeypatch.setitem(DOCUMENT_PRESETS, AD, dataclasses.replace(
            PRESET, left_out_query=_portable(PRESET.left_out_query, book)))
        rigs.append(_Rig(session_factory, book))
        return rigs[-1]

    yield make
    for rig in rigs:
        rig.close()


@pytest.fixture
def rig(make_rig):
    return make_rig()


# 1. every kind, both books

@pytest.mark.parametrize("book", BOOKS)
def test_one_record_of_every_kind_from_the_real_queries(make_rig, book):
    rig = make_rig(book)
    sent = rig.run()
    assert rig.failures() == ""
    money = {ref: (r["kind"], r["debit"], r["credit"], r["unapplied"]) for ref, r in sent.items()}
    assert money == {
        "IV:88213": ("invoice", 6000, 0, 0),
        "DN:5": ("debit_note", 300, 0, 300),
        "CN:6": ("credit_note", 0, 200, 0),
        "OR:5001": ("receipt", 0, 10000, 4000),
        "RF:8": ("refund", 1000, 0, 0),
        "CT:9": ("contra", 0, 50, 0),
    }
    targets = {ref: [(m["target_ref"], m["target_kind"], m["cash"]) for m in r["matches"]]
               for ref, r in sent.items()}
    assert targets == {
        "IV:88213": [], "DN:5": [],
        "CN:6": [(f"{book}:DN:5", "debit_note", 200)],
        "OR:5001": [(f"{book}:IV:88213", "invoice", 6000)],
        "RF:8": [(f"{book}:OR:5001", "receipt", 1000)],
        "CT:9": [(f"{book}:DN:5", "debit_note", 50)],
    }


def test_the_receipt_carries_its_payment_line_and_its_match(rig):
    receipt = rig.run()["OR:5001"]
    assert receipt["payments"] == [{
        "line_ref": "50011", "amount": 10000, "cheque_no": "000123", "post_dated_on": None,
        "returned_on": None, "returned": False}]
    assert receipt["matches"] == [{
        "line_ref": "9001", "target_ref": "BOOK_A:IV:88213", "target_kind": "invoice",
        "target_doc_no": "IV-00001", "target_date": "2026-11-12", "target_agent_code": "AGENT1",
        "matched_on": "2026-11-12", "cash": 6000, "discount": 0}]
    assert receipt["description"] == "Payment" and receipt["doc_date"] == "2026-11-12"
    assert receipt["source_modified_at"] == "2026-11-12T09:00:00+08:00"


def test_the_salesperson_is_the_paid_invoices_never_the_customers(rig):
    # The customer's own salesperson in this book is AGENT2 (owner R25).
    sent = rig.run()
    agents = {m["target_agent_code"] for r in sent.values() for m in r["matches"]}
    assert agents == {"AGENT1", None}  # a receipt being refunded has no salesperson


def test_a_refund_of_a_credit_note(rig):
    rig.book.match("ARRefundKnockOff", 9010, 8, "RC", 3, 5)
    match = [m for m in rig.run()["RF:8"]["matches"] if m["line_ref"] == "9010"]
    assert match[0]["target_ref"] == "BOOK_A:CN:6" and match[0]["target_kind"] == "credit_note"
    assert match[0]["target_agent_code"] == "AGENT1"


def test_a_document_with_no_billing_document_uses_its_receivable_key(rig):
    rig.book.invoice(70, sold=None, total=900, open_=0, DocNo="OPENING", SalesAgent=None)
    rig.book.credit_note(71, sold=None, total=40, matched=0, DocNo="OPENING")
    rig.book.receipt(5002, amount=900, matched=900)
    rig.book.match("ARPaymentKnockOff", 9020, 5002, "RI", 70, 900)
    sent = rig.run()
    assert (sent["RI:70"]["doc_no"], sent["RI:70"]["kind"]) == ("OPENING", "invoice")
    assert (sent["RC:71"]["doc_no"], sent["RC:71"]["kind"]) == ("OPENING", "credit_note")
    [match] = sent["OR:5002"]["matches"]
    assert match["target_ref"] == "BOOK_A:RI:70" and match["target_agent_code"] is None


def test_a_billing_document_the_book_no_longer_holds_is_not_named(rig):
    # `SourceKey` alone would send a ref no billing push ever uses.
    rig.book.invoice(75, sold=404, total=30, open_=0, billed=False)
    rig.book.credit_note(76, sold=405, total=30, matched=30, billed=False)
    rig.book.match("ARCNKnockOff", 9070, 76, "RI", 75, 30)
    sent = rig.run()
    assert not {"IV:404", "CN:405"} & set(sent) and "RI:75" in sent
    [match] = sent["RC:76"]["matches"]
    assert match["target_ref"] == "BOOK_A:RI:75"
    assert match["target_agent_code"] == "AGENT1"  # the receivable row's own


def test_every_kind_carries_its_own_description(rig):
    for table in ("ARInvoice", "ARDN", "ARCN", "ARRefund"):
        rig.book.sql(f"UPDATE {table} SET Description = '{table}'")
    said = {r["kind"]: r["description"] for r in rig.run().values()}
    assert said == {"invoice": "ARInvoice", "debit_note": "ARDN", "credit_note": "ARCN",
                    "refund": "ARRefund", "receipt": "Payment", "contra": "Set off"}


def test_a_receipts_unapplied_is_the_stored_figure_never_worked_out(rig):
    rig.book.sql("UPDATE ARPayment SET LocalUnappliedAmount = 1234")
    assert rig.run()["OR:5001"]["unapplied"] == 1234


def test_a_credit_notes_unapplied_leaves_out_matches_and_refunds(rig):
    rig.book.credit_note(77, sold=177, total=100, matched=30, RefundAmt=20)
    assert rig.run()["CN:177"]["unapplied"] == 50


def test_a_cash_sales_invoice_uses_the_cash_sale_ref(rig):
    rig.book.invoice(72, sold=17, total=10, open_=10, SourceType="CS")
    assert rig.run()["CS:17"]["kind"] == "invoice"


# 2. cancelled, returned, refused

@pytest.mark.parametrize("table,ref", [
    ("ARInvoice", "IV:88213"), ("ARDN", "DN:5"), ("ARCN", "CN:6"), ("ARPayment", "OR:5001"),
    ("ARRefund", "RF:8"), ("ARAPContra", "CT:9"),
])
def test_a_cancelled_document_is_sent_flagged(rig, table, ref):
    rig.book.sql(f"UPDATE {table} SET Cancelled = 'T'")
    assert rig.run()[ref]["cancelled"] is True


@pytest.mark.parametrize("table,ref", [
    ("ARInvoice", "IV:88213"), ("ARDN", "DN:5"), ("ARCN", "CN:6"), ("ARPayment", "OR:5001"),
    ("ARRefund", "RF:8"), ("ARAPContra", "CT:9"),
])
def test_a_draft_is_not_a_document_yet(rig, table, ref):
    rig.book.sql(f"UPDATE {table} SET DocStatus = 'D'")
    assert ref not in rig.run()


def test_a_returned_cheque_keeps_its_line(rig):
    rig.book.receipt(5004, amount=0, matched=0, lines=[700])
    rig.book.sql("UPDATE ARPaymentDTL SET IsRCHQ = 'T', RCHQDate = '2026-11-20' WHERE DocKey = 5004")
    receipt = rig.run()["OR:5004"]
    assert receipt["credit"] == 0 and receipt["matches"] == []
    assert receipt["payments"][0]["returned"] is True
    assert receipt["payments"][0]["returned_on"] == "2026-11-20"
    assert receipt["payments"][0]["amount"] == 700


def test_named_failures_stop_that_record_only(rig):
    rig.book.receipt(5005, amount=1000, matched=0, lines=[700, 300])
    rig.book.sql("UPDATE ARPaymentDTL SET IsRCHQ = 'T' WHERE DtlKey = 50052")
    rig.book.receipt(5006, amount=10, matched=10)
    rig.book.match("ARPaymentKnockOff", 9030, 5006, "RI", 1, 9, DiscountAmt=1)
    rig.book.receipt(5007, amount=10, matched=10)
    rig.book.match("ARPaymentKnockOff", 9031, 5007, "RI", 1, 11)
    rig.book.receipt(5008, amount=10, matched=10)
    rig.book.match("ARPaymentKnockOff", 9032, 5008, "RI", 404, 10)
    sent = rig.run()
    assert not {"OR:5005", "OR:5006", "OR:5007", "OR:5008"} & set(sent)
    assert "OR:5001" in sent
    named = rig.failures()
    for words in ("not the sum of the other lines", "discount of 1", "more than the receipt",
                  "names no paid document"):
        assert words in named, words


def test_a_match_in_another_currency_is_refused_by_name(rig):
    rig.book.invoice(73, sold=74, total=100, open_=0, LocalNetTotal=440)
    rig.book.receipt(5009, amount=440, matched=100)
    rig.book.match("ARPaymentKnockOff", 9040, 5009, "RI", 73, 100)
    sent = rig.run()
    assert "OR:5009" not in sent and "another currency" in rig.failures()


# 3. which documents

def test_nothing_before_july_2024_except_what_was_open_that_day(rig):
    old, after = "2024-06-30 00:00:00", "2024-07-01 00:00:00"
    long_ago = "2024-06-30 08:00:00"
    book = rig.book
    book.invoice(20, sold=120, total=10, open_=10, day=old, modified=long_ago)     # still open now
    book.invoice(21, sold=121, total=10, open_=0, day=old, modified=long_ago)      # paid after
    book.receipt(5020, amount=10, matched=10, day=after)
    book.match("ARPaymentKnockOff", 9050, 5020, "RI", 21, 10, on=after)
    book.invoice(22, sold=122, total=10, open_=0, day=old, modified=long_ago)      # paid before
    book.receipt(5021, amount=10, matched=10, day=old, LastModified=long_ago)      # used up before
    book.match("ARPaymentKnockOff", 9051, 5021, "RI", 22, 10, on=old)
    book.receipt(5022, amount=10, matched=0, day=old, LastModified=long_ago)       # money still free
    book.invoice(23, sold=123, total=10, open_=10, day=old, modified=long_ago, Cancelled="T")
    book.receipt(5023, amount=10, matched=10, day=old, LastModified=long_ago)      # used after
    book.match("ARPaymentKnockOff", 9052, 5023, "RI", 21, 10, on=after)
    book.invoice(24, sold=124, total=10, open_=10, day=old, modified=after, Cancelled="T")
    sent = rig.run()
    before = {ref for ref, r in sent.items() if r["doc_date"] < "2024-07-01"}
    assert before == {"IV:120", "IV:121", "OR:5022", "OR:5023", "IV:124"}
    assert sent["IV:121"]["doc_date"] == "2024-06-30"  # its own date, never the floor


# 4. resend

def test_an_unchanged_book_sends_nothing(rig):
    rig.settle()


def test_a_new_match_alone_resends_the_whole_list(rig):
    rig.settle()
    rig.book.match("ARPaymentKnockOff", 9060, 5001, "RD", 2, 100)
    sent = rig.run(RUN_MODE_INCREMENTAL)
    assert set(sent) == {"OR:5001"}
    assert [m["line_ref"] for m in sent["OR:5001"]["matches"]] == ["9001", "9060"]


def test_a_match_removed_resends_without_it(rig):
    rig.settle()
    rig.book.sql("DELETE FROM ARPaymentKnockOff WHERE KnockOffKey = 9001")
    sent = rig.run(RUN_MODE_INCREMENTAL)
    assert set(sent) == {"OR:5001"} and sent["OR:5001"]["matches"] == []


def test_a_match_moved_to_another_document_for_the_same_amount_resends(rig):
    rig.settle()
    rig.book.sql("UPDATE ARPaymentKnockOff SET KnockOffDocType = 'RD', KnockOffDocKey = 2")
    sent = rig.run(RUN_MODE_INCREMENTAL)
    assert sent["OR:5001"]["matches"][0]["target_ref"] == "BOOK_A:DN:5"


@pytest.mark.parametrize("statement,ref", [
    ("UPDATE ARPaymentDTL SET IsRCHQ = 'T'", "OR:5001"),
    ("UPDATE ARPaymentDTL SET RCHQDate = '2026-11-20'", "OR:5001"),
    ("UPDATE ARPaymentDTL SET LocalPaymentAmt = 9999", "OR:5001"),
    ("INSERT INTO ARPaymentDTL (DtlKey, DocKey, LocalPaymentAmt) VALUES (50019, 5001, 0)", "OR:5001"),
    ("UPDATE ARPaymentKnockOff SET GainLossDate = '2026-11-20'", "OR:5001"),
    ("UPDATE ARPayment SET LocalUnappliedAmount = 1", "OR:5001"),
    ("UPDATE ARInvoice SET Outstanding = 1", "IV:88213"),
    ("UPDATE ARPayment SET Cancelled = 'T'", "OR:5001"),
])
def test_a_change_with_no_new_modified_date_resends(rig, statement, ref):
    rig.settle()
    rig.book.sql(statement)
    assert ref in rig.run(RUN_MODE_INCREMENTAL)


@pytest.mark.parametrize("statement", [
    "UPDATE ARPaymentKnockOff SET Amount = CASE KnockOffKey WHEN 9001 THEN 2000 ELSE 6000 END",
    "UPDATE ARPaymentKnockOff SET KnockOffDocKey = CASE KnockOffKey WHEN 9080 THEN 1 ELSE 80 END",
    "UPDATE ARPaymentKnockOff SET GainLossDate = CASE KnockOffKey WHEN 9001 "
    "THEN '2026-11-13 00:00:00' WHEN 9080 THEN '2026-11-12 00:00:00' ELSE '2026-11-14 00:00:00' END",
])
def test_two_matches_that_trade_places_resend(rig, statement):
    # Count, sums, key sums and first and last day all stay the same.
    rig.book.invoice(80, sold=180, total=5000, open_=0)
    rig.book.match("ARPaymentKnockOff", 9080, 5001, "RI", 80, 2000, on="2026-11-13 00:00:00")
    rig.book.match("ARPaymentKnockOff", 9081, 5001, "RI", 80, 0, on="2026-11-14 00:00:00")
    if "Amount =" in statement:
        rig.book.sql("DELETE FROM ARPaymentKnockOff WHERE KnockOffKey = 9081")
    rig.settle()
    rig.book.sql(statement)
    assert "OR:5001" in rig.run(RUN_MODE_INCREMENTAL)


def test_a_returned_mark_moved_to_another_line_resends(rig):
    rig.book.receipt(5040, amount=100, matched=0, lines=[100, 100])
    rig.book.sql("UPDATE ARPaymentDTL SET IsRCHQ = 'T' WHERE DtlKey = 50401")
    rig.settle()
    rig.book.sql("UPDATE ARPaymentDTL SET IsRCHQ = CASE DtlKey WHEN 50402 THEN 'T' ELSE 'F' END "
                 "WHERE DocKey = 5040")
    sent = rig.run(RUN_MODE_INCREMENTAL)
    assert [line["returned"] for line in sent["OR:5040"]["payments"]] == [False, True]


@pytest.mark.parametrize("closing", ["settled elsewhere", "cheque returned", "matched back-dated"])
def test_an_older_document_already_sent_is_resent_when_it_closes(rig, closing):
    # It leaves the July 2024 scope the moment it closes; the CRM still holds it.
    june = "2024-06-20 00:00:00"
    rig.book.invoice(20, sold=120, total=10, open_=10, day=june, modified=june)
    rig.book.receipt(5022, amount=10, matched=0, day=june, LastModified=june)
    rig.settle()
    if closing == "settled elsewhere":
        rig.book.sql("UPDATE ARInvoice SET Outstanding = 0 WHERE DocKey = 20")
        expected = {"IV:120"}
    elif closing == "cheque returned":
        rig.book.sql("UPDATE ARPayment SET PaymentAmt = 0, LocalPaymentAmt = 0, "
                     "LocalUnappliedAmount = 0 WHERE DocKey = 5022")
        rig.book.sql("UPDATE ARPaymentDTL SET IsRCHQ = 'T' WHERE DocKey = 5022")
        expected = {"OR:5022"}
    else:
        rig.book.sql("UPDATE ARPayment SET LocalUnappliedAmount = 0 WHERE DocKey = 5022")
        rig.book.sql("UPDATE ARInvoice SET Outstanding = 0 WHERE DocKey = 20")
        rig.book.match("ARPaymentKnockOff", 9950, 5022, "RI", 20, 10, on=june)
        expected = {"IV:120", "OR:5022"}
    sent = rig.run(RUN_MODE_INCREMENTAL)
    assert set(sent) == expected
    assert all(record["unapplied"] == 0 for record in sent.values())
    if "OR:5022" in sent:  # with its lines, not the header alone
        assert len(sent["OR:5022"]["payments"]) == 1
        assert len(sent["OR:5022"]["matches"]) == (closing == "matched back-dated")
    assert rig.run(RUN_MODE_RECONCILE) == {}
    assert not [row for row in rig.rows() if row.op == "delete"]


def test_an_older_document_that_closes_before_its_first_line_check_is_resent(rig):
    # The first line check would store the closed state as the starting point.
    june = "2024-06-20 00:00:00"
    rig.book.invoice(20, sold=120, total=10, open_=10, day=june, modified=june)
    assert rig.run()["IV:120"]["unapplied"] == 10
    rig.book.sql("UPDATE ARInvoice SET Outstanding = 0 WHERE DocKey = 20")
    rig.run(RUN_MODE_INCREMENTAL)
    sent = rig.run(RUN_MODE_RECONCILE)
    assert set(sent) == {"IV:120"} and sent["IV:120"]["unapplied"] == 0
    assert rig.run_row.updated_count == 1
    assert rig.run(RUN_MODE_RECONCILE) == {}


def test_an_older_document_that_reopens_and_closes_is_resent(rig):
    june = "2024-06-20 00:00:00"
    rig.book.invoice(20, sold=120, total=10, open_=0, day=june, modified=june)
    rig.settle()
    rig.book.sql("UPDATE ARInvoice SET Outstanding = 10 WHERE DocKey = 20")
    assert set(rig.run(RUN_MODE_RECONCILE)) == {"IV:120"}
    rig.book.sql("UPDATE ARInvoice SET Outstanding = 0 WHERE DocKey = 20")
    rig.run(RUN_MODE_INCREMENTAL)
    assert rig.run(RUN_MODE_RECONCILE)["IV:120"]["unapplied"] == 0


def test_an_older_document_that_closes_wrong_is_named_until_it_is_right(rig):
    june = "2024-06-20 00:00:00"
    rig.book.receipt(5022, amount=10, matched=0, day=june, LastModified=june)
    rig.run()
    rig.book.sql("UPDATE ARPayment SET LocalUnappliedAmount = 0 WHERE DocKey = 5022")
    rig.book.match("ARPaymentKnockOff", 9950, 5022, "RI", 1, 9, on=june, DiscountAmt=1)
    rig.run(RUN_MODE_INCREMENTAL)
    for _ in range(2):
        assert rig.run(RUN_MODE_RECONCILE) == {} and "discount of 1" in rig.failures()
    rig.book.sql("UPDATE ARPaymentKnockOff SET DiscountAmt = 0, Amount = 10 WHERE DocKey = 5022")
    assert set(rig.run(RUN_MODE_RECONCILE)) == {"OR:5022"}


def test_an_older_document_that_fails_then_closes_is_resent(rig):
    june = "2024-06-20 00:00:00"
    rig.book.receipt(5022, amount=10, matched=0, day=june, LastModified=june)
    rig.run()
    rig.book.match("ARPaymentKnockOff", 9950, 5022, "RI", 1, 5, on=june, DiscountAmt=1)
    rig.book.sql("UPDATE ARPayment SET LocalUnappliedAmount = 4, "
                 "LastModified = '2026-11-20 08:00:00' WHERE DocKey = 5022")
    rig.run(RUN_MODE_INCREMENTAL)
    assert "discount of 1" in rig.failures()
    rig.book.sql("UPDATE ARPaymentKnockOff SET DiscountAmt = 0, Amount = 10 WHERE DocKey = 5022")
    rig.book.sql("UPDATE ARPayment SET LocalUnappliedAmount = 0 WHERE DocKey = 5022")
    sent = {**rig.run(RUN_MODE_INCREMENTAL), **rig.run(RUN_MODE_RECONCILE)}
    assert set(sent) == {"OR:5022"} and sent["OR:5022"]["unapplied"] == 0


def test_a_run_stopped_by_the_delete_guard_does_not_lose_the_closing(rig):
    june = "2024-06-20 00:00:00"
    rig.book.invoice(20, sold=120, total=10, open_=10, day=june, modified=june)
    for key in range(300, 360):
        rig.book.invoice(key, sold=1000 + key, total=1, open_=0)
    rig.run()
    rig.book.sql("UPDATE ARInvoice SET Outstanding = 0 WHERE DocKey = 20")
    rig.book.sql("UPDATE ARInvoice SET DocStatus = 'D' WHERE DocKey >= 300")  # 60 vanish
    with pytest.raises(AssertionError, match="over the safety threshold"):
        rig.run(RUN_MODE_RECONCILE)
    rig.book.sql("UPDATE ARInvoice SET DocStatus = NULL WHERE DocKey >= 300")
    assert "IV:120" in rig.run(RUN_MODE_RECONCILE)


def test_a_new_salesperson_on_the_paid_invoice_resends_the_receipt(rig):
    rig.settle()
    rig.book.sql("UPDATE IV SET SalesAgent = 'AGENT3', LastModified = '2026-11-13 08:00:00'")
    sent = rig.run(RUN_MODE_INCREMENTAL)
    assert sent["OR:5001"]["matches"][0]["target_agent_code"] == "AGENT3"


def test_a_new_contra_is_sent_on_the_next_tick(rig):
    rig.settle()
    rig.book.add("ARAPContra", DocKey=10, DocNo="CT-00002", DebtorCode="CUST-001", DocDate=OLD,
                 NetTotal=5, ARLocalNetTotal=5, ARKnockOffAmt=0, Cancelled="F",
                 LastModified="2026-11-13 08:00:00")
    assert set(rig.run(RUN_MODE_INCREMENTAL)) == {"CT:10"}


def test_the_reconcile_of_an_unchanged_book_sends_nothing(rig):
    rig.settle()
    assert rig.run(RUN_MODE_RECONCILE) == {}


# 5. cash sales are named, never dropped silently

def test_a_cash_sale_in_the_period_is_named_with_its_count(rig):
    rig.book.add("CS", DocKey=1, DocNo="CS-00001", DocDate=OLD, Cancelled="F")
    rig.book.add("CS", DocKey=2, DocNo="CS-00002", DocDate=OLD, Cancelled="T")
    rig.book.add("CS", DocKey=3, DocNo="CS-00003", DocDate="2024-06-30 00:00:00", Cancelled="F")
    rig.run()
    assert rig.result["cashSales"] == 1
    assert "1 cash sale(s) since 2024-07-01" in str(rig.job.logs_json)


def test_no_cash_sale_says_nothing(rig):
    rig.book.add("CS", DocKey=2, DocNo="CS-00002", DocDate=OLD, Cancelled="T")
    rig.run()
    assert "cashSales" not in rig.result and "cash sale" not in str(rig.job.logs_json)


def test_a_count_that_cannot_be_read_is_named_on_the_run(rig, monkeypatch):
    monkeypatch.setitem(DOCUMENT_PRESETS, AD, dataclasses.replace(
        PRESET, left_out_query="SELECT COUNT(*) FROM NoSuchTable WHERE DocDate >= :from_date"))
    assert "OR:5001" in rig.run()
    assert "cash sales could not be counted" in str(rig.job.logs_json)
    assert "cash sales could not be counted" in rig.result["cashSalesError"]
    assert not rig.run_row.error  # every record went: not a failed integration


# 6. shape of the queries

QUERIES = {name: getattr(PRESET, name)
           for name in ("header_query", "line_query", "fingerprint_query", "left_out_query")}


@pytest.mark.parametrize("name", sorted(QUERIES))
@pytest.mark.parametrize("book", BOOKS)
def test_every_query_is_one_select_on_that_book(name, book):
    text = QUERIES[name].replace("{database}", book)
    assert_select_only(text)
    assert text.startswith("SELECT ") and ";" not in text
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|MERGE|EXEC|DROP|ALTER|INTO)\b", text, re.I)
    assert set(re.findall(r"(\w+)\.dbo\.", text)) == {book}


def test_the_scope_starts_on_1_july_2024():
    assert PRESET.from_date == "2024-07-01" and PRESET.doc_date_column == "ScopeDate"
    assert date.fromisoformat(PRESET.from_date) == date(2024, 7, 1)


@pytest.mark.parametrize("key", [None, "OR:abc", "OR:", "5001", "IV:88213", "ZZ:5001"])
def test_a_key_that_names_no_paying_document_reads_no_lines(rig, key):
    with rig.book.engine.connect() as conn:
        rows = conn.execute(sa.text(_portable(PRESET.line_query, "BOOK_A")), {"doc_key": key})
        assert rows.fetchall() == []


# 7. nothing that names the server

def test_no_host_or_password_in_what_a_run_leaves(rig, caplog):
    secrets = ("sql.example.test", "not-a-real-one")

    def left_behind() -> str:
        return " ".join(map(str, (
            rig.job.result_json, rig.job.logs_json, rig.job.error,
            [row.canonical_json for row in rig.rows()], rig.failures(), caplog.text)))

    rig.run()
    clean = left_behind()

    @sa.event.listens_for(rig.book.engine, "before_cursor_execute")
    def refuse(conn, cursor, statement, parameters, context, executemany):
        raise sa.exc.OperationalError(
            statement, {}, Exception("login failed for readonly at sql.example.test"))

    with pytest.raises(AssertionError):
        rig.run()
    failed = left_behind() + str(rig.db.get(type(rig.job), rig.job.id).error)
    assert "Fetch failed" in failed  # the run really failed on that error
    for secret in secrets:
        assert secret not in clean and secret not in failed, secret


def test_the_lanes_own_papers_name_no_server():
    papers = Path(__file__).resolve().parents[2] / "documentation" / "plans" / "autocount"
    found = sorted(papers.glob("ar-documents-*.md"))
    assert len(found) == 3
    for paper in found:
        text = paper.read_text(encoding="utf-8")
        assert "example.test" not in text and not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", text), paper.name
