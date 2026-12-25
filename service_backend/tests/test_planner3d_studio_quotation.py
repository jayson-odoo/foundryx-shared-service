"""Send to lead quotation (lane DESIGNER-3D-FINISH S4, plan planner3d-studio s6): the studio posts a saved version
to the CRM over the tenant's catalogue connection, for the CRM user on the ticket. The CRM decides; SS passes its
plain refusal on and keeps the quotation's number on the design."""
from __future__ import annotations

import json

import httpx
import pytest

from tests.planner3d_helpers import p3, worker_token  # noqa: F401
from tests.test_planner3d_studio_adapter import (  # noqa: F401
    BASE, CODE, USER, _design, _draft, _gateway_key, _h, _point, _studio_switches, _ticket, world,
)

from modules.planner3d.models import P3StudioDesign
from modules.planner3d.services import catalogue_service

LEAD = {"id": "7a1f0c1e-0000-4000-8000-000000000001", "code": "RL-1", "customer": "Tan Residence"}
ANSWER = {
    "created": True, "quotationId": "q1", "quotationNumber": "Q-101", "status": "draft", "itemCount": 1,
    "total": "2520.00", "revision": 1, "skippedProductCodes": [],
}


@pytest.fixture
def crm(monkeypatch):
    state = {"status": 200, "body": dict(ANSWER), "calls": []}

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"].append(request)
        if state["status"] == "down":
            raise httpx.ConnectError("down")
        return httpx.Response(state["status"], json=state["body"])

    monkeypatch.setattr(catalogue_service, "TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(catalogue_service, "assert_deliverable", lambda url, subject="": None)
    return state


@pytest.fixture
def lead_design(client, world):
    """(headers, design id) of a design opened from a CRM lead, with two toilets drawn."""
    ticket = _ticket(client, _gateway_key(world), lead=LEAD).json()["ticket"]
    out = client.post(f"{BASE}/v1/sorento/launch", json={"ticket": ticket}).json()
    h, did = _h(out["access_token"]), out["designId"]
    draft = _draft([_point(1, "SRTWC286-SH"), _point(2, "SRTWC286-SH")])
    res = client.put(f"{BASE}/v1/studio/designs/{did}/draft", json={"draft": draft}, headers={**h, "if-match": "1"})
    assert res.status_code == 200, res.text
    return h, did


def _version(client, h, did):
    assert client.post(f"{BASE}/v1/studio/designs/{did}/versions", json={}, headers=h).status_code == 201


def _sync(client, h, did, **body):
    return client.post(f"{BASE}/v1/studio/designs/{did}/sync-quotation", json=body, headers=h)


def test_send_posts_the_saved_version_for_the_person_on_the_ticket(client, crm, lead_design):
    h, did = lead_design
    _version(client, h, did)
    res = _sync(client, h, did, parts=[{"ignored": True}])
    assert res.status_code == 200, res.text
    [call] = crm["calls"]
    assert (call.method, call.url.path) == ("POST", "/api/v1/external/planner/quotations")
    assert call.headers["x-api-key"] == "k"
    assert json.loads(call.content) == {
        "company": CODE, "leadId": LEAD["id"], "userId": USER["id"], "designId": did, "revision": 1,
        "lines": [{"productCode": "SRTWC286-SH", "quantity": 2, "zone": None}],
    }
    out = res.json()
    assert (out["quotationNumber"], out["created"], out["itemCount"], out["quotationTotal"]) == ("Q-101", True, 1, "2520.00")
    assert (out["designId"], out["version"], out["syncCount"], out["notPriced"], out["differences"]) == (did, 1, 1, [], [])


def test_the_design_remembers_its_quotation(client, crm, lead_design):
    h, did = lead_design
    _version(client, h, did)
    _sync(client, h, did)
    crm["body"]["created"] = False
    assert _sync(client, h, did).json()["syncCount"] == 2
    link = client.get(f"{BASE}/v1/studio/designs/{did}/quotation", headers=h).json()
    assert (link["exists"], link["quotationNumber"], link["total"], link["version"], link["syncCount"]) == (True, "Q-101", "2520.00", 1, 2)


def test_the_version_named_is_the_one_the_crm_quoted(client, crm, lead_design):
    """An older version sent after a newer one: the CRM keeps the newer lines and says so in ``revision``."""
    h, did = lead_design
    _version(client, h, did)
    crm["body"]["revision"] = 3
    assert _sync(client, h, did, version=1).json()["version"] == 3
    assert client.get(f"{BASE}/v1/studio/designs/{did}/quotation", headers=h).json()["version"] == 3


def test_products_missing_from_the_catalogue_are_named(client, crm, lead_design):
    h, did = lead_design
    _version(client, h, did)
    crm["body"]["skippedProductCodes"] = ["OLD-1"]
    assert _sync(client, h, did).json()["warnings"] == [{"code": "not_in_catalogue", "message": "OLD-1 is not in the catalogue, so it has no line."}]


def test_the_codes_left_out_come_back_as_codes_too(client, crm, lead_design):
    h, did = lead_design
    _version(client, h, did)
    assert _sync(client, h, did).json()["skippedProductCodes"] == []
    crm["body"]["skippedProductCodes"] = ["OLD-1", 7, "OLD-2"]
    assert _sync(client, h, did).json()["skippedProductCodes"] == ["OLD-1", "OLD-2"]


def test_the_crm_page_of_the_quotation_is_passed_on(client, crm, lead_design):
    h, did = lead_design
    _version(client, h, did)
    crm["body"]["quotationUrl"] = "https://crm.example.test/sales/quotations/q1"
    assert _sync(client, h, did).json()["quotationUrl"] == "https://crm.example.test/sales/quotations/q1"


@pytest.mark.parametrize("url", [None, "", "javascript:alert(1)", "/sales/quotations/q1", "https://", "https://[bad", 5])
def test_a_quotation_without_a_usable_page_is_sent_without_a_link(client, crm, lead_design, url):
    """An older CRM sends no address, and one with no web address set sends null: the number still shows."""
    h, did = lead_design
    _version(client, h, did)
    crm["body"]["quotationUrl"] = url
    res = _sync(client, h, did)
    assert (res.status_code, res.json()["quotationNumber"], res.json()["quotationUrl"]) == (200, "Q-101", None)


def test_a_crm_refusal_reads_as_the_crm_said_it_and_nothing_is_remembered(client, crm, lead_design):
    h, did = lead_design
    _version(client, h, did)
    for status, code in ((409, "quotation_changed_by_hand"), (403, "lead_not_editable"), (404, "lead_not_found"), (422, "retail_quotation_no_catalogue_match")):
        crm["status"], crm["body"] = status, {"message": "Quotation Q-101 was left as it is.", "code": code}
        res = _sync(client, h, did)
        assert (res.status_code, res.json()["detail"]) == (status, "Quotation Q-101 was left as it is.")
    assert client.get(f"{BASE}/v1/studio/designs/{did}/quotation", headers=h).json()["exists"] is False


@pytest.mark.parametrize("status, body", [
    ("down", {}), (500, {"message": "secret trace"}), (401, {"message": "bad key"}), (200, ["not", "an", "answer"]), (200, {}),
    (200, {**ANSWER, "itemCount": None}), (200, {**ANSWER, "itemCount": True}),  # never the design's own count instead
    (403, {"detail": {"code": "permission_denied", "message": "Permission required: integration.planner.quotations"}}),
    (403, {"code": "permission_denied", "message": "Permission required: integration.planner.quotations"}),
    (403, {"detail": {"code": "planner_company_unresolved", "message": "This key cannot read that company."}}),
])
def test_a_crm_that_cannot_answer_is_one_plain_503(client, crm, lead_design, status, body):
    """A wrong key or a right nobody ticked is set-up, not the salesperson's fault: never shown as theirs."""
    h, did = lead_design
    _version(client, h, did)
    crm["status"], crm["body"] = status, body
    res = _sync(client, h, did)
    assert res.status_code == 503
    assert res.json()["detail"] == "The quotation could not be sent to the CRM. Try again in a minute."


def test_nothing_to_send_is_said_before_the_crm_is_asked(client, crm, lead_design):
    h, did = lead_design
    assert (_sync(client, h, did).status_code, crm["calls"]) == (422, [])  # no saved version
    _version(client, h, did)
    assert _sync(client, h, did, version=9).status_code == 422
    other = client.post(f"{BASE}/v1/studio/designs", json={"name": "No lead", "draft": _draft([_point(1, "SRTWC286-SH")])}, headers=h).json()["id"]
    _version(client, h, other)
    res = _sync(client, h, other)
    assert (res.status_code, res.json()["detail"]) == (409, "Link a lead to this design first.")
    empty = client.post(f"{BASE}/v1/studio/designs", json={"name": "Empty", "leadId": LEAD["id"]}, headers=h).json()["id"]
    _version(client, h, empty)
    assert _sync(client, h, empty).status_code == 422
    assert crm["calls"] == []


def test_a_guest_never_reaches_the_crm(client, crm, world):
    """Even on a design that is linked to a lead: that alone would let Send through."""
    _studio_switches(world, public=True)
    out = client.post(f"{BASE}/v1/sorento/public/start", json={"company": CODE}).json()
    with world() as db:
        db.query(P3StudioDesign).filter(P3StudioDesign.id == out["designId"]).update({"lead_ref": LEAD["id"]})
        db.commit()
    res = _sync(client, _h(out["access_token"]), out["designId"])
    assert (res.status_code, res.json()["detail"]) == (409, "Sending a quotation is not available to guests.")
    assert crm["calls"] == []


def test_a_design_moved_to_another_lead_forgets_the_first_leads_quotation(client, crm, lead_design):
    h, did = lead_design
    _version(client, h, did)
    _sync(client, h, did)
    page = f"{BASE}/v1/studio/designs/{did}"
    client.patch(page, json={"name": "Renamed", "leadId": LEAD["id"]}, headers=h)
    assert client.get(f"{page}/quotation", headers=h).json()["exists"] is True  # the same lead keeps it
    res = client.patch(page, json={"leadId": "7a1f0c1e-0000-4000-8000-000000000002"}, headers=h)
    assert res.status_code == 200, res.text
    assert client.get(f"{page}/quotation", headers=h).json()["exists"] is False


def test_a_design_that_is_another_leads_says_so_in_plain_words(client, crm, lead_design):
    h, did = lead_design
    _version(client, h, did)
    crm["status"], crm["body"] = 422, {"message": "data.designId already belongs to another lead.", "code": "planner_design_taken"}
    res = _sync(client, h, did)
    assert (res.status_code, res.json()["detail"]) == (422, "This design already belongs to another lead in the CRM.")


@pytest.mark.parametrize("number", [0, -1, 2, 2**31, 10**30])
def test_a_version_the_design_does_not_have_never_reaches_the_database(client, crm, lead_design, number):
    """Postgres refuses a number over its integer size with an error; SQLite, used here, hides that."""
    h, did = lead_design
    _version(client, h, did)
    res = _sync(client, h, did, version=number)
    assert (res.status_code, crm["calls"]) == (422, [])


def test_the_staff_switch_off_stops_send(client, crm, world, lead_design):
    h, did = lead_design
    _version(client, h, did)
    _studio_switches(world, staff=False)
    assert _sync(client, h, did).status_code == 403 and crm["calls"] == []
