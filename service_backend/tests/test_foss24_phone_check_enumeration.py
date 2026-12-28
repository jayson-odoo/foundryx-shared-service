"""FOSS-24 (a) - the feedback share-link phone check reveals nothing.

Exploit: ``POST /portal/ideas/shared/{token}/phone/send-code`` answered
``200 {"sent": true}`` for a number the product knows and ``404
not_registered`` for one it does not, so anyone holding a share link could
learn who is a registered contact. Now both answer the same body and status,
in the same timing class, and the verify step answers the same too (an
unknown number gets a decoy code that can never verify). Fake numbers only.
"""
import time

import httpx

from tests.test_ideation_follow_share import (  # noqa: F401
    _no_phone_step_floor,
    _product_connection,
    _send,
    _shared_item,
    _verify,
    product,
    setup,
)
from tests.test_ideation_public_status import ideation_client  # noqa: F401

REGISTERED = "+60123450002"
UNKNOWN = "+60123459999"


def test_registered_and_unknown_numbers_answer_the_same(setup, product):
    s = setup
    _product_connection(s)
    _iid, token = _shared_item(s, 901)
    known = _send(s, token, REGISTERED)
    product["lookup"] = 404
    unknown = _send(s, token, UNKNOWN)
    assert known.status_code == unknown.status_code == 200, unknown.text
    assert known.json() == unknown.json() == {"sent": True}
    # Nothing was delivered to the unknown number.
    assert len(product["codes"]) == 1


def test_verify_answers_the_same_for_an_unknown_number(setup, product):
    s = setup
    _product_connection(s)
    _iid, token = _shared_item(s, 902)
    _send(s, token, REGISTERED)
    product["lookup"] = 404
    _send(s, token, UNKNOWN)
    wrong_known = _verify(s, token, REGISTERED, "000000" if product["codes"][0] != "000000" else "111111")
    wrong_unknown = _verify(s, token, UNKNOWN, "000000")
    assert wrong_known.status_code == wrong_unknown.status_code == 400
    assert wrong_known.json()["error"] == wrong_unknown.json()["error"]


def test_the_decoy_code_never_verifies(setup, product):
    """No 6-digit code can turn an unknown number into a contact session."""
    from modules.ideation.models import IdeaPhoneCode
    from modules.ideation.services import phone_verify

    s = setup
    _product_connection(s)
    product["lookup"] = 404
    _iid, token = _shared_item(s, 903)
    _send(s, token, UNKNOWN)
    db = s["factory"]()
    try:
        row = db.query(IdeaPhoneCode).one()
        assert not any(
            phone_verify._hash(row.id, f"{n:06d}") == row.code_hash for n in range(0, 1_000_000, 997)
        )
    finally:
        db.close()


def test_send_failure_answers_like_a_sent_code(setup, product):
    """A delivery failure only a registered number can reach is not shown,
    neither at send-code nor at verify: the row turns into a decoy and answers
    verify exactly like an unknown number's (review M2b)."""
    s = setup
    _product_connection(s)
    product["send"] = 500
    _iid, token = _shared_item(s, 904)
    res = _send(s, token, REGISTERED)
    assert res.status_code == 200 and res.json() == {"sent": True}
    after_failure = _verify(s, token, REGISTERED, product["codes"][0])
    product["lookup"] = 404
    _send(s, token, UNKNOWN)
    unknown = _verify(s, token, UNKNOWN, "000000")
    assert after_failure.status_code == unknown.status_code == 400
    assert after_failure.json()["error"] == unknown.json()["error"]


def test_registered_and_unknown_take_the_same_timing_class(setup, monkeypatch):
    """Each product call costs ~80 ms; a registered number makes two calls
    (lookup + send), an unknown one only the lookup - both answers wait for
    the same response floor (shortened here to 0.3 s)."""
    import json

    from modules.ideation.services import phone_verify

    known_phones = {"60123450002"}

    def handler(request: httpx.Request) -> httpx.Response:
        time.sleep(0.08)
        body = json.loads(request.content or b"{}")
        if request.url.path.endswith("/contacts/lookup"):
            if body["phoneDigits"] in known_phones:
                return httpx.Response(200, json={"contactId": "crm-1", "name": "A", "phone": body["phone"]})
            return httpx.Response(404, json={})
        return httpx.Response(202, json={})

    monkeypatch.setattr(phone_verify, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(phone_verify, "RESPONSE_FLOOR_SECONDS", 0.3)
    s = setup
    _product_connection(s)
    _iid, token = _shared_item(s, 905)

    def timed(phone):
        start = time.monotonic()
        res = _send(s, token, phone)
        assert res.status_code == 200, res.text
        return time.monotonic() - start

    known = timed(REGISTERED)
    unknown = timed(UNKNOWN)
    assert unknown >= 0.6 * known, (known, unknown)
    assert unknown <= 1.6 * known, (known, unknown)
