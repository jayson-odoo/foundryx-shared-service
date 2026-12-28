"""DESIGNER-3D-FINISH S6, what BL-SS-384 asks before the public designer page may be switched on: guest designs are
marked by a column, a workspace has a daily cap on starts, and the link's salesperson code is kept for the lead.
Card: documentation/plans/planner3d-studio/s7-customer-page.md."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.config import settings
from app.models.auth_throttle import THROTTLE_SCOPE_PLANNER3D_STUDIO_START, AuthThrottle
from app.services.throttle import DbThrottleStore
from tests.conftest import DEFAULT_TENANT_ID
from tests.planner3d_helpers import TENANT_B, p3, worker_token  # noqa: F401
from tests.test_planner3d_studio_adapter import BASE, CODE, _h, crm, tok, world  # noqa: F401
from tests.test_planner3d_studio_guest import _hourly, _row, _start, guest, pub  # noqa: F401
from modules.planner3d.models import P3Settings, P3StudioDesign
from modules.planner3d.studio_adapter import designs


def _edit(sf, model, **values):
    db = sf()
    try:
        db.query(model).update(values)
        db.commit()
    finally:
        db.close()


def _cap(sf, n):
    db = sf()
    try:
        db.query(P3Settings).filter(P3Settings.tenant_id == DEFAULT_TENANT_ID).update({"studio_daily_starts": n})
        db.commit()
    finally:
        db.close()


def test_a_guest_design_is_marked_and_a_staff_design_is_not(client, pub, guest, tok):
    made = client.post(f"{BASE}/v1/studio/designs", json={"name": "Staff"}, headers=_h(tok)).json()
    assert _row(pub, guest["designId"]).guest is True
    assert _row(pub, made["id"]).guest is False


def test_staff_do_not_see_a_guest_design_without_a_lead_and_a_name_that_looks_like_a_guest_hides_nothing(client, pub, guest, tok):
    made = client.post(f"{BASE}/v1/studio/designs", json={"name": "Staff"}, headers=_h(tok)).json()
    db = pub()
    try:
        db.get(P3StudioDesign, made["id"]).created_by_ref = "guest:not-really"
        db.commit()
    finally:
        db.close()
    listed = [d["id"] for d in client.get(f"{BASE}/v1/studio/designs", headers=_h(tok)).json()]
    assert listed == [made["id"]]


def test_the_daily_cap_refuses_a_start_and_makes_no_design(client, pub):
    _cap(pub, 1)
    assert _start(client).status_code == 200
    res = _start(client)
    assert res.status_code == 429
    assert res.json() == {"detail": "Too many designs were started today. Try again tomorrow."}
    db = pub()
    try:
        assert db.query(P3StudioDesign).count() == 1
    finally:
        db.close()


def test_the_cap_counts_only_today_only_guests_and_only_this_workspace(client, pub, tok):
    first = _start(client).json()["designId"]
    _edit(pub, P3StudioDesign, created_at=datetime.now(timezone.utc) - timedelta(days=1))
    client.post(f"{BASE}/v1/studio/designs", json={"name": "Staff"}, headers=_h(tok))
    db = pub()
    try:
        old = db.get(P3StudioDesign, first)
        db.add(P3StudioDesign(id="sdn_other", tenant_id=TENANT_B, company_id=old.company_id, name="Other", guest=True,
                              draft_json={"levels": []}, created_by_ref="guest:x"))
        db.commit()
    finally:
        db.close()
    _cap(pub, 1)
    assert _start(client).status_code == 200
    assert _start(client).status_code == 429


def test_a_showroom_starts_thirty_designs_an_hour_from_one_connection_by_default(client, pub):
    assert [_start(client).status_code for _ in range(31)] == [200] * 30 + [429]


def test_the_hourly_starts_follow_the_setting_at_once_and_never_go_over_the_daily_ones(client, pub):
    _hourly(pub, 1)
    assert [_start(client).status_code for _ in range(2)] == [200, 429]
    _hourly(pub, 3)
    assert [_start(client).status_code for _ in range(3)] == [200, 200, 429]
    _hourly(pub, 1000)
    _cap(pub, 4)
    assert _start(client).status_code == 200
    assert _start(client).json() == {"detail": "Too many designs were started today. Try again tomorrow."}


def test_codes_that_open_no_page_have_one_count_of_five_an_hour_and_then_every_code_answers_the_same(client, pub):
    _hourly(pub, 1000)
    assert [_start(client, company=f"NOPE{i}").status_code for i in range(5)] == [404] * 5
    after = [_start(client, company=c) for c in ("NOPE9", CODE)]
    assert [r.status_code for r in after] == [429, 429] and after[0].json() == after[1].json()
    assert all("Retry-After" in r.headers for r in after)


def test_starts_of_an_open_page_do_not_use_up_the_other_count(client, pub):
    assert [_start(client).status_code for _ in range(8)] == [200] * 8
    assert _start(client, company="NOPE").status_code == 404
    assert _start(client).status_code == 200


def test_a_start_is_counted_and_refused_in_one_step(client, pub, monkeypatch):
    """Starts sent at the same moment: each one sees the count the others already took."""
    monkeypatch.setattr(settings, "throttle_planner3d_studio_start_max_requests", 2)
    db = pub()
    try:
        store = DbThrottleStore(db)
        took = [store.take(THROTTLE_SCOPE_PLANNER3D_STUDIO_START, "a") for _ in range(4)]
        assert took[:2] == [None, None]
        assert all(wait > 0 for wait in took[2:])
        assert store.take(THROTTLE_SCOPE_PLANNER3D_STUDIO_START, "b") is None
        assert db.query(AuthThrottle).filter(AuthThrottle.key == "a").one().fail_count == 2
        assert store.take(THROTTLE_SCOPE_PLANNER3D_STUDIO_START, "a", limit=3) is None  # the caller's own limit
        assert store.take(THROTTLE_SCOPE_PLANNER3D_STUDIO_START, "a", limit=3) > 0
    finally:
        db.close()


def test_a_closed_page_is_the_same_404_when_the_cap_is_reached(client, pub):
    _cap(pub, 0)
    assert _start(client, company="NOPE").status_code == 404


@pytest.mark.parametrize("ref,kept", [("AB12", "AB12"), (" AB12 ", "AB12"), (None, None), ("", None), ("a b", None), ("x" * 65, None), (7, None)])
def test_the_links_salesperson_code_is_kept_and_a_bad_one_is_dropped(client, pub, ref, kept):
    res = _start(client, ref=ref)
    assert res.status_code == 200, res.text
    assert _row(pub, res.json()["designId"]).planner_code == kept


def _draft_of(size):
    draft = {"levels": [], "note": ""}
    draft["note"] = "x" * (size - len(json.dumps(draft, separators=(",", ":"))))
    return draft


def test_a_guests_design_is_kept_small_and_a_staff_design_keeps_its_own_limit(client, pub, guest, tok):
    save = lambda design, token, size: client.put(  # noqa: E731
        f"{BASE}/v1/studio/designs/{design}/draft", json={"draft": _draft_of(size)}, headers={**_h(token), "If-Match": "1"})
    limit = designs.GUEST_DRAFT_MAX_BYTES
    refused = save(guest["designId"], guest["access_token"], limit + 1)
    assert refused.status_code == 422
    assert "256 KB" in refused.text
    assert save(guest["designId"], guest["access_token"], limit).status_code == 200
    staff = client.post(f"{BASE}/v1/studio/designs", json={"name": "Staff"}, headers=_h(tok)).json()["id"]
    assert save(staff, tok, limit + 1).status_code == 200
