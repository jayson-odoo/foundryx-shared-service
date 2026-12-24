"""DESIGNER-3D-FINISH S6 (crew s40): a visitor who comes back in the same browser within 30 days of the last visit gets the
same design. ``POST /v1/sorento/public/resume`` trades the visitor's own ended token for a new one."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app.config import settings
from tests.planner3d_helpers import TENANT_B, p3, worker_token  # noqa: F401
from tests.test_planner3d_studio_adapter import BASE, _h, crm, tok, world  # noqa: F401
from tests.test_planner3d_studio_guest import _hand_over, _row, _switch, guest, pub  # noqa: F401
from modules.planner3d.models import P3Company, P3StudioDesign
from modules.planner3d.studio_adapter import auth as studio_auth
from modules.planner3d.studio_adapter import guest_cleanup

RESUME = f"{BASE}/v1/sorento/public/resume"


def _claims(token):
    return jwt.decode(token, studio_auth._key(), algorithms=["HS256"], audience=studio_auth.AUDIENCE, options={"verify_exp": False})


def _aged(token, **changes):
    """The visitor's token as it was issued ``ago`` before now, with other claims changed (None = left out)."""
    ago = changes.pop("ago", timedelta(0))
    claims = _claims(token)
    claims.update({k: int(claims[k] - ago.total_seconds()) for k in ("iat", "exp")})
    claims.update(changes)
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, studio_auth._key(), algorithm="HS256")


def _resume(client, token):
    return client.post(RESUME, headers=_h(token))


def _gone(res):
    """The studio relies on this text (contract 3.10): any other 404 means the route is missing."""
    assert (res.status_code, res.json()) == (404, {"detail": "Design not found."})


def _update(sf, model, *where, **values):
    db = sf()
    try:
        db.query(model).filter(*where).update(values)
        db.commit()
    finally:
        db.close()


@pytest.mark.parametrize("ago", [timedelta(0), timedelta(hours=25), timedelta(days=29, hours=23)])
def test_a_returning_visitor_gets_the_same_design_and_can_go_on(client, pub, guest, ago):
    old = _aged(guest["access_token"], ago=ago)
    res = _resume(client, old)
    assert res.status_code == 200, res.text
    body = res.json()
    assert set(body) == {"access_token", "expires_at", "designId"} and body["designId"] == guest["designId"]
    was, now = _claims(old), _claims(body["access_token"])
    assert {k: v for k, v in now.items() if k not in ("iat", "exp")} == {k: v for k, v in was.items() if k not in ("iat", "exp")}
    assert now["exp"] - now["iat"] == 24 * 3600 and now["exp"] > datetime.now(timezone.utc).timestamp() + 23 * 3600
    url = f"{BASE}/v1/studio/designs/{guest['designId']}"
    assert client.patch(url, json={"name": "Mine again"}, headers=_h(body["access_token"])).status_code == 200
    db = pub()
    try:
        assert db.query(P3StudioDesign).count() == 1  # nothing new was made
    finally:
        db.close()


def test_the_ended_token_opens_nothing_else(client, guest):
    old = _aged(guest["access_token"], ago=timedelta(hours=25))
    assert client.get(f"{BASE}/v1/studio/designs/{guest['designId']}", headers=_h(old)).status_code == 401


@pytest.mark.parametrize("changes", [
    {"ago": timedelta(days=30, minutes=1)}, {"guest": None, "did": None}, {"guest": None}, {"did": None}, {"iat": None}, {"role": "ORG_ADMIN"},
])
def test_too_old_or_not_a_visitors_token_is_401(client, guest, changes):
    assert _resume(client, _aged(guest["access_token"], **changes)).status_code == 401


def test_a_staff_token_none_or_a_forged_one_is_401(client, pub, tok, guest):
    forged = jwt.encode(_claims(guest["access_token"]), b"x" * 32, algorithm="HS256")
    assert [_resume(client, t).status_code for t in (tok, forged)] == [401, 401]
    assert client.post(RESUME).status_code == 401


def test_the_page_switched_off_or_the_company_closed_is_403(client, pub, guest):
    _switch(pub, on=False)
    assert _resume(client, guest["access_token"]).status_code == 403
    _switch(pub)
    _update(pub, P3Company, active=False)
    assert _resume(client, guest["access_token"]).status_code == 403


@pytest.mark.parametrize("values", [{"created_by_ref": "guest:other"}, {"guest": False}, {"tenant_id": TENANT_B}])
def test_a_design_that_is_not_this_visitors_is_404(client, pub, guest, values):
    _update(pub, P3StudioDesign, **values)
    _gone(_resume(client, guest["access_token"]))


def test_a_design_that_was_cleaned_up_is_404(client, pub, guest):
    db = pub()
    try:
        db.query(P3StudioDesign).delete()
        db.commit()
    finally:
        db.close()
    _gone(_resume(client, guest["access_token"]))


def test_a_visit_keeps_the_design_from_the_clean_up(client, pub, guest):
    _update(pub, P3StudioDesign, updated_at=datetime.now(timezone.utc) - timedelta(days=30, minutes=1))
    assert _resume(client, guest["access_token"]).status_code == 200
    db = pub()
    try:
        assert guest_cleanup.count(db) == 0
        assert guest_cleanup.count(db, now=datetime.now(timezone.utc) + timedelta(days=30, minutes=1)) == 1
    finally:
        db.close()


def test_after_a_salesperson_opened_it_the_visitor_only_looks_and_the_staffs_design_is_untouched(client, pub, guest):
    did = guest["designId"]
    _hand_over(pub, did, "L-1")
    _update(pub, P3StudioDesign, name="Staff name", person_encrypted="secret-person")
    before = _row(pub, did).updated_at
    res = _resume(client, guest["access_token"])
    assert res.status_code == 200 and _row(pub, did).updated_at == before
    h = _h(res.json()["access_token"])
    seen = client.get(f"{BASE}/v1/studio/designs/{did}", headers=h)
    assert seen.status_code == 200 and seen.json()["name"] == "Untitled design" and seen.json()["leadId"] is None
    assert "secret-person" not in seen.text + res.text
    assert client.patch(f"{BASE}/v1/studio/designs/{did}", json={"name": "x"}, headers=h).status_code == 409


def test_returning_counts_in_the_visitors_own_bucket_not_as_a_start(client, pub, guest, monkeypatch):
    monkeypatch.setattr(settings, "throttle_planner3d_studio_start_max_requests", 1)
    monkeypatch.setattr(settings, "throttle_planner3d_studio_guest_max_requests", 2)
    assert [_resume(client, guest["access_token"]).status_code for _ in range(3)] == [200, 200, 429]
