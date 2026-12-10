"""AutoCount Sales Order write (plan 19, SS-AUTOCOUNT-SO-WRITE).

Every AutoCount interaction is a SCRIPTED fake (``FakeAutoCount``) that keeps
its own little book of Sales Orders, so a test can ask the one question that
matters: how many SOs exist in the books afterwards? Nothing here opens a
socket. All values are made up.

The ledger guarantee being pinned (AC-13-32): one consumer order number = at
most ONE Sales Order, whatever retries, timeouts or process kills happen.
"""
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

import httpx
import pytest

from app.config import settings
from app.models import DEFAULT_TENANT_ID
from app.models.connection import Connection
from app.models.integration_activity import IntegrationActivity
from app.secrets import encrypt_secret
from modules.autocount.models import (
    SO_CANCELLED,
    SO_FAILED,
    SO_PENDING,
    SO_SYNCED,
    SO_UNKNOWN,
    AcSoWrite,
)
from modules.autocount.services import CompanyService
from modules.autocount.services.so_write_service import (
    OUTCOME_ALREADY_CANCELLED,
    OUTCOME_CANCELLED,
    OUTCOME_CREATED,
    OUTCOME_EXISTING,
    OUTCOME_FAILED,
    OUTCOME_IN_PROGRESS,
    OUTCOME_NOT_CANCELLABLE,
    OUTCOME_NOT_FOUND,
    OUTCOME_RECOVERED,
    OUTCOME_UNKNOWN,
    SalesOrderWriteService,
    SoWriteDisabled,
    SoWriteInvalid,
)

JWT = "eyJhbGciOi.header.signature"
TEST_DB = "TEST_DB3"
OTHER_TENANT_ID = "tenant-other"

HEADER = {"DebtorCode": "300-X001", "DocDate": "2026/12/01", "Description": "TILL ORDER"}
LINES = [
    {"ItemCode": "A1", "Qty": "2", "UnitPrice": "10.00", "TaxCode": "SV-8"},
    {"ItemCode": "B2", "Qty": "1", "UnitPrice": "25.50"},
]


class Killed(BaseException):
    """Stands in for the process dying mid-call (not an ``Exception`` - nothing
    in the service may swallow it, exactly like a real kill)."""


class FakeAutoCount:
    """A tiny AutoCount: login, create, read, cancel - with its own book."""

    def __init__(self, database_name: str = TEST_DB):
        self.database_name = database_name
        self.book: List[Dict[str, Any]] = []
        self.calls: List[Dict[str, Any]] = []
        self.seq = 500
        # Hooks: ``on_create(request, doc)`` runs AFTER the SO is in the book
        # (i.e. AutoCount committed) and may raise / return a response.
        self.on_create: Optional[Callable[[httpx.Request, Dict[str, Any]], Any]] = None
        # ``before_create(request)`` runs BEFORE commit and may refuse.
        self.before_create: Optional[Callable[[httpx.Request], Any]] = None
        self.read_cap_override: Optional[int] = None

    # ── helpers ──
    def paths(self) -> List[str]:
        return [c["path"] for c in self.calls]

    def count(self, path: str) -> int:
        return sum(1 for p in self.paths() if p == path)

    @staticmethod
    def ok(rows: List[Dict[str, Any]]) -> httpx.Response:
        return httpx.Response(200, json={"Status": "Success", "Message": "", "ResultTable": rows})

    # ── transport ──
    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content or b"null")
        self.calls.append({"path": path, "body": body, "headers": dict(request.headers)})
        if path == "/api/Server/Login":
            return httpx.Response(
                200,
                json=[
                    {
                        "Token": "guid",
                        "JWTToken": JWT,
                        "DatabaseName": self.database_name,
                        "CompanyName": "Test Co",
                    }
                ],
            )
        if path == "/api/SalesOrder":
            if self.before_create is not None:
                refused = self.before_create(request)
                if refused is not None:
                    return refused
            self.seq += 1
            record = dict(body[0])
            doc = {
                **{k: v for k, v in record.items() if k != "SODTL"},
                "DocKey": self.seq,
                "DocNo": f"SO-{self.seq:06d}",
                "Cancelled": "F",
                "CreatedTimeStamp": datetime.now(timezone.utc).strftime("%Y/%m/%d %H:%M:%S"),
                "SODTL": [
                    {**line, "TransferedQty": 0.0, "TransferedAOQty": 0.0}
                    for line in record.get("SODTL", [])
                ],
            }
            self.book.append(doc)
            if self.on_create is not None:
                out = self.on_create(request, doc)
                if out is not None:
                    return out
            return self.ok([doc])
        if path == "/api/SalesOrder/GetSalesOrder":
            doc_nos = body.get("DocNo") or []
            rows = [d for d in self.book if not doc_nos or d["DocNo"] in doc_nos]
            cap = self.read_cap_override or body.get("RecordCount") or len(rows)
            return self.ok(rows[:cap])
        if path == "/api/SalesOrder/CancelSalesOrder":
            for d in self.book:
                if d["DocNo"] in body["DocNo"]:
                    d["Cancelled"] = "T"
                    return self.ok([d])
            return httpx.Response(
                200, json={"Status": "Fail", "Message": "Document not found.", "ResultTable": []}
            )
        return httpx.Response(404, json={"Message": "no route"})

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 10, 3, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw: Any) -> None:
        self.now = self.now + timedelta(**kw)


# ── fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def db(session_factory):
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def allow_test_db(monkeypatch):
    monkeypatch.setattr(settings, "autocount_so_write_databases", TEST_DB)


@pytest.fixture
def fake():
    return FakeAutoCount()


@pytest.fixture
def clock():
    return Clock()


def _company(db, fake: FakeAutoCount, *, tenant_id: str = DEFAULT_TENANT_ID, enabled: bool = True):
    conn = Connection(
        tenant_id=tenant_id,
        provider="autocount",
        type="erp",
        name=f"AutoCount {fake.database_name}",
        config_json={"baseUrl": "https://ac.example.test", "userId": "ADMIN"},
        credentials_json=encrypt_secret({"appId": "app-1", "password": "secret-pw"}),
        is_active=True,
    )
    db.add(conn)
    db.commit()
    company = CompanyService(db).create_from_connection(tenant_id, conn.id, transport=fake.client())
    if enabled:
        SalesOrderWriteService(db).set_enabled(tenant_id, company.id, True)
    fake.calls.clear()
    return company


def _service(db, fake, clock=None) -> SalesOrderWriteService:
    return SalesOrderWriteService(db, now=clock, transport_factory=fake.client)


def _create(db, fake, company, ew="EW-000101", header=None, lines=None, clock=None):
    return _service(db, fake, clock).create_sales_order(
        DEFAULT_TENANT_ID, company.id, ew, header or HEADER, lines or LINES
    )


def _cancel(db, fake, company, ew="EW-000101", reason="customer refund", clock=None):
    return _service(db, fake, clock).cancel_sales_order(
        DEFAULT_TENANT_ID, company.id, ew, reason
    )


def _row(db, company, ew="EW-000101") -> Optional[AcSoWrite]:
    db.expire_all()
    return (
        db.query(AcSoWrite)
        .filter(AcSoWrite.company_id == company.id, AcSoWrite.order_ref == ew)
        .one_or_none()
    )


# ── create ────────────────────────────────────────────────────────────────────


def test_create_writes_one_so_with_the_order_number_as_ref(db, fake, allow_test_db):
    company = _company(db, fake)
    result = _create(db, fake, company)

    assert result.outcome == OUTCOME_CREATED
    assert result.doc_no == "SO-000501"
    assert len(fake.book) == 1
    sent = [c for c in fake.calls if c["path"] == "/api/SalesOrder"][0]["body"]
    assert isinstance(sent, list) and len(sent) == 1
    assert sent[0]["Ref"] == "EW-000101"
    assert sent[0]["DebtorCode"] == "300-X001"
    assert [line["ItemCode"] for line in sent[0]["SODTL"]] == ["A1", "B2"]
    row = _row(db, company)
    assert row.status == SO_SYNCED
    assert (row.doc_no, row.doc_key) == ("SO-000501", "501")


def test_a_second_create_with_the_same_order_number_returns_the_existing_so(db, fake, allow_test_db):
    company = _company(db, fake)
    first = _create(db, fake, company)
    fake.calls.clear()

    second = _create(db, fake, company)

    assert second.outcome == OUTCOME_EXISTING
    assert second.doc_no == first.doc_no
    assert second.payload_changed is False
    assert len(fake.book) == 1
    assert fake.calls == []  # no AutoCount call at all, not even a login


def test_a_changed_payload_is_reported_never_pushed(db, fake, allow_test_db):
    company = _company(db, fake)
    _create(db, fake, company)
    fake.calls.clear()

    changed = [{**LINES[0], "UnitPrice": "12.00"}]
    result = _create(db, fake, company, lines=changed)

    assert result.outcome == OUTCOME_EXISTING
    assert result.payload_changed is True
    assert len(fake.book) == 1
    assert fake.calls == []


def test_switch_off_refuses_before_any_autocount_call(db, fake, allow_test_db):
    company = _company(db, fake, enabled=False)
    with pytest.raises(SoWriteDisabled):
        _create(db, fake, company)
    with pytest.raises(SoWriteDisabled):
        _cancel(db, fake, company)
    assert fake.calls == []
    assert _row(db, company) is None


def test_a_database_not_allow_listed_for_writes_is_refused(db, fake, monkeypatch):
    monkeypatch.setattr(settings, "autocount_so_write_databases", "SOME_OTHER_DB")
    company = _company(db, fake)
    with pytest.raises(SoWriteDisabled):
        _create(db, fake, company)
    assert fake.calls == []


def test_the_allow_list_is_empty_by_default(db, fake):
    company = _company(db, fake)
    with pytest.raises(SoWriteDisabled):
        _create(db, fake, company)
    assert fake.calls == []


@pytest.mark.parametrize(
    "ew,header,lines",
    [
        ("", HEADER, LINES),
        ("   ", HEADER, LINES),
        ("EW-" + "9" * 40, HEADER, LINES),
        ("EW-1", HEADER, []),
        ("EW-1", {"Description": "no debtor"}, LINES),
        ("EW-1", {**HEADER, "Ref": "someone else"}, LINES),
        ("EW-1", {**HEADER, "SODTL": []}, LINES),
        ("EW-1", HEADER, [{"Qty": "1"}]),
    ],
)
def test_invalid_input_is_refused_before_any_call(db, fake, allow_test_db, ew, header, lines):
    company = _company(db, fake)
    with pytest.raises(SoWriteInvalid):
        _service(db, fake).create_sales_order(DEFAULT_TENANT_ID, company.id, ew, header, lines)
    assert fake.calls == []


def test_a_refusal_is_recorded_verbatim_and_released_for_retry(db, fake, allow_test_db):
    company = _company(db, fake)
    fake.before_create = lambda request: httpx.Response(
        200, json={"Status": "Fail", "Message": "Debtor 300-X001 not found.", "ResultTable": []}
    )
    result = _create(db, fake, company)

    assert result.outcome == OUTCOME_FAILED
    assert result.message == "Debtor 300-X001 not found."
    assert result.retryable is True
    assert _row(db, company).status == SO_FAILED
    assert fake.book == []

    fake.before_create = None  # the cause is fixed
    retry = _create(db, fake, company)
    assert retry.outcome == OUTCOME_CREATED
    assert len(fake.book) == 1
    # A refusal is definitive: the retry does NOT need a read-back first.
    assert fake.count("/api/SalesOrder/GetSalesOrder") == 0


def test_timeout_after_autocount_committed_is_recovered_by_read_back(db, fake, allow_test_db):
    company = _company(db, fake)

    def timeout(request, doc):
        raise httpx.ReadTimeout("read timed out", request=request)

    fake.on_create = timeout
    first = _create(db, fake, company)
    assert first.outcome == OUTCOME_UNKNOWN
    assert first.retryable is True
    assert _row(db, company).status == SO_UNKNOWN
    assert len(fake.book) == 1  # it DID land

    fake.on_create = None
    fake.calls.clear()
    second = _create(db, fake, company)

    assert second.outcome == OUTCOME_RECOVERED
    assert second.doc_no == "SO-000501"
    assert len(fake.book) == 1  # never a second SO
    assert fake.count("/api/SalesOrder") == 0
    assert fake.count("/api/SalesOrder/GetSalesOrder") == 1
    assert _row(db, company).status == SO_SYNCED


def test_timeout_before_commit_reads_back_then_creates_once(db, fake, allow_test_db):
    company = _company(db, fake)

    def timeout(request):
        raise httpx.ConnectTimeout("connect timed out", request=request)

    fake.before_create = timeout
    assert _create(db, fake, company).outcome == OUTCOME_UNKNOWN
    assert fake.book == []

    fake.before_create = None
    fake.calls.clear()
    result = _create(db, fake, company)

    assert result.outcome == OUTCOME_CREATED
    assert len(fake.book) == 1
    # Read back FIRST, create only because it was absent.
    assert fake.paths().index("/api/SalesOrder/GetSalesOrder") < fake.paths().index("/api/SalesOrder")


def test_stream_not_readable_on_a_write_is_never_resent_blind(db, fake, allow_test_db):
    company = _company(db, fake)
    fake.on_create = lambda request, doc: httpx.Response(
        500,
        json={"ClassName": "System.InvalidOperationException", "Message": "Stream was not readable."},
    )
    result = _create(db, fake, company)

    assert result.outcome == OUTCOME_UNKNOWN
    assert fake.count("/api/SalesOrder") == 1  # exactly one attempt, no re-login retry
    assert len(fake.book) == 1


def test_kill_mid_call_leaves_a_marker_and_never_duplicates(db, session_factory, fake, clock, allow_test_db):
    """The kill test: AutoCount commits, then our process dies before the ledger
    learns the DocNo. The row must still be there (committed BEFORE the call),
    a retry inside the lease must not race it, and a retry after the lease must
    read back and recover - never write a second SO."""
    company = _company(db, fake)

    def die(request, doc):
        raise Killed()

    fake.on_create = die
    with pytest.raises(Killed):
        _create(db, fake, company, clock=clock)
    db.rollback()
    assert len(fake.book) == 1

    # A fresh process (fresh session) sees the in-flight marker.
    fresh = session_factory()
    try:
        row = (
            fresh.query(AcSoWrite)
            .filter(AcSoWrite.company_id == company.id, AcSoWrite.order_ref == "EW-000101")
            .one()
        )
        assert row.status == SO_PENDING
        assert row.attempts == 1

        fake.on_create = None
        fake.calls.clear()
        clock.advance(minutes=1)
        busy = _create(fresh, fake, company, clock=clock)
        assert busy.outcome == OUTCOME_IN_PROGRESS
        assert fake.calls == []

        clock.advance(minutes=10)  # lease expired: the holder is dead
        recovered = _create(fresh, fake, company, clock=clock)
        assert recovered.outcome == OUTCOME_RECOVERED
        assert recovered.doc_no == "SO-000501"
        assert len(fake.book) == 1
        assert fake.count("/api/SalesOrder") == 0
    finally:
        fresh.close()


def test_read_back_that_cannot_confirm_never_writes(db, fake, allow_test_db):
    company = _company(db, fake)
    fake.before_create = lambda request: (_ for _ in ()).throw(
        httpx.ReadTimeout("t", request=request)
    )
    _create(db, fake, company)
    fake.before_create = None
    # A full page of OTHER orders: the read-back cannot prove absence.
    for n in range(3):
        fake.book.append({"DocNo": f"SO-X{n}", "DocKey": 900 + n, "Ref": f"EW-OTHER-{n}", "Cancelled": "F", "SODTL": []})
    fake.read_cap_override = 3
    fake.calls.clear()

    svc = _service(db, fake)
    svc.read_back_cap = 3
    result = svc.create_sales_order(DEFAULT_TENANT_ID, company.id, "EW-000101", HEADER, LINES)

    assert result.outcome == OUTCOME_UNKNOWN
    assert fake.count("/api/SalesOrder") == 0
    assert _row(db, company).status == SO_UNKNOWN


def test_every_call_is_logged_masked_and_tagged_with_the_order_number(db, fake, allow_test_db):
    company = _company(db, fake)
    _create(db, fake, company)

    rows = (
        db.query(IntegrationActivity)
        .filter(IntegrationActivity.external_ref == "EW-000101")
        .all()
    )
    operations = [r.operation for r in rows]
    assert "POST /api/Server/Login" in operations
    assert "POST /api/SalesOrder" in operations
    blob = json.dumps([[r.request_summary_json, r.response_summary_json, r.error_message] for r in rows])
    assert "secret-pw" not in blob
    assert JWT not in blob


def test_the_ledger_is_tenant_scoped(db, fake, allow_test_db):
    company = _company(db, fake)
    _create(db, fake, company)
    svc = _service(db, fake)
    assert svc.get(DEFAULT_TENANT_ID, company.id, "EW-000101") is not None
    assert svc.get(OTHER_TENANT_ID, company.id, "EW-000101") is None


# ── cancel ────────────────────────────────────────────────────────────────────


def test_cancel_cancels_once_and_is_then_a_no_op(db, fake, allow_test_db):
    company = _company(db, fake)
    _create(db, fake, company)
    fake.calls.clear()

    result = _cancel(db, fake, company)
    assert result.outcome == OUTCOME_CANCELLED
    assert result.doc_no == "SO-000501"
    sent = [c for c in fake.calls if c["path"] == "/api/SalesOrder/CancelSalesOrder"][0]["body"]
    assert sent == {"DocNo": ["SO-000501"], "Cancelled": True}
    row = _row(db, company)
    assert row.status == SO_CANCELLED
    assert row.cancel_reason == "customer refund"
    assert fake.book[0]["Cancelled"] == "T"

    fake.calls.clear()
    again = _cancel(db, fake, company)
    assert again.outcome == OUTCOME_ALREADY_CANCELLED
    assert fake.calls == []


def test_cancel_of_an_unknown_order_number_is_a_clear_no_op(db, fake, allow_test_db):
    company = _company(db, fake)
    result = _cancel(db, fake, company, ew="EW-009999")
    assert result.outcome == OUTCOME_NOT_FOUND
    assert fake.calls == []


def test_a_delivered_or_invoiced_so_is_never_cancelled(db, fake, allow_test_db):
    company = _company(db, fake)
    _create(db, fake, company)
    fake.book[0]["SODTL"][1]["TransferedQty"] = 1.0
    fake.calls.clear()

    result = _cancel(db, fake, company)

    assert result.outcome == OUTCOME_NOT_CANCELLABLE
    assert "delivered or invoiced" in result.message
    assert fake.count("/api/SalesOrder/CancelSalesOrder") == 0
    assert _row(db, company).status == SO_SYNCED


def test_an_so_already_cancelled_in_autocount_is_recorded_without_a_call(db, fake, allow_test_db):
    company = _company(db, fake)
    _create(db, fake, company)
    fake.book[0]["Cancelled"] = "T"
    fake.calls.clear()

    result = _cancel(db, fake, company)

    assert result.outcome == OUTCOME_ALREADY_CANCELLED
    assert fake.count("/api/SalesOrder/CancelSalesOrder") == 0
    assert _row(db, company).status == SO_CANCELLED


def test_cancel_while_the_create_outcome_is_unknown_reads_back_first(db, fake, allow_test_db):
    company = _company(db, fake)
    fake.on_create = lambda request, doc: (_ for _ in ()).throw(
        httpx.ReadTimeout("t", request=request)
    )
    _create(db, fake, company)
    fake.on_create = None
    fake.calls.clear()

    result = _cancel(db, fake, company)

    assert result.outcome == OUTCOME_CANCELLED
    assert fake.book[0]["Cancelled"] == "T"
    assert _row(db, company).status == SO_CANCELLED


def test_create_after_cancel_never_makes_a_new_so(db, fake, allow_test_db):
    company = _company(db, fake)
    _create(db, fake, company)
    _cancel(db, fake, company)
    fake.calls.clear()

    result = _create(db, fake, company)

    assert result.outcome == OUTCOME_EXISTING
    assert result.status == SO_CANCELLED
    assert len(fake.book) == 1
    assert fake.calls == []


# ── HTTP surface ──────────────────────────────────────────────────────────────


def _auth(client) -> Dict[str, str]:
    response = client.post("/auth/login", json={"email": "demo@example.com", "password": "demo1234"})
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_routes_require_authentication(client):
    for method, path in (
        ("post", "/autocount/companies/x/sales-orders"),
        ("post", "/autocount/companies/x/sales-orders/EW-1/cancel"),
        ("get", "/autocount/companies/x/sales-orders/EW-1"),
        ("patch", "/autocount/companies/x/sales-order-writes"),
    ):
        kwargs = {"json": {}} if method in ("post", "patch") else {}
        assert getattr(client, method)(path, **kwargs).status_code in (401, 403)


def test_routes_create_read_and_cancel(client, session_factory, fake, allow_test_db, monkeypatch):
    import modules.autocount.services.so_write_service as module

    monkeypatch.setattr(module, "DEFAULT_TRANSPORT_FACTORY", fake.client)
    setup = session_factory()
    try:
        company = _company(setup, fake, enabled=False)
        company_id = company.id
    finally:
        setup.close()
    headers = _auth(client)

    off = client.post(
        f"/autocount/companies/{company_id}/sales-orders",
        json={"orderRef": "EW-000101", "header": HEADER, "lines": LINES},
        headers=headers,
    )
    assert off.status_code == 409

    on = client.patch(
        f"/autocount/companies/{company_id}/sales-order-writes",
        json={"enabled": True},
        headers=headers,
    )
    assert on.status_code == 200 and on.json()["soWriteEnabled"] is True

    created = client.post(
        f"/autocount/companies/{company_id}/sales-orders",
        json={"orderRef": "EW-000101", "header": HEADER, "lines": LINES},
        headers=headers,
    )
    assert created.status_code == 200, created.text
    assert created.json()["outcome"] == "created"
    assert created.json()["docNo"] == "SO-000501"

    got = client.get(f"/autocount/companies/{company_id}/sales-orders/EW-000101", headers=headers)
    assert got.status_code == 200 and got.json()["status"] == SO_SYNCED

    cancelled = client.post(
        f"/autocount/companies/{company_id}/sales-orders/EW-000101/cancel",
        json={"reason": "refund"},
        headers=headers,
    )
    assert cancelled.status_code == 200 and cancelled.json()["outcome"] == "cancelled"

    bad = client.post(
        f"/autocount/companies/{company_id}/sales-orders",
        json={"orderRef": "", "header": HEADER, "lines": LINES},
        headers=headers,
    )
    assert bad.status_code == 422

    missing = client.get(f"/autocount/companies/{company_id}/sales-orders/EW-404", headers=headers)
    assert missing.status_code == 404
