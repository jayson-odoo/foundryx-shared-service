"""SS-AUTOCOUNT-SIMULATE: per-company AutoCount simulate mode.

Headline rule (owner, 3 Dec): a non-production shared service can never write to a live AutoCount book.
Outside production every company is SIMULATED by default (answers from the in-memory fake vendor, AutoCount
never called); a real write off production is allowed only to the test book (db3). Production is unchanged
and refuses simulate.

The rig is the plan 57 gateway rig (``Gw`` over ``OpHarness``): its company has a db3 write connection and its
injected factories talk to ``h.vendor``. In simulate mode those factories must never be used: ``h.vendor``
seeing a call, the server gate or the pooled client being touched = AutoCount would have been called.
"""

from __future__ import annotations

import copy
import json
import logging
from typing import Any, Dict

import pytest

from app.config import settings
from app.models import DEFAULT_TENANT_ID
from modules.autocount.models import AcWriteMode
from modules.autocount.write_back import guard, simulate
from modules.autocount.write_back.fake_vendor import FakeAutoCountVendor
from tests.test_autocount_write_back_gateway_qtso import PREFIX, Gw, create_body
from tests.test_autocount_write_back_operations import OpHarness, db, h  # noqa: F401
from tests.write_back_host_pin import pin_test_write_host  # noqa: F401

pytestmark = pytest.mark.simulate_default  # the environment's true default (simulate off production)

VOLATILE = ("actionId", "operationId")


@pytest.fixture
def gw(h, db):
    h.delete_on()
    return Gw(h, db)


@pytest.fixture
def auth_headers(client):
    r = client.post("/auth/login", json={"email": "demo@example.com", "password": "demo1234"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def no_autocount(monkeypatch):
    """Spies on every road to AutoCount: the server gate (every real read / write), the pooled client and the
    line-notes SQL source. Any use fails the test."""
    from modules.autocount import http_client
    from modules.autocount.http_source import server_gate
    from modules.autocount.write_back import client as client_mod, frame as frame_mod, reader as reader_mod

    hits_ref: list = []

    def boom(name):
        def _f(*_a, **_kw):
            hits_ref[0].append(name)
            raise AssertionError(f"AutoCount reached via {name}")
        return _f

    real = (server_gate.send_as_person, http_client.shared_autocount_client)
    monkeypatch.setattr(server_gate, "send_as_person", boom("server_gate.send_as_person"))
    for mod in (http_client, client_mod, reader_mod):  # the name is imported directly into client / reader
        monkeypatch.setattr(mod, "shared_autocount_client", boom("shared_autocount_client"))
    monkeypatch.setattr(frame_mod.WriteFrame, "_line_notes_source", boom("line_notes_source"))

    class Spy(list):
        def release(self) -> None:
            """Real roads back (the line-notes source stays off: no SQL database in the rig)."""
            monkeypatch.setattr(server_gate, "send_as_person", real[0])
            for mod in (http_client, client_mod, reader_mod):
                monkeypatch.setattr(mod, "shared_autocount_client", real[1])
            monkeypatch.setattr(frame_mod.WriteFrame, "_line_notes_source", lambda self, company: None)

    spy = Spy()
    hits_ref.append(spy)
    return spy


def _strip(body: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in body.items() if k not in VOLATILE and k != simulate.MARKER_FIELD}
    return out


def _mode_row(db, company) -> AcWriteMode:
    db.expire_all()
    return db.query(AcWriteMode).filter(AcWriteMode.company_id == company.id).one_or_none()


# ── default + spy: simulate on -> AutoCount never called ─────────────────────

def test_off_prod_default_is_simulate_and_autocount_is_never_called(client, gw, db, no_autocount, caplog):
    assert settings.environment != "production"
    assert simulate.effective_mode(db, gw.h.company) == simulate.SIMULATE
    caplog.set_level("WARNING", logger="modules.autocount.write_back.simulate")
    r = client.post(f"{PREFIX}/documents/sales-orders", json=create_body("SO"), headers=gw.hdr("sim-1"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["outcome"] == "done" and body[simulate.MARKER_FIELD] is True
    assert r.headers[simulate.MARKER_HEADER] == "true"
    assert body["docNo"] == "SO-000001" and body["document"]["Details"][0]["ItemCode"] == "ITEM-1"
    gw.h.no_http()  # the injected real-mode vendor saw nothing
    assert gw.h.factory_urls == []  # the injected client factory was never even built
    assert no_autocount == []
    # WARNING+ so it survives a server with no root log handler (uvicorn's default): an INFO line was dropped.
    assert any(simulate.LOG_TAG in rec.getMessage() and rec.levelno >= logging.WARNING for rec in caplog.records)


def test_simulated_read_back_survives_a_restart(client, gw, db, no_autocount, session_factory):
    r = client.post(f"{PREFIX}/documents/sales-orders", json=create_body("SO"), headers=gw.hdr("sim-2"))
    doc_key = r.json()["docKey"]
    # a "restart": a brand-new session and service, nothing in memory
    fresh = session_factory()
    try:
        from modules.autocount.write_back.primitives import PrimitiveService

        res = PrimitiveService(fresh).read_doc(tenant_id=DEFAULT_TENANT_ID, company_id=gw.h.company.id,
                                               kind="SO", doc_key=doc_key, doc_date=None)
    finally:
        fresh.close()
    assert res.outcome == "done" and res.document["DocKey"] == doc_key
    row = _mode_row(db, gw.h.company)
    assert row.mode is None and len(row.state_json["docs"]["SO"]) == 1  # state persisted, setting untouched
    gw.h.no_http()


# ── contract shape: simulated answer == real answer over the same fake vendor ─

def test_simulated_answer_has_the_exact_real_contract_shape(client, gw, db, no_autocount, monkeypatch):
    sim = client.post(f"{PREFIX}/documents/sales-orders", json=create_body("SO"), headers=gw.hdr("shape-sim"))
    assert sim.status_code == 200
    assert no_autocount == []
    simulate.set_mode(db, gw.h.company, simulate.REAL)
    no_autocount.release()  # real mode goes through the injected fake vendor, server gate included
    real = client.post(f"{PREFIX}/documents/sales-orders", json=create_body("SO"), headers=gw.hdr("shape-real"))
    assert real.status_code == 200, real.text
    assert simulate.MARKER_FIELD not in real.json() and simulate.MARKER_HEADER not in real.headers
    assert _strip(sim.json()) == _strip(real.json())
    assert set(sim.json()) == set(real.json()) | {simulate.MARKER_FIELD}


def test_link_flow_reads_back_the_so_link_like_autocount(client, gw, db, no_autocount):
    """The CRM sets from_so_line_ref from the PO row's read-back: in simulate mode the link lands and reads
    back FromSODtlKey exactly as db3 does."""
    so = client.post(f"{PREFIX}/documents/sales-orders", json=create_body("SO"), headers=gw.hdr("l-so")).json()
    po = client.post(f"{PREFIX}/documents/purchase-orders", json=create_body("PO"), headers=gw.hdr("l-po")).json()
    so_row, po_row = so["document"]["Details"][0], po["document"]["Details"][0]
    r = client.post(f"{PREFIX}/po-links", headers=gw.hdr("l-link"), json={
        "companyCode": "SRT", "poDocKey": po["docKey"], "poDtlKey": po_row["DtlKey"],
        "soDocKey": so["docKey"], "soDtlKey": so_row["DtlKey"], "qty": 2,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body[simulate.MARKER_FIELD] is True and body["outcome"] == "done"
    assert body["detail"]["FromSODtlKey"] == so_row["DtlKey"]
    gw.h.no_http()


# ── off = unchanged ──────────────────────────────────────────────────────────

def test_real_mode_is_unchanged_behaviour(client, gw, db, monkeypatch):
    simulate.set_mode(db, gw.h.company, simulate.REAL)
    r = client.post(f"{PREFIX}/documents/sales-orders", json=create_body("SO"), headers=gw.hdr("real-1"))
    assert r.status_code == 200, r.text
    assert simulate.MARKER_FIELD not in r.json()
    assert [c.leaf for c in gw.h.vendor.writes()] == ["newsalesorder"]
    assert (_mode_row(db, gw.h.company).state_json or None) is None  # no simulated book touched


# ── production: unchanged, simulate refused ─────────────────────────────────

def test_production_refuses_to_turn_simulate_on(db, gw, monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")
    with pytest.raises(simulate.WriteModeError) as exc:
        simulate.set_mode(db, gw.h.company, simulate.SIMULATE)
    assert exc.value.code == simulate.SIMULATE_NOT_ALLOWED_IN_PRODUCTION
    assert _mode_row(db, gw.h.company) is None


def test_production_never_simulates_even_with_a_stored_simulate_row(db, gw, monkeypatch):
    simulate.set_mode(db, gw.h.company, simulate.SIMULATE)  # e.g. a database copied from dev
    monkeypatch.setattr(settings, "environment", "production")
    assert simulate.default_mode() == simulate.REAL
    assert simulate.effective_mode(db, gw.h.company) == simulate.REAL


@pytest.mark.parametrize("env", ["prod", "Production", "staging", "development"])
def test_one_production_check_for_the_guard_and_simulate(monkeypatch, env):
    """Anything but exactly ``production`` is not production for BOTH the write guard and simulate mode."""
    monkeypatch.setattr(settings, "environment", env)
    monkeypatch.setattr(settings, "autocount_write_allowed_books", "db1,db3")
    assert simulate.is_production() is guard.is_production() is False
    assert simulate.default_mode() == simulate.SIMULATE and guard.writable_books() == frozenset({"db3"})


def test_production_route_refuses_simulate(client, gw, db, monkeypatch, auth_headers):
    monkeypatch.setattr(settings, "environment", "production")
    r = client.put(f"/autocount/companies/{gw.h.company.id}/write-mode", json={"mode": "simulate"},
                   headers=auth_headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == simulate.SIMULATE_NOT_ALLOWED_IN_PRODUCTION


# ── off production: real writes only to the test book ───────────────────────

@pytest.mark.parametrize("book", ["db1", "db2"])
def test_off_prod_live_books_are_never_writable_even_when_listed(monkeypatch, book):
    monkeypatch.setattr(settings, "autocount_write_allowed_books", "db1,db2,db3")
    assert book not in guard.writable_books()
    with pytest.raises(guard.WriteNotAllowed):
        guard.assert_write_allowed(f"https://ac.example.test/api/{book}")
    assert "db3" in guard.writable_books()


def _point_at(db, h, book: str) -> None:
    conn = h._connection(f"https://ac.example.test/api/{book}", DEFAULT_TENANT_ID)
    h.company.write_connection_id = conn.id
    db.commit()


def test_off_prod_real_mode_refused_for_a_live_book(db, h):
    _point_at(db, h, "db1")
    with pytest.raises(simulate.WriteModeError) as exc:
        simulate.set_mode(db, h.company, simulate.REAL)
    assert exc.value.code == simulate.REAL_WRITE_TEST_BOOK_ONLY
    assert simulate.effective_mode(db, h.company) == simulate.SIMULATE


def test_off_prod_real_write_to_a_live_book_is_refused_with_a_plain_reason(client, gw, db):
    simulate.set_mode(db, gw.h.company, simulate.REAL)  # allowed: db3
    _point_at(db, gw.h, "db1")  # then someone re-points the company at a live book
    r = client.post(f"{PREFIX}/documents/sales-orders", json=create_body("SO"), headers=gw.hdr("db1-1"))
    assert r.status_code == 403, r.text
    body = r.json()
    assert body["errorCode"] == "WRITE_NOT_ALLOWED" and "not the production system" in body["message"]
    assert _no_book_or_host_named(body)
    gw.h.no_http()


def _no_book_or_host_named(body: Dict[str, Any]) -> bool:
    """The answer names neither the live book nor the host. The random ids are left out: a uuid4 such as
    ``ffdb1a11-...`` holds "db1" about once in 130 runs (CI run 49558344647), which is not a leak."""
    text = json.dumps({k: v for k, v in body.items() if k not in VOLATILE})
    return "db1" not in text and "ac.example.test" not in text


def test_the_live_book_check_ignores_a_random_id_that_spells_db1():
    """SS-FLAKY-AUTOCOUNT-SIM red-first: the exact CI answer that failed, and the same answer naming the book."""
    ci = {"operationId": None, "actionId": "ffdb1a11-b295-4455-9855-e00cb000619c", "outcome": "refused",
          "errorCode": "WRITE_NOT_ALLOWED", "message": "This is not the production system.", "document": None}
    assert _no_book_or_host_named(ci)
    assert not _no_book_or_host_named({**ci, "message": "refused for db1"})
    assert not _no_book_or_host_named({**ci, "detail": "https://ac.example.test/api/db3"})


# ── no mixing ───────────────────────────────────────────────────────────────

def test_direct_real_book_paths_refuse_a_simulated_company(db, h):
    from modules.autocount.write_back.pull_docs import CompanySimulated, write_base_url

    with pytest.raises(CompanySimulated):
        write_base_url(db, h.company)


def test_a_frame_keeps_its_mode_when_the_setting_flips_mid_request(db, h, no_autocount):
    from modules.autocount.write_back.primitives import PrimitiveService

    svc = PrimitiveService(db, **h.factories())
    assert svc.simulating(h.company) is True
    simulate.set_mode(db, h.company, simulate.REAL)
    assert svc.simulating(h.company) is True  # pinned: this request stays simulated
    base, refusal = svc._resolve_write_base_url(h.company)
    assert refusal is None and base == simulate.SIM_BASE_URL


def test_simulated_url_without_a_book_is_never_sent(db, h):
    from modules.autocount.write_back.client import AutoCountWriteClient
    from modules.autocount.write_back.primitives import PrimitiveService

    with pytest.raises(guard.WriteNotAllowed):
        AutoCountWriteClient(simulate.SIM_BASE_URL)  # a real client refuses the simulated URL itself
    with pytest.raises(guard.WriteNotAllowed):
        PrimitiveService(db)._client_for(simulate.SIM_BASE_URL)


# ── admin setting ───────────────────────────────────────────────────────────

def test_admin_route_reads_sets_and_resets(client, gw, db, auth_headers, no_autocount):
    url = f"/autocount/companies/{gw.h.company.id}/write-mode"
    view = client.get(url, headers=auth_headers).json()
    assert view["mode"] == "simulate" and view["setting"] is None and view["realAllowed"] is True
    client.post(f"{PREFIX}/documents/sales-orders", json=create_body("SO"), headers=gw.hdr("adm-1"))
    assert client.get(url, headers=auth_headers).json()["simulatedBook"]["SO"] == 1
    reset = client.post(f"{url}/reset-book", headers=auth_headers).json()
    assert reset["simulatedBook"]["SO"] == 0 and reset["mode"] == "simulate"
    real = client.put(url, json={"mode": "real"}, headers=auth_headers)
    assert real.status_code == 200 and real.json()["mode"] == "real"
    bad = client.put(url, json={"mode": "live"}, headers=auth_headers)
    assert bad.status_code == 422


def test_admin_route_is_tenant_scoped(client, gw, db, auth_headers):
    from modules.autocount.models import AcCompany

    other = AcCompany(tenant_id="other-tenant", connection_id="x", database_name="OTHER", company_name="",
                      name="OTHER", is_active=True)
    db.add(other)
    db.commit()
    r = client.get(f"/autocount/companies/{other.id}/write-mode", headers=auth_headers)
    assert r.status_code == 404


def test_vendor_state_round_trips():
    v = FakeAutoCountVendor()
    v._numbers["SO"] = 4
    v.projects["p-1"] = {"ProjNo": "P-1"}
    again = FakeAutoCountVendor.from_state(copy.deepcopy(v.to_state()))
    assert again.to_state() == v.to_state()
    assert FakeAutoCountVendor.from_state({"v": 999}).to_state() == FakeAutoCountVendor().to_state()


# ── review round 1 ──────────────────────────────────────────────────────────

def test_write_capabilities_names_the_simulated_book(client, gw, db, no_autocount):
    r = client.get(f"{PREFIX}/write-capabilities?companyCode=SRT", headers=gw.hdr(None))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body[simulate.MARKER_FIELD] is True
    assert simulate.SIM_BOOK in r.text and "db3" not in r.text


def test_read_back_works_for_a_company_with_a_live_sql_source(client, gw, db, no_autocount, monkeypatch):
    """A crew copy of a real company has an SQL source (a live book for the test-company check): simulated, its
    create AND its read-back both run."""
    from modules.autocount.write_back import guard as guard_mod

    def live(*_a, **_kw):
        raise guard_mod.WriteConnectionError("WRITE_COMPANY_NOT_TEST")

    monkeypatch.setattr(guard_mod, "assert_test_company", live)
    made = client.post(f"{PREFIX}/documents/sales-orders", json=create_body("SO"), headers=gw.hdr("sql-1"))
    assert made.status_code == 200, made.text
    got = client.get(f"{PREFIX}/documents/so/{made.json()['docKey']}?companyCode=SRT", headers=gw.hdr(None))
    assert got.status_code == 200 and got.json()["outcome"] == "done", got.text


def test_mode_switch_refused_while_a_write_is_open(db, h):
    from datetime import datetime, timezone

    from modules.autocount.models import AcWriteAction

    db.add(AcWriteAction(tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id, action="edit_doc", doc_type="SO",
                         doc_key=1, outcome="in_flight", created_at=datetime.now(timezone.utc)))
    db.commit()
    with pytest.raises(simulate.WriteModeError) as exc:
        simulate.set_mode(db, h.company, simulate.REAL)
    assert exc.value.code == simulate.WRITES_OPEN
    simulate.set_mode(db, h.company, simulate.SIMULATE)  # no change of mode: allowed


def test_refusal_before_the_service_carries_the_marker_field(client, gw, db, no_autocount):
    r = client.post(f"{PREFIX}/documents/sales-orders/abc/cancel", json={"companyCode": "SRT"}, headers=gw.hdr("bad-1"))
    assert 400 <= r.status_code < 500
    assert r.json()[simulate.MARKER_FIELD] is True and r.headers[simulate.MARKER_HEADER] == "true"


def test_unavailable_book_is_a_transport_error_not_a_500(db, h, monkeypatch):
    import httpx
    from sqlalchemy.exc import OperationalError

    book = simulate.SimulatedBook(db.get_bind(), DEFAULT_TENANT_ID, h.company.id)

    def broken(*_a, **_kw):
        raise OperationalError("SELECT", {}, Exception("lock timeout"))

    monkeypatch.setattr(simulate.WriteModeRepository, "get_or_add", broken)
    with pytest.raises(httpx.ConnectError):
        book.handle(httpx.Request("GET", simulate.SIM_BASE_URL + "/location"))


def test_a_simulated_link_never_touches_the_database_off_the_request_thread(client, gw, db, no_autocount):
    """SS-FLAKY-AUTOCOUNT-SIM red-first: the link's target read may run on a side thread (SS-AUTOCOUNT-SPEEDUP),
    which is only safe while that read does no database work. A simulated book IS database work (load, answer,
    save), so a simulated link must keep every statement on the request's own thread. Broken, the two threads
    shared one connection: the IndexError / 202 pending_verification of CI run 49535358502."""
    import threading

    from sqlalchemy import event

    so = client.post(f"{PREFIX}/documents/sales-orders", json=create_body("SO"), headers=gw.hdr("t-so")).json()
    po = client.post(f"{PREFIX}/documents/purchase-orders", json=create_body("PO"), headers=gw.hdr("t-po")).json()
    threads: list = []

    def seen(*_a, **_kw):
        threads.append(threading.current_thread().name)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", seen)
    try:
        r = client.post(f"{PREFIX}/po-links", headers=gw.hdr("t-link"), json={
            "companyCode": "SRT", "poDocKey": po["docKey"], "poDtlKey": po["document"]["Details"][0]["DtlKey"],
            "soDocKey": so["docKey"], "soDtlKey": so["document"]["Details"][0]["DtlKey"], "qty": 2,
        })
    finally:
        event.remove(engine, "before_cursor_execute", seen)
    assert r.status_code == 200, r.text
    assert threads and not [t for t in threads if t.startswith("ac-side-read")]


def test_a_link_request_never_re_reads_the_mode(client, gw, db, no_autocount, monkeypatch):
    """No mixing inside one request: after the gateway resolved the mode, every later read of the setting
    answers REAL; the link (its split-link inner service included) must still run fully simulated."""
    so = client.post(f"{PREFIX}/documents/sales-orders", json=create_body("SO"), headers=gw.hdr("m-so")).json()
    po = client.post(f"{PREFIX}/documents/purchase-orders", json=create_body("PO"), headers=gw.hdr("m-po")).json()
    calls = []
    real_is_simulated = simulate.is_simulated

    def flips(db_, company):
        calls.append(company.id)
        return real_is_simulated(db_, company) if len(calls) == 1 else False

    monkeypatch.setattr(simulate, "is_simulated", flips)
    r = client.post(f"{PREFIX}/po-links", headers=gw.hdr("m-link"), json={
        "companyCode": "SRT", "poDocKey": po["docKey"], "poDtlKey": po["document"]["Details"][0]["DtlKey"],
        "soDocKey": so["docKey"], "soDtlKey": so["document"]["Details"][0]["DtlKey"], "qty": 1,  # part of the row: the split link
    })
    assert r.status_code == 200, r.text
    assert r.json()[simulate.MARKER_FIELD] is True and r.json()["outcome"] == "done"
    gw.h.no_http()
    assert no_autocount == []
