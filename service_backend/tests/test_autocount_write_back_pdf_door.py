"""SS-PDF-DOOR (SOC-214): ``GET /api/v1/autocount/documents/{kind}/{docKey}/pdf``.

The captain's ask: the invoice PDF drawn by AutoCount itself, through a print door on the AutoCount PC.
The door is a stand-in (``fake_print_door.FakePrintDoor``) behind the same contract the vendor and our
own helper share. The route reuses the B6 document read's key, scope and db3 guard, never writes and
stores no PDF; the door address and each kind's default layout are connection settings (unset = off).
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


def test_honours_the_db3_write_guard(client, gw, door):
    from tests.test_autocount_write_back_service import DB1

    gw.h.company.write_connection_id = gw.h._connection(DB1, DEFAULT_TENANT_ID).id
    gw.db.commit()
    r = _pdf(client, gw)
    assert r.status_code in (403, 503) and door.calls == []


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


def test_pdf_route_exists_in_the_api():
    assert "get" in app.openapi()["paths"][f"{PREFIX}/documents/{{kind}}/{{docKey}}/pdf"]
