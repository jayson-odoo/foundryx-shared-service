"""DESIGNER-3D-FINISH S6: the contact step of the public designer page (crew s14; card s7-customer-page.md).
A guest's name, phone and consent make one new CRM lead through the public planner's ``design.saved`` event; the guest
learns nothing about the lead; a salesperson who opens the lead gets that design and the guest can then only look."""
from __future__ import annotations

import json

import pytest

from app.secrets import decrypt_secret
from tests.conftest import DEFAULT_TENANT_ID
from tests.planner3d_helpers import p3, worker_token  # noqa: F401
from tests.test_planner3d_studio_adapter import BASE, CODE, _draft, _gateway_key, _h, _point, crm, tok, world  # noqa: F401
from tests.test_planner3d_studio_guest import _row, _start, pub  # noqa: F401
from modules.planner3d.models import P3Delivery, P3Receiver, P3StudioDesign
from modules.planner3d.services import events_service

PERSON = {"name": " Aina Tan ", "phone": "012-345 6789", "email": " aina@example.com ", "consent": True}
THANKS = {"sent": True}


@pytest.fixture
def sent(pub, monkeypatch):  # noqa: F811
    """The CRM listens; nothing leaves the machine."""
    db = pub()
    try:
        events_service.create_receiver(db, DEFAULT_TENANT_ID, "https://crm.example.com/hook", ["design.saved"])
    finally:
        db.close()
    monkeypatch.setattr(events_service, "enqueue", lambda ids: None)

    def read():
        db = pub()
        try:
            return [json.loads(decrypt_secret(d.body_encrypted)["body"])["data"] for d in db.query(P3Delivery).order_by(P3Delivery.created_at, P3Delivery.id).all()]
        finally:
            db.close()

    return read


@pytest.fixture
def visitor(client, sent):
    body = _start(client, ref="AB12").json()
    return body["designId"], _h(body["access_token"])


def _url(did, tail=""):
    return f"{BASE}/v1/studio/designs/{did}{tail}"


def _draw(client, visitor, *codes, version=1):
    did, h = visitor
    res = client.put(_url(did, "/draft"), json={"draft": _draft([_point(i, c) for i, c in enumerate(codes)])}, headers={**h, "If-Match": str(version)})
    assert res.status_code == 200, res.text


def _contact(client, visitor, **over):
    did, h = visitor
    return client.post(_url(did, "/contact"), json={**PERSON, **over}, headers=h)


def _open_from_crm(client, sf, did, lead_id="L-77", **lead):
    res = client.post("/api/v1/planner3d/studio/tickets", headers={"Authorization": f"Bearer {_gateway_key(sf)}"}, json={
        "company": CODE, "user": {"id": "u-1", "name": "Seller", "role": "DESIGNER"},
        "lead": {"id": lead_id, "code": "PL-77", "customer": "Aina Tan", "designId": did, **lead}})
    assert res.status_code in (200, 201), res.text
    return client.post(f"{BASE}/v1/sorento/launch", json={"ticket": res.json()["ticket"]}).json()


def test_the_details_make_one_lead_event_with_the_drawn_products(client, pub, visitor, sent):
    _draw(client, visitor, "SRTWC1", "SRTWC1", "SRTBF2")
    res = _contact(client, visitor)
    assert res.status_code == 200 and res.json() == THANKS
    [event] = sent()
    accepted = event["consent"].pop("acceptedAt")
    assert accepted.endswith("Z")
    assert event["consent"].pop("text").startswith("I agree to ") and event["consent"] == {"contact": True, "marketing": False}
    assert event["person"] == {"name": "Aina Tan", "mobile": "012-345 6789", "email": "aina@example.com"}
    assert {k: event[k] for k in ("designId", "revision", "company", "plannerCode", "lines")} == {
        "designId": visitor[0], "revision": 1, "company": CODE, "plannerCode": "AB12",
        "lines": [{"productCode": "SRTBF2", "quantity": 1, "zone": None}, {"productCode": "SRTWC1", "quantity": 2, "zone": None}]}
    assert "leadId" not in event
    row = _row(pub, visitor[0])
    assert "Aina" not in row.person_encrypted and row.lead_ref is None


def test_a_version_already_saved_for_this_drawing_is_used_again(client, visitor, sent):
    _draw(client, visitor, "SRTWC1")
    assert client.post(_url(visitor[0], "/versions"), json={}, headers=visitor[1]).status_code == 201
    assert sent() == []  # no details yet: the CRM hears nothing
    assert _contact(client, visitor).status_code == 200
    assert [e["revision"] for e in sent()] == [1]


@pytest.mark.parametrize("over,field", [({"name": "\u202e "}, "name"), ({"name": "x" * 201}, "name"), ({"phone": ""}, "phone"),
                                        ({"phone": None}, "phone"), ({"phone": "call me"}, "phone"), ({"email": "nope"}, "email"), ({"email": "a@example." + "c" * 300}, "email"),
                                        ({"consent": False}, "consent"), ({"consent": "true"}, "consent")])
def test_missing_or_bad_details_are_refused_beside_their_field_and_nothing_is_sent(client, pub, visitor, sent, over, field):
    res = _contact(client, visitor, **over)
    assert res.status_code == 422 and res.json()["detail"][0]["loc"] == ["body", field]
    assert sent() == [] and _row(pub, visitor[0]).person_encrypted is None


def test_email_is_optional(client, visitor, sent):
    assert _contact(client, visitor, email="").json() == THANKS
    assert sent()[0]["person"]["email"] is None


def test_sending_the_details_again_changes_nothing_and_says_the_same(client, visitor, sent):
    _contact(client, visitor)
    assert _contact(client, visitor, name="Somebody Else", phone="0199999999").json() == THANKS
    assert len(sent()) == 1


def test_a_later_save_updates_the_same_lead(client, visitor, sent):
    _draw(client, visitor, "SRTWC1")
    _contact(client, visitor)
    _draw(client, visitor, "SRTWC1", "SRTBF2", version=2)
    client.post(_url(visitor[0], "/versions"), json={}, headers=visitor[1])
    first, second = sent()
    assert (first["revision"], second["revision"]) == (1, 2) and second["person"] == first["person"]
    assert second["consent"] == first["consent"] and len(second["lines"]) == 2


def test_open_designer_on_the_lead_opens_the_customers_design_and_the_guest_can_then_only_look(client, pub, visitor, sent):
    did, h = visitor
    _draw(client, visitor, "SRTWC1")
    _contact(client, visitor)
    opened = _open_from_crm(client, pub, did)
    assert opened["designId"] == did and _row(pub, did).lead_ref == "L-77"
    for res in (client.put(_url(did, "/draft"), json={"draft": _draft()}, headers={**h, "If-Match": "2"}),
                client.post(_url(did, "/versions"), json={}, headers=h), client.patch(_url(did), json={"name": "Mine"}, headers=h)):
        assert res.status_code == 409
        assert res.json() == {"detail": "Sorento is working on this design now. You can still look at it."}
    look = client.get(_url(did), headers=h)
    assert look.status_code == 200 and look.json()["leadId"] is None and "Aina" not in look.text
    staff = _h(opened["access_token"])
    assert client.put(_url(did, "/draft"), json={"draft": _draft()}, headers={**staff, "If-Match": "2"}).status_code == 200
    client.post(_url(did, "/versions"), json={}, headers=staff)
    assert sent()[-1]["leadId"] == "L-77" and "person" not in sent()[-1]


@pytest.mark.parametrize("case", ["no_details", "staff_design", "other_lead", "unknown"])
def test_only_a_guest_design_with_details_and_no_lead_is_taken_over(client, pub, visitor, sent, tok, case):
    did, h = visitor
    if case == "staff_design":
        did = client.post(f"{BASE}/v1/studio/designs", json={}, headers=_h(tok)).json()["id"]
    if case == "other_lead":
        _contact(client, visitor)
        _open_from_crm(client, pub, did, lead_id="L-1")
    opened = _open_from_crm(client, pub, "sdn_nope" if case == "unknown" else did, lead_id="L-2")
    assert opened["designId"] != did
    if case != "unknown":
        assert _row(pub, did).lead_ref == ("L-1" if case == "other_lead" else None)


def test_the_contact_step_is_for_the_guests_own_design_only(client, pub, visitor, sent, tok):
    other = _start(client).json()
    assert client.post(_url(other["designId"], "/contact"), json=PERSON, headers=visitor[1]).status_code == 403
    assert client.post(_url(visitor[0], "/contact"), json=PERSON, headers=_h(tok)).status_code == 409
    assert client.post(_url(visitor[0], "/contact"), json=PERSON).status_code == 401
    assert sent() == []


def test_a_guest_is_told_the_consent_sentence_that_is_stored(client, visitor, sent, tok):
    text = client.get(f"{BASE}/v1/auth/me", headers=visitor[1]).json()["user"]["consentText"]
    _contact(client, visitor)
    assert sent()[0]["consent"]["text"] == text
    assert "consentText" not in client.get(f"{BASE}/v1/auth/me", headers=_h(tok)).json()["user"]


def test_a_guest_is_told_whether_details_were_sent_and_nothing_of_them(client, pub, visitor, sent, tok):
    def me(h):
        return client.get(f"{BASE}/v1/auth/me", headers=h)

    assert me(visitor[1]).json()["user"]["detailsSent"] is False
    _contact(client, visitor)
    res = me(visitor[1])
    assert res.json()["user"]["detailsSent"] is True
    assert not any(str(v) in res.text for v in PERSON.values() if isinstance(v, str))
    other = _start(client).json()
    assert me(_h(other["access_token"])).json()["user"]["detailsSent"] is False
    assert "detailsSent" not in me(_h(tok)).json()["user"]


# ── after the security review ───────────────────────────────────────────────

@pytest.mark.parametrize("lead", [None, "", "L-2"])
def test_the_lead_of_a_customers_design_cannot_be_changed_in_the_studio(client, pub, visitor, sent, lead):
    """The CRM lead belongs to this visitor: unlinking it would give the design back to the visitor."""
    did, h = visitor
    _contact(client, visitor)
    staff = _h(_open_from_crm(client, pub, did)["access_token"])
    res = client.patch(_url(did), json={"name": "Bath", "leadId": lead}, headers=staff)
    assert res.status_code == 409 and res.json() == {"detail": "This design belongs to the customer's lead. The lead cannot be changed."}
    row = _row(pub, did)
    assert row.lead_ref == "L-77" and row.name != "Bath"
    assert client.post(_url(did, "/versions"), json={}, headers=h).status_code == 409


def test_a_salesperson_still_renames_a_customers_design_and_moves_their_own(client, pub, visitor, sent, tok):
    did, _ = visitor
    _contact(client, visitor)
    staff = _h(_open_from_crm(client, pub, did)["access_token"])
    for body in ({"name": "Bath"}, {"name": "Bath 2", "leadId": "L-77"}):
        res = client.patch(_url(did), json=body, headers=staff)
        assert res.status_code == 200 and res.json()["name"] == body["name"] and res.json()["leadId"] == "L-77"
    own = client.post(f"{BASE}/v1/studio/designs", json={"leadId": "L-1"}, headers=_h(tok)).json()["id"]
    assert client.patch(_url(own), json={"leadId": None}, headers=_h(tok)).json()["leadId"] is None


def test_details_nobody_can_receive_are_not_thanked_for_and_can_be_sent_again(client, pub, visitor, sent):
    db = pub()
    try:
        db.query(P3Receiver).update({"active": False})
        db.commit()
    finally:
        db.close()
    res = _contact(client, visitor)
    assert res.status_code == 503 and res.json() == {"detail": "Your details were not sent. Please try again later."}
    row = _row(pub, visitor[0])
    assert row.person_encrypted is None and row.consent_json is None and row.version_count == 0
    db = pub()
    try:
        db.query(P3Receiver).update({"active": True})
        db.commit()
    finally:
        db.close()
    assert _contact(client, visitor).json() == THANKS and len(sent()) == 1


def test_a_save_still_works_when_the_stored_details_cannot_be_read(client, pub, visitor, sent):
    _contact(client, visitor)
    db = pub()
    try:
        db.get(P3StudioDesign, visitor[0]).person_encrypted = "written with another key"
        db.commit()
    finally:
        db.close()
    assert client.post(_url(visitor[0], "/versions"), json={}, headers=visitor[1]).status_code == 201
    assert len(sent()) == 1


# ── what the visitor sees once a salesperson works on the design (crew s16) ──

def _codes(body):
    return [p["productId"] for p in body["draft"]["levels"][0]["mepPoints"]]


def _staff_works(client, staff, did, *, version):
    draft = _draft([_point(0, "STAFF-ONLY")])
    assert client.put(_url(did, "/draft"), json={"draft": draft}, headers={**staff, "If-Match": str(version)}).status_code == 200
    assert client.post(_url(did, "/versions"), json={"label": "Internal margin note"}, headers=staff).status_code == 201
    assert client.patch(_url(did), json={"name": "Difficult customer"}, headers=staff).status_code == 200


def test_the_visitor_keeps_seeing_the_design_as_the_salesperson_opened_it(client, pub, visitor, sent):
    did, h = visitor
    _draw(client, visitor, "SRTWC1")
    _contact(client, visitor)
    _draw(client, visitor, "SRTWC1", "SRTBF2", version=2)  # drawn after the last saved version
    before = client.get(_url(did), headers=h).json()
    staff = _h(_open_from_crm(client, pub, did)["access_token"])
    _staff_works(client, staff, did, version=3)
    res = client.get(_url(did), headers=h)
    seen = res.json()
    assert _codes(seen) == ["SRTWC1", "SRTBF2"] and seen["draft"] == before["draft"] and seen["name"] == before["name"]
    assert seen["draftVersion"] == before["draftVersion"]
    assert {v["createdBy"] for v in seen["versions"]} == {"Guest"} and [v["version"] for v in seen["versions"]] == [1, 2]
    for text in ("STAFF-ONLY", "Internal margin note", "Difficult customer", "Seller"):
        assert text not in res.text
    assert client.get(_url(did, "/versions/2"), headers=h).json() == before["draft"]
    assert client.get(_url(did, "/versions/3"), headers=h).status_code == 404


def test_the_salesperson_sees_their_own_work_and_the_visitors(client, pub, visitor, sent):
    did, _ = visitor
    _draw(client, visitor, "SRTWC1")
    _contact(client, visitor)
    staff = _h(_open_from_crm(client, pub, did)["access_token"])
    _staff_works(client, staff, did, version=2)
    seen = client.get(_url(did), headers=staff).json()
    assert _codes(seen) == ["STAFF-ONLY"] and seen["name"] == "Difficult customer"
    assert [(v["version"], v["createdBy"]) for v in seen["versions"]] == [(1, "Guest"), (2, "Seller")]


def test_opening_the_lead_again_does_not_move_what_the_visitor_sees(client, pub, visitor, sent):
    did, h = visitor
    _draw(client, visitor, "SRTWC1")
    _contact(client, visitor)
    staff = _h(_open_from_crm(client, pub, did)["access_token"])
    _staff_works(client, staff, did, version=2)
    _open_from_crm(client, pub, did)
    assert _codes(client.get(_url(did), headers=h).json()) == ["SRTWC1"]


@pytest.mark.parametrize("details", [False, True])
def test_staff_cannot_reach_a_visitors_design_before_the_lead_opens_it(client, pub, visitor, sent, tok, details):
    """Else staff work could reach the visitor, or be frozen into what they keep seeing."""
    did, h = visitor
    _draw(client, visitor, "SRTWC1")
    if details:
        _contact(client, visitor)
    before, staff = client.get(_url(did), headers=h).json(), _h(tok)
    for res in (client.get(_url(did), headers=staff), client.patch(_url(did), json={"name": "Internal"}, headers=staff),
                client.patch(_url(did), json={"leadId": "L-9"}, headers=staff),
                client.put(_url(did, "/draft"), json={"draft": _draft()}, headers={**staff, "If-Match": "2"}),
                client.post(_url(did, "/versions"), json={}, headers=staff), client.get(_url(did, "/versions/1"), headers=staff)):
        assert res.status_code == 404
    assert client.get(_url(did), headers=h).json() == before
    if details:
        assert _open_from_crm(client, pub, did)["designId"] == did


def test_a_visitors_view_without_its_kept_copy_shows_nothing_of_the_staffs(client, pub, visitor, sent):
    did, h = visitor
    db = pub()
    try:
        db.get(P3StudioDesign, did).lead_ref = "L-1"
        db.commit()
    finally:
        db.close()
    assert client.get(_url(did), headers=h).status_code == 404
