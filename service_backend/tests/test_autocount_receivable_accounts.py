"""SS-RECEIVABLE-FEED - one record per customer account (CRM contract 2.27).

UAC: `documentation/plans/autocount/receivable-accounts-acceptance-criteria.md`. The preset's own SQL runs end to end on
a made-up book (SQLite in CI). Set `AR_DOCUMENTS_MSSQL_URL` to a THROWAWAY local SQL Server for the real dialect, never
a live book. All names, codes and figures are made up.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

from app.jobs.service import JobService
from app.models import DEFAULT_TENANT_ID
from app.models.background_job import JOB_DONE, JOB_NEEDS_REVIEW
from app.models.connection import Connection
from app.secrets import encrypt_secret
from app.models.background_job import BackgroundJob
from modules.autocount.canonical.documents import (
    AR_SNAPSHOT_ENTITY_TYPES,
    ENTITY_RECEIVABLE_ACCOUNTS,
    CanonicalReceivableAccount,
    is_document_entity,
)
from modules.autocount.canonical.masters import NO_DELETION_ENTITY_TYPES
from modules.autocount.mapping import ENTITY_PROFILES, SCOPE_HEADER, SCOPE_LINE
from modules.autocount.models import (
    ETL_STATUS_ACTIVE,
    RUN_MODE_INCREMENTAL,
    RUN_MODE_MANUAL,
    RUN_MODE_RECONCILE,
    SINK_IMPL_SORENTO,
    SOURCE_IMPL_SQL_DB,
    AcEntityConfig,
    AcFieldMapping,
    AcRowHash,
    AcStagedRecord,
    AcSyncRun,
)
from modules.autocount.presets import DOCUMENT_PRESETS
from modules.autocount.scheduler import sweep_order_key
from modules.autocount.services.company_service import DOCUMENT_PREREQUISITES, CompanyService
from modules.autocount.services.etl_service import ETL_ENTITY_TYPES
from modules.autocount.services.sync_service import CANONICAL_MODELS
from modules.autocount.sinks_sorento import (
    CONTRACT_GATED_ENTITIES,
    ContractVersion,
    SorentoContractInfo,
    SorentoSink,
    chunk_for_entity,
    sorento_supports_entity,
)
from modules.autocount.sql_source.guard import assert_select_only
from modules.autocount.sql_source.runtime import RUNTIME
from modules.autocount.sync import AUTOCOUNT_SYNC

from tests.test_autocount_line_fingerprint_sweep import _api_company

RA = ENTITY_RECEIVABLE_ACCOUNTS
PRESET = DOCUMENT_PRESETS[RA]
MSSQL_URL = os.environ.get("AR_DOCUMENTS_MSSQL_URL", "")
if MSSQL_URL and sa.engine.make_url(MSSQL_URL).host not in ("127.0.0.1", "localhost"):
    raise RuntimeError("AR_DOCUMENTS_MSSQL_URL must be a throwaway server on this machine")
BOOK = "BOOK_A"

_HEAD = ("DocKey bigint, DocNo varchar(30), DebtorCode varchar(12), DocDate datetime, Description varchar(2000), "
         "CurrencyCode varchar(5), Cancelled varchar(1), DocStatus varchar(1), LastModified datetime")
_KO = "KnockOffKey bigint, DocKey bigint, KnockOffDocType varchar(10), KnockOffDocKey bigint, Amount decimal(19, 2)"
_BILL = "SourceType varchar(10), SourceKey bigint, SalesAgent varchar(12)"
TABLES: Dict[str, str] = {
    "Debtor": "AutoKey bigint, AccNo varchar(12), CompanyName varchar(200), Address1 varchar(60), Address2 varchar(60), "
              "Address3 varchar(60), Address4 varchar(60), PostCode varchar(10), DisplayTerm varchar(30), StatementType varchar(1), "
              "AgingOn varchar(1), CurrencyCode varchar(5), LastModified datetime",
    "ARInvoice": f"{_HEAD}, NetTotal decimal(19, 2), Outstanding decimal(19, 2), {_BILL}",
    "ARDN": f"{_HEAD}, NetTotal decimal(19, 2), Outstanding decimal(19, 2), {_BILL}",
    "ARCN": f"{_HEAD}, NetTotal decimal(19, 2), RefundAmt decimal(19, 2), SourceType varchar(10), SourceKey bigint",
    "ARPayment": f"{_HEAD}, PaymentAmt decimal(19, 2), RefundAmt decimal(19, 2)",
    "ARRefund": f"{_HEAD}, PaymentAmt decimal(19, 2)",
    "ARAPContra": f"{_HEAD}, NetTotal decimal(19, 2)",
    "ARPaymentDTL": "DtlKey bigint, DocKey bigint, ChequeNo varchar(20), PaymentAmt decimal(19, 2), "
                    "IsRCHQ varchar(1), RCHQDate datetime",
    "ARPaymentKnockOff": f"{_KO}, DiscountAmt decimal(19, 2)",
    "ARRefundKnockOff": _KO,
    "ARCNKnockOff": _KO,
    "ARContraKnockOff": _KO,
    **{t: "DocKey bigint, SalesAgent varchar(12), LastModified datetime" for t in ("IV", "CS", "CN")},
}
MONEY = {"ARInvoice": "NetTotal", "ARDN": "NetTotal", "ARCN": "NetTotal", "ARPayment": "PaymentAmt",
         "ARRefund": "PaymentAmt", "ARAPContra": "NetTotal"}
CODES = {"ARInvoice": "RI", "ARDN": "RD", "ARCN": "RC", "ARPayment": "RP", "ARRefund": "RF", "ARAPContra": "CT"}
NEW, OLD = "2026-11-12 00:00:00", "2023-05-10 00:00:00"
STAMP, LATER = "2026-11-12 09:00:00", "2026-11-13 09:00:00"


def portable(sql: str, book: str = BOOK) -> str:
    """The preset's text on SQLite: no three-part names, and the T-SQL spellings SQLite lacks, one to one."""
    if MSSQL_URL:
        return sql.replace("{database}", book)
    sql = sql.replace("{database}.dbo.", "")
    sql = re.sub(r"CAST\('(\d{4}-\d\d-\d\d)' AS datetime\)", r"'\1 00:00:00'", sql)
    sql = re.sub(r"DATEDIFF\(day, '2000-01-01', ([\w.]+)\)",
                 r"CAST(julianday(\1) - julianday('2000-01-01') AS integer)", sql)
    return re.sub(r"DATEDIFF\(second, '2000-01-01', ([\w.]+)\)", r"CAST(strftime('%s', \1) AS integer)", sql)


class Book:
    def __init__(self, name: str = BOOK):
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

    def sql(self, text: str, **params):
        with self.engine.begin() as conn:
            conn.execute(sa.text(text), params)

    def add(self, table: str, **row):
        self.sql(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join(':' + c for c in row)})", **row)

    def debtor(self, key: int, code: str, **over):
        self.add("Debtor", **{**dict(
            AutoKey=key, AccNo=code, CompanyName=f"EXAMPLE {key}", Address1="No 8, Jalan Sampel 2", Address2=" ",
            Address3="12345 Bandar Contoh", Address4=None, PostCode="12345", DisplayTerm="30 Days", StatementType="B", AgingOn="I",
            CurrencyCode="MYR", LastModified=STAMP), **over})

    def doc(self, table: str, key: int, amount, *, code: str = "300-X001", day: str = NEW, **over):
        row = dict(DocKey=key, DocNo=f"{CODES[table]}-{key:05d}", DebtorCode=code, DocDate=day, Description="Sample",
                   CurrencyCode="MYR", Cancelled="F", LastModified=STAMP)
        row[MONEY[table]] = amount
        if table in ("ARInvoice", "ARDN"):
            row.update(Outstanding=amount, SourceType="IV" if table == "ARInvoice" else None, SalesAgent="AGENT1")
        if table in ("ARCN", "ARPayment"):
            row["RefundAmt"] = 0
        self.add(table, **{**row, **over})

    def match(self, table: str, key: int, payer: int, kind: str, target: int, amount, **over):
        self.add(table, KnockOffKey=key, DocKey=payer, KnockOffDocType=kind, KnockOffDocKey=target, Amount=amount, **over)

    def cheque(self, key: int, receipt: int, number: Optional[str], amount=100, returned="F", on=None):
        self.add("ARPaymentDTL", DtlKey=key, DocKey=receipt, ChequeNo=number, PaymentAmt=amount, IsRCHQ=returned, RCHQDate=on)


class Crm:
    """The CRM's two doors, as its contract describes them."""

    def __init__(self):
        self.calls: List[tuple] = []
        self.fail: set = set()
        self.sync_status = 200

    def handle(self, request: httpx.Request) -> httpx.Response:
        door = request.url.path.rsplit("/", 1)[-1]
        records = json.loads(request.content)["records"]
        self.calls.append((door, records))
        if door == "receivable_syncs" and self.sync_status != 200:
            return httpx.Response(self.sync_status, json={"detail": "no"})
        return httpx.Response(200, json={"records": [
            {"source_ref": r["source_ref"], "outcome": "failed" if r["source_ref"] in self.fail else "updated",
             **({"errors": {"opening_balance": "no"}} if r["source_ref"] in self.fail else {})} for r in records]})

    def take(self):
        """(accounts by ref, sync records) since the last look."""
        calls, self.calls = self.calls, []
        return ({r["source_ref"]: r for door, rs in calls if door == RA for r in rs},
                [r for door, rs in calls if door == "receivable_syncs" for r in rs])


class Rig:
    def __init__(self, session_factory, monkeypatch, *, version: str = "2.27", book: str = BOOK):
        self.db = session_factory()
        self.book = Book(book)
        self.crm = Crm()
        self.company = _api_company(self.db, database=book)
        source = Connection(
            tenant_id=DEFAULT_TENANT_ID, provider="sql_database", type="erp", name=f"Source {book}",
            config_json={"dbType": "mssql" if MSSQL_URL else "postgresql", "host": "sql.example.test", "port": "1433",
                         "database": book, "username": "readonly"},
            credentials_json=encrypt_secret({"password": "not-a-real-one"}), is_active=True)
        target = Connection(
            tenant_id=DEFAULT_TENANT_ID, provider="sorento", type="erp", name="CRM",
            config_json={"baseUrl": "https://crm.example.test"},
            credentials_json=encrypt_secret({"apiKey": "k" * 12}), is_active=True)
        self.db.add_all([source, target])
        self.db.commit()
        self.company.sink_impl = SINK_IMPL_SORENTO
        self.company.sink_connection_id = target.id
        self.company.sorento_company_code = "XXX"
        self.source = source
        RUNTIME.put_engine(source.id, self.book.engine)
        parsed = ContractVersion.parse(version)
        monkeypatch.setattr(SorentoSink, "fetch_contract_detail",
                            lambda sink: SorentoContractInfo(version=parsed, entities=[RA, "receivable_syncs"]))
        monkeypatch.setattr(SorentoSink, "_client",
                            lambda sink: httpx.Client(transport=httpx.MockTransport(self.crm.handle)))
        with self.book.engine.connect() as conn:
            columns = list(conn.execute(sa.text(portable(PRESET.header_query, book))).keys())
        self.db.add(AcEntityConfig(
            tenant_id=DEFAULT_TENANT_ID, company_id=self.company.id, entity_type=RA, source_impl=SOURCE_IMPL_SQL_DB,
            etl_status=ETL_STATUS_ACTIVE, result_columns=columns,
            source_config={
                "connectionId": source.id, "query": portable(PRESET.header_query, book),
                "lineQuery": portable(PRESET.line_query, book),
                "fingerprintQuery": portable(PRESET.fingerprint_query, book),
                "keyColumns": list(PRESET.key_columns), "watermarkColumn": PRESET.watermark_column,
                "comparedColumns": [], "fromDate": PRESET.from_date, "docDateColumn": PRESET.doc_date_column,
                "incrementalMinutes": 60, "reconcileMode": "dailyAt", "reconcileAt": "02:00"}))
        for scope, fields in ((SCOPE_HEADER, PRESET.header), (SCOPE_LINE, PRESET.line)):
            for spec in fields:
                self.db.add(AcFieldMapping(
                    tenant_id=DEFAULT_TENANT_ID, company_id=self.company.id, entity_type=RA, scope=scope,
                    source_path=spec.source_path, canonical_field=spec.canonical_field, transform=spec.transform,
                    is_required=spec.required, is_enabled=True))
        self.db.commit()

    def run(self, mode: str = RUN_MODE_INCREMENTAL):
        self.db.expire_all()
        job = JobService(self.db).create_and_enqueue(
            type=AUTOCOUNT_SYNC, tenant_id=DEFAULT_TENANT_ID,
            payload={"companyId": self.company.id, "entityType": RA, "mode": mode})
        self.db.refresh(job)
        assert job.status in (JOB_DONE, JOB_NEEDS_REVIEW), (job.error, job.logs_json)
        self.row = self.db.query(AcSyncRun).filter(AcSyncRun.job_id == job.id).one()
        return self.crm.take()

    def load(self) -> Dict[str, Any]:
        """The first load, then one run that only takes the change stamps."""
        accounts, _ = self.run(RUN_MODE_MANUAL)
        self.run()
        return accounts

    def errors(self) -> str:
        return " | ".join(f"{r.error} {r.errors_json}" for r in self.db.query(AcStagedRecord)
                          .filter(AcStagedRecord.status == "FAILED"))

    def close(self):
        self.db.close()
        RUNTIME.dispose_all()


@pytest.fixture
def make_rig(session_factory, monkeypatch):
    rigs = []

    def make(**kwargs) -> Rig:
        rigs.append(Rig(session_factory, monkeypatch, **kwargs))
        return rigs[-1]

    yield make
    for rig in rigs:
        rig.close()


@pytest.fixture
def rig(make_rig):
    made = make_rig()
    made.book.debtor(77, "300-X001")
    return made


REF = f"{BOOK}:debtor:77"


def docs(record) -> Dict[str, str]:
    return {f"{d['type']}{d['key']}": d["amount"] for d in record["documents"]}


def pairs(record) -> List[tuple]:
    return [(m["paying_type"] + m["paying_key"], m["target_type"] + m["target_key"], m["amount"], m["discount"])
            for m in record["matches"]]


def adds_up(record) -> bool:
    """The CRM's own check: what is open from before the start is the opening balance."""
    older = sum((Decimal(d["amount"]) * (1 if d["type"] in ("RI", "RD", "RF") else -1)
                 for d in record["documents"] if d["date"] < record["start_date"]), Decimal(0))
    return older == Decimal(record["opening_balance"])


# 1. gate and registration

@pytest.mark.parametrize("version,entities,is_open", [
    ("2.26", [RA], False), ("2.27", [RA], True), ("2.27", ["ar_documents"], False), ("2.30", [RA], True), (None, [RA], False),
])
def test_the_gate(version, entities, is_open):
    parsed = ContractVersion.parse(version) if version else None
    assert sorento_supports_entity(RA, contract_version=parsed, contract_entities=entities) is is_open
    assert CONTRACT_GATED_ENTITIES[RA] == (ContractVersion(2, 27), RA)
    assert CompanyService._CONTRACT_GATE_REQUIRED_VERSIONS[RA] == ContractVersion(2, 27)


def test_registered_everywhere():
    assert is_document_entity(RA) and RA in AR_SNAPSHOT_ENTITY_TYPES
    for catalogue in (ETL_ENTITY_TYPES, ENTITY_PROFILES, CANONICAL_MODELS, DOCUMENT_PRESETS, DOCUMENT_PREREQUISITES,
                      NO_DELETION_ENTITY_TYPES):
        assert RA in catalogue
    assert sweep_order_key(RA) > sweep_order_key("credit_note")


def test_the_queries_only_read():
    for text in (PRESET.header_query, PRESET.line_query, PRESET.fingerprint_query):
        assert_select_only(text)


def test_an_older_crm_gets_nothing_and_the_rows_wait(make_rig):
    rig = make_rig(version="2.26")
    rig.book.debtor(77, "300-X001")
    rig.book.doc("ARInvoice", 1, 100)
    assert rig.run(RUN_MODE_MANUAL) == ({}, [])
    assert {r.status for r in rig.db.query(AcStagedRecord)} == {"STAGED"}


# 2. the record

def test_the_exact_record(rig):
    rig.book.doc("ARInvoice", 1001, 1200, Outstanding=0, SourceKey=55, DocNo="IV-1")
    rig.book.add("IV", DocKey=55, SalesAgent="AGENT2", LastModified=STAMP)
    rig.book.doc("ARPayment", 2001, "1150.5", DocNo="OR-1", RefundAmt="0.10", Description=None)
    rig.book.cheque(1, 2001, "000123", "500")
    rig.book.match("ARPaymentKnockOff", 9, 2001, "RI", 1001, "1150.5", DiscountAmt="49.5")
    accounts, syncs = rig.run(RUN_MODE_MANUAL)
    record = accounts[REF]
    as_of = datetime.fromisoformat(record.pop("as_of"))
    assert as_of.utcoffset() is not None and as_of <= datetime.now(timezone.utc)
    assert record == {
        "source_ref": REF, "customer_code": "300-X001", "start_date": "2024-07-01", "opening_balance": "0.00",
        "header": {"name": "EXAMPLE 77", "address_lines": ["No 8, Jalan Sampel 2", "12345 Bandar Contoh"],
                   "terms": "30 Days", "statement_type": "B", "aging_on": "I", "currency_code": "MYR"},
        "documents": [
            {"type": "RI", "key": "1001", "number": "IV-1", "date": "2026-11-12", "description": "Sample",
             "amount": "1200.00", "currency_code": "MYR", "cheque_numbers": [], "returned_cheques": [],
             "outstanding": "0.00"},
            {"type": "RP", "key": "2001", "number": "OR-1", "date": "2026-11-12", "description": None,
             "amount": "1150.50", "currency_code": "MYR", "cheque_numbers": ["000123"], "returned_cheques": [],
             "refund_amount": "0.10"},
        ],
        "matches": [{"paying_type": "RP", "paying_key": "2001", "target_type": "RI", "target_key": "1001",
                     "amount": "1150.50", "discount": "49.50", "paying_date": "2026-11-12", "target_date": "2026-11-12",
                     "target_number": "IV-1", "target_salesperson_code": "AGENT2"}],
    }
    [sync] = syncs
    assert sync["source_ref"] == f"{BOOK}:receivables" and sync["accounts_sent"] == 1


def test_all_six_types_from_their_own_tables(rig):
    for n, table in enumerate(CODES, start=1):
        rig.book.doc(table, n, n * 10)
    record = rig.load()[REF]
    assert docs(record) == {"RI1": "10.00", "RD2": "20.00", "RC3": "30.00", "RP4": "40.00", "RF5": "50.00", "CT6": "60.00"}
    for d in record["documents"]:
        assert ("outstanding" in d) == (d["type"] in ("RI", "RD")) and ("refund_amount" in d) == (d["type"] in ("RP", "RC"))


@pytest.mark.parametrize("table", list(CODES))
@pytest.mark.parametrize("change", [{"Cancelled": "T"}, {"DocStatus": "D"}])
def test_cancelled_and_draft_documents_are_left_out(rig, table, change):
    rig.book.doc("ARInvoice" if table != "ARInvoice" else "ARDN", 1, 5)
    rig.book.doc(table, 2, 10, **change)
    assert list(docs(rig.load()[REF]).values()) == ["5.00"]


@pytest.mark.parametrize("table,key", [("ARInvoice", 1), ("ARPayment", 2)])
def test_a_match_with_a_cancelled_side_is_left_out(rig, table, key):
    rig.book.doc("ARInvoice", 1, 100)
    rig.book.doc("ARPayment", 2, 100)
    rig.book.match("ARPaymentKnockOff", 9, 2, "RI", 1, 100)
    rig.book.sql(f"UPDATE {table} SET Cancelled = 'T' WHERE DocKey = {key}")
    assert rig.load()[REF]["matches"] == []


def test_a_cash_sale_is_left_out_but_its_match_stays(rig):
    rig.book.doc("ARInvoice", 1, 100, SourceType="CS")
    rig.book.doc("ARInvoice", 2, 7, SourceType="")
    rig.book.doc("ARInvoice", 3, 8, SourceType=None)
    rig.book.doc("ARPayment", 4, 100)
    rig.book.match("ARPaymentKnockOff", 9, 4, "RI", 1, 100)
    record = rig.load()[REF]
    assert docs(record) == {"RI2": "7.00", "RI3": "8.00", "RP4": "100.00"}
    assert pairs(record) == [("RP4", "RI1", "100.00", "0.00")]


def test_a_match_of_each_payer_and_a_target_whose_row_is_gone(rig):
    rig.book.doc("ARDN", 1, 100)
    rig.book.doc("ARPayment", 2, 60)
    rig.book.doc("ARCN", 3, 10)
    rig.book.doc("ARAPContra", 4, 10)
    rig.book.doc("ARRefund", 5, 20)
    rig.book.match("ARPaymentKnockOff", 1, 2, "RD", 1, 40, DiscountAmt=None)
    rig.book.match("ARCNKnockOff", 1, 3, "RD", 1, 10)
    rig.book.match("ARContraKnockOff", 1, 4, "RI", 404, 10)
    rig.book.match("ARRefundKnockOff", 1, 5, "RP", 2, 20)
    record = rig.load()[REF]
    assert sorted(pairs(record)) == [("CT4", "RI404", "10.00", "0.00"), ("RC3", "RD1", "10.00", "0.00"),
                                     ("RF5", "RP2", "20.00", "0.00"), ("RP2", "RD1", "40.00", "0.00")]
    gone = [m for m in record["matches"] if m["target_key"] == "404"][0]
    assert gone["target_date"] is None and gone["paying_date"] == "2026-11-12" and gone["target_number"] is None
    refund = [m for m in record["matches"] if m["paying_type"] == "RF"][0]
    assert refund["target_number"] == "RP-00002" and refund["target_salesperson_code"] is None


def test_cheques_in_a_fixed_order_and_returned_ones_with_their_own_amount(rig):
    rig.book.doc("ARPayment", 2, 100)
    rig.book.cheque(8, 2, "000222", "50", "T", None)
    rig.book.cheque(7, 2, "000111", "500", "T", "2026-11-20 00:00:00")
    rig.book.cheque(9, 2, " ", "5")
    [receipt] = rig.load()[REF]["documents"]
    assert receipt["cheque_numbers"] == ["000111", "000222"]
    assert receipt["returned_cheques"] == [{"returned_on": "2026-11-20", "original_amount": "500.00"},
                                           {"returned_on": None, "original_amount": "50.00"}]


def test_a_long_description_is_cut_to_500(rig):
    rig.book.doc("ARInvoice", 1, 1, Description="x" * 600)
    assert rig.load()[REF]["documents"][0]["description"] == "x" * 500


def test_two_accounts_never_mix(rig):
    rig.book.debtor(78, "300-X002")
    rig.book.doc("ARInvoice", 1, 10)
    rig.book.doc("ARInvoice", 2, 20, code="300-X002")
    accounts = rig.load()
    assert docs(accounts[REF]) == {"RI1": "10.00"} and docs(accounts[f"{BOOK}:debtor:78"]) == {"RI2": "20.00"}


# 3. the opening balance

def test_older_documents_carry_what_was_open_and_add_up(rig):
    book = rig.book
    book.doc("ARInvoice", 1, 1000, day=OLD)   # 950 + 50 discount before the start: closed, not sent
    book.doc("ARPayment", 2, 1100, day=OLD)   # 150 left
    book.match("ARPaymentKnockOff", 1, 2, "RI", 1, 950, DiscountAmt=50)
    book.doc("ARInvoice", 3, 500, day=OLD)    # 200 paid before, 300 paid since
    book.match("ARCNKnockOff", 1, 4, "RI", 3, 200)
    book.doc("ARCN", 4, 200, day=OLD)
    book.doc("ARPayment", 5, 300)
    book.match("ARPaymentKnockOff", 2, 5, "RI", 3, 300)
    record = rig.load()[REF]
    assert record["opening_balance"] == "150.00" and adds_up(record)
    assert docs(record) == {"RI3": "300.00", "RP2": "150.00", "RP5": "300.00"}
    assert pairs(record) == [("RP5", "RI3", "300.00", "0.00")]


def test_an_older_receipt_that_paid_a_cash_sale_adds_up(rig):
    rig.book.doc("ARInvoice", 1, 100, day=OLD, SourceType="CS")
    rig.book.doc("ARPayment", 2, 130, day=OLD)
    rig.book.match("ARPaymentKnockOff", 1, 2, "RI", 1, 100)
    record = rig.load()[REF]
    assert record["opening_balance"] == "-30.00" and adds_up(record) and docs(record) == {"RP2": "30.00"}


def test_an_older_receipt_that_paid_another_accounts_invoice_adds_up(rig):
    rig.book.debtor(78, "300-X002")
    rig.book.doc("ARInvoice", 1, 100, day=OLD, code="300-X002")
    rig.book.doc("ARPayment", 2, 130, day=OLD)
    rig.book.match("ARPaymentKnockOff", 1, 2, "RI", 1, 100)
    accounts = rig.load()
    assert all(adds_up(record) for record in accounts.values()) and len(accounts) == 2


def test_the_start_day_itself_is_not_older(rig):
    rig.book.doc("ARInvoice", 1, 10, day="2024-06-30 00:00:00")
    rig.book.doc("ARInvoice", 2, 20, day="2024-07-01 00:00:00")
    assert rig.load()[REF]["opening_balance"] == "10.00"


def test_an_account_with_nothing_since_the_start_and_nothing_open_is_not_sent(rig):
    rig.book.doc("ARInvoice", 1, 10, day=OLD)
    rig.book.doc("ARPayment", 2, 10, day=OLD)
    rig.book.match("ARPaymentKnockOff", 1, 2, "RI", 1, 10)
    accounts, [sync] = rig.run(RUN_MODE_MANUAL)
    assert accounts == {} and sync["accounts_sent"] == 0


# 4. when it is sent

def test_nothing_changed_sends_only_the_sync_record(rig):
    rig.book.doc("ARInvoice", 1, 10)
    rig.load()
    first = rig.run()
    second = rig.run()
    assert first[0] == second[0] == {}
    assert second[1][0]["accounts_sent"] == 0 and second[1][0]["as_of"] > first[1][0]["as_of"]


@pytest.mark.parametrize("post_code, last", [
    ("54321 ", ["54321"]), ("12345", []), ("2345", ["2345"]), (" ", []), (None, []),
])
def test_the_post_code_closes_the_address_unless_a_line_already_has_it(rig, post_code, last):
    rig.book.sql("UPDATE Debtor SET PostCode = :code", code=post_code)
    rig.book.doc("ARInvoice", 1, 50)
    [record] = rig.run(RUN_MODE_MANUAL)[0].values()
    assert record["header"]["address_lines"] == ["No 8, Jalan Sampel 2", "12345 Bandar Contoh", *last]


def _changes(book: Book):
    return {
        "match made": lambda: book.match("ARPaymentKnockOff", 2, 2, "RI", 3, 5, DiscountAmt=0),
        "match removed": lambda: book.sql("DELETE FROM ARPaymentKnockOff"),
        "match moved": lambda: book.sql("UPDATE ARPaymentKnockOff SET KnockOffDocKey = 3"),
        "discount": lambda: book.sql("UPDATE ARPaymentKnockOff SET DiscountAmt = 1"),
        "deleted": lambda: book.sql("DELETE FROM ARInvoice WHERE DocKey = 3"),
        "cancelled": lambda: book.sql("UPDATE ARInvoice SET Cancelled = 'T' WHERE DocKey = 3"),
        "outstanding": lambda: book.sql("UPDATE ARInvoice SET Outstanding = 1 WHERE DocKey = 3"),
        "cheque returned": lambda: book.sql("UPDATE ARPaymentDTL SET IsRCHQ = 'T'"),
        "cheque return day": lambda: book.sql("UPDATE ARPaymentDTL SET RCHQDate = '2026-11-20 00:00:00'"),
        "edited": lambda: book.sql(f"UPDATE ARInvoice SET Description = 'y', LastModified = '{LATER}' WHERE DocKey = 3"),
        "older edit": lambda: book.sql("UPDATE ARInvoice SET DocNo = 'Z', LastModified = '2026-11-12 08:59:59' WHERE DocKey = 3"),
        "address": lambda: book.sql("UPDATE Debtor SET Address1 = 'No 9'"),
        "post code": lambda: book.sql("UPDATE Debtor SET PostCode = '54321'"),
        "salesperson": lambda: book.sql(f"UPDATE IV SET SalesAgent = 'AGENT9', LastModified = '{LATER}'"),
    }


@pytest.mark.parametrize("change", list(_changes(None)))
def test_any_change_on_the_account_sends_it_once(rig, change):
    rig.book.doc("ARInvoice", 1, 50, SourceKey=55)
    rig.book.add("IV", DocKey=55, SalesAgent="AGENT1", LastModified=STAMP)
    rig.book.doc("ARInvoice", 3, 50)
    rig.book.doc("ARPayment", 2, 50)
    rig.book.cheque(1, 2, "000123", "50", "T" if change == "cheque return day" else "F")
    rig.book.match("ARPaymentKnockOff", 1, 2, "RI", 1, 20, DiscountAmt=0)
    rig.load()
    _changes(rig.book)[change]()
    accounts, [sync] = rig.run()
    assert list(accounts) == [REF] and sync["accounts_sent"] == 1
    assert rig.run()[0] == {}


def test_a_match_made_before_the_first_check_is_not_missed(rig):
    rig.book.doc("ARInvoice", 1, 50)
    rig.book.doc("ARPayment", 2, 50)
    rig.run(RUN_MODE_MANUAL)
    rig.book.match("ARPaymentKnockOff", 1, 2, "RI", 1, 20, DiscountAmt=0)
    assert pairs(rig.run()[0][REF]) == [("RP2", "RI1", "20.00", "0.00")]
    assert rig.run()[0] == {}


def test_a_task_that_compares_a_few_columns_still_sees_a_match(rig):
    rig.book.doc("ARInvoice", 1, 50)
    rig.book.doc("ARPayment", 2, 50)
    config = rig.db.query(AcEntityConfig).filter(AcEntityConfig.entity_type == RA).one()
    config.source_config = {**config.source_config, "comparedColumns": ["CompanyName"]}
    rig.db.commit()
    rig.load()
    rig.book.match("ARPaymentKnockOff", 1, 2, "RI", 1, 20, DiscountAmt=0)
    assert pairs(rig.run()[0][REF]) == [("RP2", "RI1", "20.00", "0.00")]


def test_a_new_account_is_sent_on_the_next_run(rig):
    rig.book.doc("ARInvoice", 1, 50)
    rig.load()
    rig.book.debtor(78, "300-X002")
    rig.book.doc("ARInvoice", 2, 50, code="300-X002", LastModified=LATER)
    assert list(rig.run()[0]) == [f"{BOOK}:debtor:78"]


@pytest.mark.parametrize("mode", [RUN_MODE_INCREMENTAL, RUN_MODE_RECONCILE])
def test_an_account_with_nothing_left_is_sent_once_more_empty(rig, mode):
    rig.book.doc("ARInvoice", 1, 50)
    # A second one: a book that answers nothing at all is a broken query (DELETE_GUARD).
    rig.book.debtor(78, "300-X002")
    rig.book.doc("ARInvoice", 2, 50, code="300-X002")
    rig.load()
    rig.book.sql("DELETE FROM ARInvoice WHERE DocKey = 1")
    accounts, syncs = rig.run(mode)
    assert (accounts[REF]["documents"], accounts[REF]["matches"], accounts[REF]["opening_balance"]) == ([], [], "0.00")
    assert len(syncs) == 1
    assert rig.run()[0] == {} and rig.run(RUN_MODE_RECONCILE)[0] == {}


def test_an_account_deleted_in_autocount_is_sent_once_more_empty(rig):
    rig.book.debtor(78, "300-X002")
    rig.book.doc("ARInvoice", 2, 50, code="300-X002")
    rig.book.doc("ARInvoice", 1, 50)
    rig.load()
    rig.book.sql("DELETE FROM Debtor WHERE AutoKey = 77")
    accounts, syncs = rig.run(RUN_MODE_RECONCILE)
    assert list(accounts) == [REF] and len(syncs) == 1
    assert accounts[REF]["documents"] == [] and accounts[REF]["opening_balance"] == "0.00"
    assert accounts[REF]["customer_code"] == "300-X001"
    assert rig.run(RUN_MODE_RECONCILE)[0] == {}


def test_deleted_accounts_take_the_same_number_of_queries_however_many(rig):
    from modules.autocount.sync import _stage_gone_receivable_accounts

    for n in range(1, 13):
        rig.book.debtor(100 + n, f"300-Y{n:03d}")
        rig.book.doc("ARInvoice", n, 50, code=f"300-Y{n:03d}")
    rig.load()
    job = rig.db.query(BackgroundJob).first()
    app, seen = rig.db.get_bind(), []
    sa.event.listen(app, "before_cursor_execute", lambda c, cur, sql, params, ctx, many: seen.append(sql))

    def queries(keys) -> int:
        seen.clear()
        gone = [f"{BOOK}:debtor:{100 + n}" for n in keys]
        args = {"tenant_id": DEFAULT_TENANT_ID, "company_id": rig.company.id}
        rig.db.refresh(job)
        assert _stage_gone_receivable_accounts(rig.db, job, gone, **args) == len(gone)
        rig.db.flush()
        return len(seen)

    assert queries(range(1, 3)) == queries(range(3, 13))


def test_a_deleted_account_the_crm_refused_goes_again(rig):
    rig.book.debtor(78, "300-X002")
    rig.book.doc("ARInvoice", 2, 50, code="300-X002")
    rig.book.doc("ARInvoice", 1, 50)
    rig.load()
    rig.book.sql("DELETE FROM Debtor WHERE AutoKey = 77")
    rig.crm.fail = {REF}
    assert rig.run(RUN_MODE_RECONCILE)[1] == []
    rig.crm.fail = set()
    assert rig.run() == ({}, [])  # the page's time stands still until it is taken
    accounts, syncs = rig.run(RUN_MODE_RECONCILE)
    assert list(accounts) == [REF] and len(syncs) == 1
    assert rig.run(RUN_MODE_RECONCILE)[0] == {}


def test_a_customer_code_renamed_updates_the_same_account(rig):
    rig.book.doc("ARInvoice", 1, 50)
    rig.load()
    rig.book.sql("UPDATE Debtor SET AccNo = '300-Z001'")
    rig.book.sql("UPDATE ARInvoice SET DebtorCode = '300-Z001'")
    record = rig.run()[0][REF]
    assert record["customer_code"] == "300-Z001" and docs(record) == {"RI1": "50.00"}


# 5. failures

def test_one_account_that_cannot_be_read_stops_only_itself_and_the_sync(rig):
    rig.book.debtor(78, "300-X002")
    rig.book.doc("ARInvoice", 1, 50, DocNo=None)
    rig.book.doc("ARInvoice", 2, 50, code="300-X002")
    accounts, syncs = rig.run(RUN_MODE_MANUAL)
    assert list(accounts) == [f"{BOOK}:debtor:78"] and syncs == []
    assert "RI 1" in rig.errors()
    assert rig.run() == ({}, [])  # read again, still wrong, still no sync record
    rig.book.sql("UPDATE ARInvoice SET DocNo = 'IV-1' WHERE DocKey = 1")
    accounts, syncs = rig.run()
    assert list(accounts) == [REF] and len(syncs) == 1


@pytest.mark.parametrize("mode", [RUN_MODE_INCREMENTAL, RUN_MODE_RECONCILE])
def test_an_account_the_crm_refused_goes_again_until_taken(rig, mode):
    rig.book.doc("ARInvoice", 1, 50)
    rig.crm.fail = {REF}
    accounts, syncs = rig.run(RUN_MODE_MANUAL)
    assert list(accounts) == [REF] and syncs == []
    accounts, syncs = rig.run(mode)
    assert list(accounts) == [REF] and syncs == []
    rig.crm.fail = set()
    accounts, syncs = rig.run(mode)
    assert list(accounts) == [REF] and len(syncs) == 1
    assert rig.db.query(AcRowHash).filter(AcRowHash.row_hash == "failed").count() == 0


def test_a_run_whose_change_check_broke_sends_no_sync_record(rig):
    rig.book.doc("ARInvoice", 1, 50)
    rig.load()
    config = rig.db.query(AcEntityConfig).filter(AcEntityConfig.entity_type == RA).one()
    config.source_config = {**config.source_config, "fingerprintQuery": "SELECT 1 AS DocKey FROM NoSuchTable"}
    rig.db.commit()
    assert rig.run() == ({}, [])


def test_a_sync_record_the_crm_did_not_take_shows_on_the_run(rig):
    rig.book.doc("ARInvoice", 1, 50)
    rig.crm.sync_status = 500
    rig.run(RUN_MODE_MANUAL)
    assert "500" in (rig.row.error or "")


def test_a_run_cut_short_sends_no_sync_record(rig, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "autocount_run_time_budget_seconds", 0)
    monkeypatch.setattr(settings, "autocount_page_size", 1, raising=False)
    for n in (78, 79):
        rig.book.debtor(n, f"300-X0{n}")
        rig.book.doc("ARInvoice", n, 50, code=f"300-X0{n}")
    _, syncs = rig.run(RUN_MODE_MANUAL)
    assert rig.row.truncated is True and syncs == []


def test_a_history_over_the_cap_is_refused_by_name_alone(rig, monkeypatch):
    from modules.autocount.canonical import documents
    from modules.autocount.sql_source import source as sql_source

    monkeypatch.setattr(documents, "RECEIVABLE_MAX_RAW_LINES", 3)
    monkeypatch.setattr(sql_source, "RECEIVABLE_MAX_RAW_LINES", 3)
    rig.book.debtor(78, "300-X002")
    rig.book.doc("ARInvoice", 9, 50, code="300-X002")
    for n in range(1, 5):
        rig.book.doc("ARInvoice", n, 1)
    accounts, _ = rig.run(RUN_MODE_MANUAL)
    assert list(accounts) == [f"{BOOK}:debtor:78"] and "300-X001" in rig.errors()


# 6. storage and size

def test_the_stored_copy_is_small_and_rebuilds_the_same_record(rig):
    rig.book.doc("ARInvoice", 1, 50, day=OLD)
    rig.book.doc("ARInvoice", 2, 50)
    sent = rig.load()[REF]
    [row] = rig.db.query(AcStagedRecord).filter(AcStagedRecord.source_ref == REF)
    assert "_lines" not in row.raw_json
    assert CanonicalReceivableAccount(**row.canonical_json).sink_payload() == sent
    assert None not in row.canonical_json["lines"][0].values()
    rig.book.sql(f"UPDATE ARInvoice SET NetTotal = 60, LastModified = '{LATER}' WHERE DocKey = 2")
    rig.run()
    row = rig.db.query(AcStagedRecord).filter(AcStagedRecord.source_ref == REF).order_by(AcStagedRecord.pushed_at.desc()).first()
    assert row.diff_json["lines"] == {"from": 2, "to": 2}


def test_at_most_50_accounts_and_about_5000_lines_in_one_push():
    class Account:
        def __init__(self, lines):
            self.lines = [None] * lines

    assert [len(c) for c in chunk_for_entity(RA, [Account(1)] * 120, 200)] == [50, 50, 20]
    assert [len(c) for c in chunk_for_entity(RA, [Account(3000), Account(3000), Account(9000), Account(1)], 200)] == [1, 1, 1, 1]
