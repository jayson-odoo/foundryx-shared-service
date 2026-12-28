"""The designer image's registry sign-in (DESIGNER-3D-FINISH, plan planner3d-studio s5, AC-7): a robot GitHub account
that can only read the private image, kept on the Integrations page of the operator or of the home workspace (the one that
signs in at the platform's own address) and read by the deploy."""
from __future__ import annotations

import httpx
import pytest

from app.config import settings
from app.models.connection import Connection
from app.models.tenant import DEFAULT_TENANT_ID, PLATFORM_TENANT_ID, Tenant
from modules.planner3d.studio_adapter import image_registry as reg
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD
from tests.test_integrations import _headers, _login, _platform_headers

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


def _offered(client, headers):
    return {p["provider"] for p in client.get("/integrations/providers", headers=headers).json()}


@pytest.fixture
def home(session_factory, monkeypatch):
    """``home("https://chat.example.test")``: the platform's own address, and the workspace that signs in there."""
    def at(url, slug=None):
        monkeypatch.setattr(settings, "frontend_url", url)
        if slug:
            with session_factory() as db:
                db.get(Tenant, DEFAULT_TENANT_ID).slug = slug
                db.commit()
    return at


def _chat_headers(client):
    return _headers(_login(client, ACTIVE_EMAIL, ACTIVE_PASSWORD, "chat"))


def test_the_operator_and_the_home_workspace_see_and_make_it(client, home):
    home("https://chat.example.test", slug="chat")
    for headers in (_platform_headers(client), _chat_headers(client)):
        assert reg.PROVIDER in _offered(client, headers)
        made = _create(client, headers)
        assert made.status_code == 201 and TOKEN not in made.text


@pytest.mark.parametrize("url", ["https://chat.example.test", "https://other.example.test", "https://platform.example.test", ""])
def test_no_other_workspace_sees_or_makes_it(client, home, url):
    home(url, slug="customer")
    headers = _headers(_login(client, ACTIVE_EMAIL, ACTIVE_PASSWORD, "customer"))
    assert reg.PROVIDER not in _offered(client, headers)
    assert "smtp" in _offered(client, headers)  # control: it still sees the others
    assert _create(client, headers).status_code == 422


@pytest.mark.parametrize("url, slug", [
    ("https://chat.example.test", "chat"), ("https://CHAT.example.test:8443/x", "chat"), ("http://acme.localhost:3001", "acme"),
    ("https://platform.example.test", "platform"), ("https://example.test", "default"), ("http://localhost:3001", "default"),
    ("http://10.0.0.5:3001", "default"), ("https://www.example.test", "default"), ("https://app.example.test", "default"),
    ("", None), ("not an address", None),
])
def test_the_home_workspace_follows_the_sign_in_page(url, slug):
    """The same rule as ``deriveTenantSlug`` (service_frontend/lib/tenant.ts); no address = no workspace."""
    assert reg.home_slug(url) == slug


def test_the_deploy_reads_the_home_workspaces_sign_in(client, home, session_factory):
    home("https://chat.example.test", slug="chat")
    assert _create(client, _chat_headers(client)).status_code == 201
    with session_factory() as db:
        assert reg.sign_in(db) == f"zzt-robot:{TOKEN}"
    # Another workspace's row is never the host's sign-in, however it got there.
    home("https://elsewhere.example.test")
    with session_factory() as db:
        assert reg.sign_in(db) is None


def test_the_home_workspaces_sign_in_wins_and_the_operators_stands_in(client, home, session_factory):
    home("https://chat.example.test", slug="chat")
    assert _create(client, _platform_headers(client), config={"username": "operator-robot"}).status_code == 201
    with session_factory() as db:
        assert reg.sign_in(db) == f"operator-robot:{TOKEN}"
    cid = _create(client, _chat_headers(client)).json()["id"]
    with session_factory() as db:
        assert reg.sign_in(db) == f"zzt-robot:{TOKEN}"
        db.get(Connection, cid).credentials_json = "not-readable"
        db.commit()
        assert reg.sign_in(db) == f"operator-robot:{TOKEN}"


def test_an_admin_replaces_the_token_and_never_reads_it(client, home, session_factory):
    home("https://chat.example.test", slug="chat")
    headers = _chat_headers(client)
    cid = _create(client, headers).json()["id"]
    new = TOKEN.replace("zzt", "zzu")
    changed = client.patch(f"/integrations/connections/{cid}", json={"credentials": {"token": new}}, headers=headers)
    assert changed.status_code == 200, changed.text
    with session_factory() as db:
        assert reg.sign_in(db) == f"zzt-robot:{new}"
    reads = [changed] + [client.get(f"/integrations/connections{path}", headers=headers) for path in ("", f"/{cid}", f"/{cid}/history", "/export?columns=name,provider,type,status")]
    for r in reads:
        assert r.status_code == 200, r.text
        assert TOKEN not in r.text and new not in r.text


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
        row = db.query(Connection).filter(Connection.provider == reg.PROVIDER).one()
        assert row.tenant_id == PLATFORM_TENANT_ID and TOKEN not in row.credentials_json
        row.credentials_json = "not-readable"
        db.commit()
        assert reg.sign_in(db) is None  # a changed master key reads as no sign-in, not a crash
