"""The designer image's registry sign-in (DESIGNER-3D-FINISH, plan planner3d-studio s5, AC-7): a robot GitHub account
that can only read the private image, kept on the operator's own Integrations page and read by the deploy."""
from __future__ import annotations

import httpx
import pytest

from app.models.tenant import PLATFORM_TENANT_ID
from modules.planner3d.studio_adapter import image_registry as reg
from tests.test_integrations import _demo_headers, _platform_headers

TOKEN = "ghp_zztmadeup0000000000000000000000000000"
BODY = {"provider": reg.PROVIDER, "name": "Designer image", "config": {"username": "zzt-robot"}, "credentials": {"token": TOKEN}}


@pytest.fixture
def ghcr(monkeypatch):
    state = {"token": 200, "tags": 200, "calls": []}

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"].append(request)
        if state["token"] == "down":
            raise httpx.ConnectError(f"down {TOKEN}")
        if request.url.path == "/token":
            return httpx.Response(state["token"], json={"token": "bearer-zzt"} if state["token"] == 200 else {"errors": [{"code": "DENIED"}]})
        return httpx.Response(state["tags"], json={"tags": []})

    monkeypatch.setattr(reg, "TRANSPORT", httpx.MockTransport(handler))
    return state


def _create(client, headers, **over):
    return client.post("/integrations/connections", json={**BODY, **over}, headers=headers)


def test_only_the_operator_sees_and_makes_it(client):
    def offered(headers):
        return {p["provider"] for p in client.get("/integrations/providers", headers=headers).json()}

    operator, tenant = _platform_headers(client), _demo_headers(client)
    assert reg.PROVIDER in offered(operator) and reg.PROVIDER not in offered(tenant)
    assert "smtp" in offered(tenant)  # control: a tenant still sees the others
    assert _create(client, tenant).status_code == 422
    assert _create(client, operator).status_code == 201


def test_the_operator_never_reads_the_raw_type_name(client):
    """Crew s28, rules W2 / W4: a second one is refused, and the list is exported, in plain words."""
    headers = _platform_headers(client)
    assert _create(client, headers).status_code == 201
    second = _create(client, headers, name="Another")
    assert second.status_code == 409
    assert second.json()["detail"] == (
        'An App image connection ("Designer image") already exists for this workspace - disconnect it first.'
    )
    csv = client.get("/integrations/connections/export?columns=name,provider,type,status", headers=headers)
    assert csv.status_code == 200
    row = next(line for line in csv.text.splitlines() if line.startswith("Designer image,"))
    assert row.split(",")[2] == "App image"
    assert "image_registry" not in second.text + csv.text


def test_the_token_is_never_answered_back(client):
    headers = _platform_headers(client)
    made = _create(client, headers)
    listed = client.get("/integrations/connections", headers=headers)
    assert made.status_code == 201 and TOKEN not in made.text + listed.text


@pytest.mark.parametrize("name", ["", "two words", "a:b", "x" * 40, "-robot"])
def test_a_name_that_is_not_a_github_user_name_is_refused(client, name):
    assert _create(client, _platform_headers(client), config={"username": name}).status_code == 422


def test_test_reads_this_one_image_as_the_robot(client, ghcr):
    headers = _platform_headers(client)
    cid = _create(client, headers).json()["id"]
    out = client.post(f"/integrations/connections/{cid}/test", json={}, headers=headers).json()
    assert out["ok"] is True, out
    sign_in, read = ghcr["calls"]
    assert (sign_in.url.host, sign_in.url.params["scope"]) == ("ghcr.io", f"repository:{reg.IMAGE}:pull")
    assert sign_in.headers["authorization"].startswith("Basic ")
    assert (read.url.path, read.headers["authorization"]) == (f"/v2/{reg.IMAGE}/tags/list", "Bearer bearer-zzt")


@pytest.mark.parametrize("token, tags, words", [
    (403, 200, "refused"), (401, 200, "refused"), (200, 403, "cannot read"), (200, 404, "cannot read"),
    (500, 200, "did not answer"), ("down", 200, "did not answer"),
])
def test_a_failed_test_says_what_is_wrong_and_never_the_token(client, ghcr, token, tags, words):
    ghcr.update(token=token, tags=tags)
    headers = _platform_headers(client)
    cid = _create(client, headers).json()["id"]
    out = client.post(f"/integrations/connections/{cid}/test", json={}, headers=headers).json()
    assert out["ok"] is False and words in out["message"] and TOKEN not in out["message"]


def test_the_deploy_reads_the_operators_sign_in_only(client, session_factory):
    with session_factory() as db:
        assert reg.sign_in(db) is None
    assert _create(client, _platform_headers(client)).status_code == 201
    with session_factory() as db:
        assert reg.sign_in(db) == f"zzt-robot:{TOKEN}"
        from app.models.connection import Connection

        row = db.query(Connection).filter(Connection.provider == reg.PROVIDER).one()
        assert row.tenant_id == PLATFORM_TENANT_ID and TOKEN not in row.credentials_json
        row.credentials_json = "not-readable"
        db.commit()
        assert reg.sign_in(db) is None  # a changed master key reads as no sign-in, not a crash
