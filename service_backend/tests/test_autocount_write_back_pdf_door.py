"""SS-PDF-DOOR (SOC-214): ``GET /api/v1/autocount/documents/{kind}/{docKey}/pdf``.

The captain's ask: the invoice PDF drawn by AutoCount itself, through a print door on the AutoCount PC.
The door is a stand-in (``fake_print_door.FakePrintDoor``) behind the same contract the vendor and our
own helper share. The route reuses the B6 document read's key and company scope, needs no write connection
or write-book check (SOC-248 ruling), never writes and stores no PDF; the door address and each kind's default layout are connection settings (unset = off).
"""

from __future__ import annotations

import pytest

from app.main import app
from app.models import DEFAULT_TENANT_ID
from modules.autocount.write_back import deps
from modules.autocount.write_back.fake_print_door import PDF_BYTES, FakePrintDoor
from modules.autocount.models import AcApiCallLog, AcWriteAction
from tests.test_autocount_write_back_gateway import _hdr, _key
from tests.test_autocount_write_back_gateway_qtso import PREFIX, code, gw, no_secret  # noqa: F401
from tests.test_autocount_write_back_operations import db, h  # noqa: F401
from tests.write_back_host_pin import pin_test_write_host  # noqa: F401

DOOR_URL = "https://door.example.test/api/print"
KIND_TYPES = {"iv": "IV", "cs": "CS", "cn": "CN", "dn": "DN"}


@pytest.fixture
def door(gw):
    from app.models import Connection

    fake = FakePrintDoor()
    conn = gw.db.get(Connection, gw.h.company.write_connection_id)
    conn.config_json = {**conn.config_json, "printDoorUrl": DOOR_URL,
                        **{f"printLayout{t}": f"{t} Standard" for t in KIND_TYPES.values()}}
    gw.db.commit()
    service = gw.h.service()
    service.print_transport = fake.transport
    app.dependency_overrides[deps.get_primitive_service] = lambda: service
    for kind, doc_type in KIND_TYPES.items():
        fake.seed(doc_type, 7000, f"{doc_type}-0001")
    yield fake


def _pdf(client, gw, kind="iv", key=7000, query="companyCode=SRT", headers=None):
    return client.get(f"{PREFIX}/documents/{kind}/{key}/pdf?{query}",
                      headers=headers if headers is not None else _hdr(gw.plain))


@pytest.mark.parametrize("kind", ["iv", "cs", "cn", "dn"])
def test_answers_the_pdf_named_by_its_docno(client, gw, door, kind):
    r = _pdf(client, gw, kind)
    assert r.status_code == 200, r.text
    assert r.content == PDF_BYTES
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"] == f'attachment; filename="{KIND_TYPES[kind]}-0001.pdf"'
    assert r.headers["cache-control"] == "no-store"
    sent = door.calls[-1].url
    assert sent.params["DocType"] == KIND_TYPES[kind] and sent.params["DocKey"] == "7000"
    assert sent.params["ReportName"] == f"{KIND_TYPES[kind]} Standard"  # the connection's default layout


def test_report_name_overrides_the_default_layout(client, gw, door):
    assert _pdf(client, gw, query="companyCode=SRT&reportName=Tax%20Invoice%20BM").status_code == 200
    assert door.calls[-1].url.params["ReportName"] == "Tax Invoice BM"


def test_never_writes_and_logs_one_call_row(client, gw, door):
    _pdf(client, gw)
    assert gw.h.vendor.writes() == [] and gw.db.query(AcWriteAction).count() == 0
    rows = gw.db.query(AcApiCallLog).filter(AcApiCallLog.doc_type == "IV").all()
    assert len(rows) == 1
    row = rows[0]
    assert row.method == "GET" and row.path.startswith("/DocumentPDFbydockey?") and row.response_status == 200
    assert row.doc_key == 7000 and row.response_body == f"PDF {len(PDF_BYTES)} bytes"


@pytest.mark.parametrize("mode,status,error", [
    ("timeout", 504, "RENDER_TIMEOUT"), ("connect", 502, "UNREACHABLE"),
    ("html", 502, "NOT_A_PDF"), ("huge", 502, "NOT_A_PDF"), ("error", 502, "UNREACHABLE"),
])
def test_door_failures_answer_a_coded_error(client, gw, door, mode, status, error):
    door.mode = mode
    r = _pdf(client, gw)
    assert r.status_code == status and r.json()["code"] == error and r.json()["message"]
    no_secret(r)


def test_unknown_document_is_404_doc_not_found(client, gw, door):
    r = _pdf(client, gw, key=99)
    assert r.status_code == 404 and r.json()["code"] == "DOC_NOT_FOUND"


def test_unset_door_or_layout_is_503_pdf_not_set_up(client, gw, door):
    from app.models import Connection

    conn = gw.db.get(Connection, gw.h.company.write_connection_id)
    conn.config_json = {k: v for k, v in conn.config_json.items() if k != "printLayoutIV"}
    gw.db.commit()
    r = _pdf(client, gw, "iv")
    assert r.status_code == 503 and r.json()["code"] == "PDF_NOT_SET_UP"
    assert _pdf(client, gw, "cs").status_code == 200  # another kind keeps its own layout
    conn.config_json = {k: v for k, v in conn.config_json.items() if k != "printDoorUrl"}
    gw.db.commit()
    assert _pdf(client, gw, "cs").json()["code"] == "PDF_NOT_SET_UP"
    assert len(door.calls) == 1  # nothing was sent for an unset door


def test_gates_match_the_document_read(client, gw, door, db):
    assert client.get(f"{PREFIX}/documents/iv/7000/pdf?companyCode=SRT").status_code == 401
    _row, plain = _key(db, [gw.h.company.id])  # pull scope only
    r = _pdf(client, gw, headers=_hdr(plain))
    assert r.status_code == 403 and code(r) == "SCOPE_REQUIRED"
    assert _pdf(client, gw, query="").status_code == 422
    assert _pdf(client, gw, "qt").status_code == 404
    assert _pdf(client, gw, key="abc").status_code == 422
    assert _pdf(client, gw, query="companyCode=SRT&reportName=" + "x" * 101).status_code == 422
    assert door.calls == []


def _give_door(gw, conn_id, url=DOOR_URL, api_key=None):
    from app.models import Connection
    from app.secrets import decrypt_secret, encrypt_secret

    conn = gw.db.get(Connection, conn_id)
    conn.config_json = {**conn.config_json, "printDoorUrl": url,
                        **{f"printLayout{t}": f"{t} Standard" for t in KIND_TYPES.values()}}
    if api_key:
        conn.credentials_json = encrypt_secret({**decrypt_secret(conn.credentials_json), "apiKey": api_key})
    gw.db.commit()


def test_a_book_outside_the_write_list_still_gets_its_pdf(client, gw, door):
    # the captain's ruling (SOC-248): the door is a read, so a book no write may reach (Mocha's) is served
    from app.models import Connection
    from tests.test_autocount_write_back_service import DB1

    source = gw.db.get(Connection, gw.h.company.connection_id)
    source.config_json = {k: v for k, v in source.config_json.items() if not k.startswith("print")}
    conn = gw.h._connection(DB1, DEFAULT_TENANT_ID)  # DB1 is outside the write list: a write is refused
    _give_door(gw, conn.id)
    gw.h.company.write_connection_id = conn.id
    gw.db.commit()
    assert _pdf(client, gw).status_code == 200
    assert len(door.calls) == 1


def test_the_door_comes_from_the_source_connection_with_no_write_connection(client, gw, door):
    from app.models import Connection

    old = gw.db.get(Connection, gw.h.company.connection_id)
    old.config_json = {k: v for k, v in old.config_json.items() if not k.startswith("print")}
    source = gw.h._connection("https://ac.example.test/api/db3", DEFAULT_TENANT_ID)
    _give_door(gw, source.id)
    gw.h.company.connection_id = source.id
    gw.h.company.write_connection_id = None
    gw.db.commit()
    assert _pdf(client, gw).status_code == 200


def test_a_print_link_to_another_tenants_connection_reads_as_not_set_up(client, gw, door):
    from app.models import Connection

    other = gw.h._connection("https://ac.example.test/api/db3", "other-tenant")  # a connection of another tenant that carries a door
    _give_door(gw, other.id)
    write_conn = gw.db.get(Connection, gw.h.company.write_connection_id)
    write_conn.config_json = {k: v for k, v in write_conn.config_json.items() if not k.startswith("print")}
    gw.h.company.connection_id = other.id
    gw.db.commit()
    r = _pdf(client, gw)
    assert r.status_code == 503 and code(r) == "PDF_NOT_SET_UP"
    assert door.calls == []


def test_the_api_key_goes_only_to_a_door_on_the_books_own_host_and_only_when_reads_carry_it(client, gw, door):
    from urllib.parse import urlsplit

    from app.models import Connection

    conn = gw.db.get(Connection, gw.h.company.write_connection_id)
    own_host = urlsplit(conn.config_json["baseUrl"]).hostname
    _give_door(gw, conn.id, api_key="key-abc-123")
    conn.config_json = {**conn.config_json, "apiKeyOnReads": "yes"}
    gw.db.commit()
    assert _pdf(client, gw).status_code == 200
    assert "x-api-key" not in door.calls[-1].headers  # another host: no key
    _give_door(gw, conn.id, url=f"https://{own_host}/api/print")
    assert _pdf(client, gw).status_code == 200
    assert door.calls[-1].headers["x-api-key"] == "key-abc-123"
    conn.config_json = {**conn.config_json, "apiKeyOnReads": "no"}
    gw.db.commit()
    assert _pdf(client, gw).status_code == 200
    assert "x-api-key" not in door.calls[-1].headers  # the connection does not send its key on reads


def test_write_capabilities_list_pdf_on_only_where_the_door_is_set(client, gw, door):
    from app.models import Connection

    def pdf_entries():
        r = client.get(f"{PREFIX}/write-capabilities?companyCode=SRT", headers=_hdr(gw.plain))
        return {e["kind"]: e for e in r.json()["capabilities"] if e["op"] == "pdf"}

    on = pdf_entries()
    assert set(on) == {"iv", "cs", "cn", "dn"}
    assert all(e["enabled"] and e["reasonCode"] is None for e in on.values())
    conn = gw.db.get(Connection, gw.h.company.write_connection_id)
    conn.config_json = {k: v for k, v in conn.config_json.items() if k != "printLayoutCN"}
    gw.db.commit()
    off = pdf_entries()
    assert off["cn"] == {"op": "pdf", "kind": "cn", "enabled": False, "reasonCode": "PDF_NOT_SET_UP"}
    assert off["iv"]["enabled"] is True
    conn.config_json = {k: v for k, v in conn.config_json.items() if not k.startswith("print")}
    gw.db.commit()
    assert all(not e["enabled"] and e["reasonCode"] == "PDF_NOT_SET_UP" for e in pdf_entries().values())


def test_pdf_entries_stay_on_when_writes_are_off(client, gw, door):
    from app.models import Connection

    old = gw.db.get(Connection, gw.h.company.connection_id)
    old.config_json = {k: v for k, v in old.config_json.items() if not k.startswith("print")}
    source = gw.h._connection("https://ac.example.test/api/db3", DEFAULT_TENANT_ID)
    _give_door(gw, source.id)
    gw.h.company.connection_id = source.id
    gw.h.company.write_connection_id = None
    gw.db.commit()
    caps = client.get(f"{PREFIX}/write-capabilities?companyCode=SRT", headers=_hdr(gw.plain)).json()["capabilities"]
    assert all(e["enabled"] for e in caps if e["op"] == "pdf")
    assert all(e["reasonCode"] == "WRITE_DISABLED" for e in caps if e["op"] != "pdf")


def test_an_unknown_layout_is_422_and_not_a_failed_request(client, gw, door, fake_gate):
    door.layouts = ["IV Standard"]
    for _ in range(3):
        r = _pdf(client, gw, query="companyCode=SRT&reportName=Typo")
        assert r.status_code == 422 and r.json()["code"] == "INVALID_REQUEST"
    assert fake_gate.stopped_until(DOOR_URL, tenant_id=DEFAULT_TENANT_ID) is None
    assert _pdf(client, gw, query="companyCode=SRT&reportName=IV%20Standard").status_code == 200


def test_a_saved_default_layout_the_door_lacks_is_a_setup_fault_not_the_callers(client, gw, door):
    door.layouts = ["Another Layout"]
    r = _pdf(client, gw)  # the caller sent no reportName
    assert r.status_code == 503 and r.json()["code"] == "PDF_NOT_SET_UP"


@pytest.fixture
def fake_gate(monkeypatch):
    import fakeredis

    from modules.autocount.http_source import server_gate

    server_gate.set_client(fakeredis.FakeStrictRedis(decode_responses=True))
    monkeypatch.setattr(server_gate, "POLL_SECONDS_USER", 0.001)
    yield server_gate
    server_gate.set_client(False)


def test_a_pdf_call_takes_the_servers_turn_as_a_person(client, gw, door, fake_gate, monkeypatch):
    seen = []
    real = fake_gate.turn

    def spy(base_url, **kw):
        seen.append((base_url, kw["priority"], kw["tenant_id"]))
        return real(base_url, **kw)

    monkeypatch.setattr(fake_gate, "turn", spy)
    assert _pdf(client, gw).status_code == 200
    assert seen == [(DOOR_URL, fake_gate.PRIORITY_USER, DEFAULT_TENANT_ID)]


def test_three_failed_door_calls_in_a_row_switch_the_safety_stop_on(client, gw, door, fake_gate):
    door.mode = "error"
    assert fake_gate.stopped_until(DOOR_URL, tenant_id=DEFAULT_TENANT_ID) is None
    for _ in range(3):
        assert _pdf(client, gw).status_code == 502
    assert fake_gate.stopped_until(DOOR_URL, tenant_id=DEFAULT_TENANT_ID) is not None
    door.mode = None
    assert _pdf(client, gw).status_code == 200  # the stop never refuses a person's call


def test_waiting_for_the_turn_does_not_eat_the_render_time(client, gw, door, monkeypatch):
    import contextlib
    import time

    from modules.autocount.http_source import server_gate
    from modules.autocount.write_back import print_door

    @contextlib.contextmanager
    def slow_turn(*_a, **_k):
        time.sleep(0.15)  # longer than the whole render budget below
        yield 0.15

    monkeypatch.setattr(server_gate, "turn", slow_turn)
    monkeypatch.setattr(print_door, "RENDER_SECONDS", 0.05)
    assert _pdf(client, gw).status_code == 200
