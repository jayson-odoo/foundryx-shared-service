"""SS-RECEIVABLE-FEED - the live statement read door (CRM `SS-PATCH-debtor-statement-22dec.md`, section 5).

Its reads are the feed's; this file holds what the door adds: who may ask, up to which day, how much, and what never
leaves. Made-up books only (the rig of `test_autocount_receivable_accounts.py`).
"""
from __future__ import annotations

import logging

import pytest
import sqlalchemy as sa

from app.models import DEFAULT_TENANT_ID
from modules.autocount.models import AcCompany, AcPullAudit
from modules.autocount.services import debtor_statement_service as door
from modules.autocount.services.pull_key_service import PullKeyService
from modules.autocount.sql_source.guard import assert_select_only

from tests.test_autocount_receivable_accounts import CODES, NEW, make_rig, portable  # noqa: F401

URL = "/api/v1/autocount/debtor-statements/read"
DAY = "2026-11-30"
AFTER = "2026-12-05 00:00:00"
CODE = "300-X001"


@pytest.fixture
def ask(make_rig, client, monkeypatch):  # noqa: F811
    query = door.statement_query
    monkeypatch.setattr(door, "statement_query", lambda n: portable(query(n), "BOOK_A"))
    rig = make_rig()
    rig.book.debtor(77, CODE)
    rig.db.commit()
    rig.sent = []
    sa.event.listen(rig.book.engine, "before_cursor_execute",
                    lambda c, cur, sql, params, ctx, many: rig.sent.append((sql, params)))
    _row, key = PullKeyService(rig.db).issue(DEFAULT_TENANT_ID, name="crm", company_ids=[rig.company.id])

    def call(codes=(CODE,), day=DAY, company="XXX", header=key, **extra):
        rig.sent.clear()
        response = client.post(URL, json={"companyCode": company, "debtorCodes": list(codes), "statementDate": day, **extra},
                               headers={"X-API-Key": header} if header else {})
        return response.status_code, response.json()

    call.rig, call.book = rig, rig.book
    return call


def test_the_exact_answer(ask):
    ask.book.doc("ARInvoice", 1001, 1200, Outstanding="0.10", DocNo="IV-1", day="2026-11-03 00:00:00")
    ask.book.doc("ARPayment", 2001, "1234567.89", DocNo="OR-1")
    ask.book.cheque(1, 2001, "000123", "500", "T", "2026-11-20 00:00:00")
    ask.book.cheque(2, 2001, "000124", "7", "T")
    ask.book.match("ARPaymentKnockOff", 9, 2001, "RI", 1001, 1150, DiscountAmt="49.9")
    status, body = ask()
    assert status == 200 and body.pop("readAt").endswith("Z")
    assert body == {
        "contractVersion": "2.27", "companyCode": "XXX", "statementDate": DAY,
        "debtors": [{
            "debtorCode": CODE, "found": True,
            "header": {"name": "EXAMPLE 77", "addressLines": ["No 8, Jalan Sampel 2", "12345 Bandar Contoh"],
                       "terms": "30 Days", "statementType": "B", "agingOn": "I", "currencyCode": "MYR"},
            "documents": [
                {"type": "RI", "key": "1001", "number": "IV-1", "date": "2026-11-03", "description": "Sample",
                 "amount": "1200.00", "currencyCode": "MYR", "chequeNumbers": [], "returnedCheques": [],
                 "outstanding": "0.10"},
                {"type": "RP", "key": "2001", "number": "OR-1", "date": "2026-11-12", "description": "Sample",
                 "amount": "1234567.89", "currencyCode": "MYR", "chequeNumbers": ["000123", "000124"],
                 "returnedCheques": [{"returnedOn": "2026-11-20", "originalAmount": "500.00"},
                                     {"returnedOn": None, "originalAmount": "7.00"}], "refundAmount": "0.00"}],
            "matches": [{"payingType": "RP", "payingKey": "2001", "targetType": "RI", "targetKey": "1001",
                         "amount": "1150.00", "discount": "49.90", "payingDate": "2026-11-12",
                         "targetDate": "2026-11-03"}]}]}


@pytest.mark.parametrize("post_code, last", [("54321", ["54321"]), ("12345", []), (None, [])])
def test_the_post_code_reads_as_in_the_feed(ask, post_code, last):
    ask.book.sql("UPDATE Debtor SET PostCode = :code", code=post_code)
    [debtor] = ask()[1]["debtors"]
    assert debtor["header"]["addressLines"] == ["No 8, Jalan Sampel 2", "12345 Bandar Contoh", *last]


def test_only_receipts_pass_the_statement_date_and_every_match_is_sent(ask):
    for n, table in enumerate(CODES, start=1):
        ask.book.doc(table, n, 10, day=AFTER)
    ask.book.doc("ARInvoice", 50, 10, day=f"{DAY} 00:00:00")
    ask.book.match("ARCNKnockOff", 1, 3, "RI", 50, 10)
    ask.book.match("ARContraKnockOff", 1, 6, "RI", 1, 10)
    [debtor] = ask()[1]["debtors"]
    assert {d["type"] + d["key"] for d in debtor["documents"]} == {"RP4", "RI50"}
    assert {(m["payingType"], m["targetKey"], m["targetDate"]) for m in debtor["matches"]} == {
        ("RC", "50", DAY), ("CT", "1", "2026-12-05")}


def test_the_whole_history_is_sent_as_it_stands(ask):
    ask.book.doc("ARInvoice", 1, 100, day="2019-01-05 00:00:00", Outstanding=0)
    ask.book.doc("ARPayment", 2, 100, day="2019-02-05 00:00:00")
    ask.book.match("ARPaymentKnockOff", 1, 2, "RI", 1, 100)
    [debtor] = ask()[1]["debtors"]
    assert [d["amount"] for d in debtor["documents"]] == ["100.00", "100.00"] and len(debtor["matches"]) == 1


def test_two_codes_never_mix_and_an_unknown_one_is_not_found(ask):
    ask.book.debtor(78, "300-X002")
    ask.book.doc("ARInvoice", 1, 10)
    ask.book.doc("ARInvoice", 2, 20, code="300-X002")
    one, two, none = ask(["300-X002", CODE, "300-NONE"])[1]["debtors"]
    assert [d["key"] for d in one["documents"]] == ["2"] and [d["key"] for d in two["documents"]] == ["1"]
    assert none == {"debtorCode": "300-NONE", "found": False, "header": None, "documents": [], "matches": []}


def test_an_account_without_documents_is_found(ask):
    [debtor] = ask()[1]["debtors"]
    assert debtor["found"] is True and debtor["documents"] == debtor["matches"] == []


def test_a_hostile_code_is_only_ever_a_bound_value(ask):
    code = "X' OR 1=1 --"
    status, body = ask([code])
    assert status == 200 and body["debtors"][0]["found"] is False
    [(sql, params)] = ask.rig.sent
    assert code not in sql and code in list(params)
    assert_select_only(sql)


def test_the_answer_names_the_book_that_was_read(ask, make_rig):  # noqa: F811
    ask.book.doc("ARInvoice", 1, 10)
    ask.rig.company.sorento_company_code = "Xxx"
    ask.rig.db.commit()
    assert ask(company=" xxx ")[1]["companyCode"] == "Xxx"


@pytest.mark.parametrize("body", [
    {"codes": []}, {"codes": ["A"] * 21}, {"codes": ["A" * 21]}, {"codes": [" "]}, {"codes": [5]},
    {"day": "30/11/2026"}, {"day": "2026-02-30"}, {"day": "9999-12-31"}, {"day": None}, {"company": ""},
])
def test_a_bad_request_is_422_and_reads_nothing(ask, body):
    status, answer = ask(**body)
    assert (status, answer["code"], ask.rig.sent) == (422, "VALIDATION", [])


@pytest.mark.parametrize("kwargs,status,code", [
    ({"header": None}, 401, "INVALID_API_KEY"), ({"header": "wrong"}, 401, "INVALID_API_KEY"),
    ({"company": "YYY"}, 404, "UNKNOWN_COMPANY"),
])
def test_who_may_not_ask(ask, kwargs, status, code):
    got, answer = ask(**kwargs)
    assert (got, answer["code"], ask.rig.sent) == (status, code, [])


def test_a_key_of_another_company_or_without_the_right_reads_nothing(ask):
    service = PullKeyService(ask.rig.db)
    second = AcCompany(tenant_id=DEFAULT_TENANT_ID, connection_id=ask.rig.source.id, database_name="BOOK_B",
                       company_name="B", name="B", is_active=True, sorento_company_code="YYY")
    ask.rig.db.add(second)
    ask.rig.db.commit()
    _row, other = service.issue(DEFAULT_TENANT_ID, name="other", company_ids=[second.id])
    row, narrow = service.issue(DEFAULT_TENANT_ID, name="narrow", company_ids=[ask.rig.company.id])
    row.scopes = ["write_back"]
    ask.rig.db.commit()
    for key, code in ((other, "COMPANY_NOT_ALLOWED"), (narrow, "SCOPE_REQUIRED")):
        status, answer = ask(header=key)
        assert (status, answer["code"], ask.rig.sent) == (403, code, [])


def test_over_the_row_limit_is_413_with_no_partial_list(ask, monkeypatch):
    monkeypatch.setattr(door, "ROW_LIMIT", 2)
    ask.book.doc("ARInvoice", 1, 10)
    ask.book.doc("ARInvoice", 2, 10)
    assert ask()[0] == 200
    ask.book.doc("ARInvoice", 3, 10)
    status, answer = ask()
    assert (status, answer["code"]) == (413, "ROW_LIMIT") and "debtors" not in answer


@pytest.mark.parametrize("number,code", [(20003, "SOURCE_TIMEOUT"), (208, "SOURCE_UNREACHABLE")])
def test_a_source_that_fails_leaks_nothing(ask, caplog, number, code):
    ask.book.doc("ARInvoice", 1, 10, DocNo="IV-SECRET")

    def fail(conn, cur, sql, params, ctx, many):
        raise sa.exc.OperationalError("SELECT secret", {}, Exception(number, f"driver text about {CODE}"))

    sa.event.listen(ask.book.engine, "before_cursor_execute", fail)
    caplog.set_level(logging.DEBUG)
    status, answer = ask()
    # `app/edge_status.py` answers 503 for 502 and 504.
    assert (status, answer["code"]) == (503, code)
    for text in (str(answer), "\n".join(r.getMessage() + str(r.exc_info or "") for r in caplog.records if r.name.startswith(("modules", "foundryx")))):
        assert CODE not in text and "SELECT" not in text and "driver text" not in text


def test_no_log_line_names_the_customer(ask, caplog):
    ask.book.doc("ARInvoice", 1, "4321.09", DocNo="IV-SECRET")
    caplog.set_level(logging.DEBUG)
    ask()
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "autocount debtor statement read" in logged
    for secret in (CODE, "EXAMPLE 77", "IV-SECRET", "4321.09", "Jalan"):
        assert secret not in logged


def test_a_document_that_cannot_be_read_fails_the_whole_answer(ask):
    ask.book.doc("ARInvoice", 1, 10, DocNo=None)
    status, answer = ask()
    assert (status, answer["code"]) == (422, "UNREADABLE_DOCUMENT") and "debtors" not in answer


def test_a_company_without_the_task_is_409(ask):
    from modules.autocount.models import AcEntityConfig

    ask.rig.db.query(AcEntityConfig).delete()
    ask.rig.db.commit()
    status, answer = ask()
    assert (status, answer["code"]) == (409, "NOT_CONFIGURED")


def test_each_call_is_audited_without_a_code(ask):
    ask.book.doc("ARInvoice", 1, 10)
    ask()
    row = ask.rig.db.query(AcPullAudit).filter(AcPullAudit.action == "statement_read").one()
    assert (row.status_code, row.record_count, row.company_id) == (200, 1, ask.rig.company.id)
