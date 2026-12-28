"""A change of the host address carries the signing secret (#528), on both
routes that set an address: the workspace's and the calling key's own."""
import pytest

from modules.omnichannel.models import HostConnection, HostKeyConnection
from modules.omnichannel.services.host_connection_service import connection_secret
from tests.test_omnichannel_api_gateway import _default_workspace_id
from tests.test_omnichannel_key_workflows import _key

BASE = "/api/v1/omnichannel"
URL = "https://host.example.com/hooks/Live"
NEW_URL = "https://new.example.com/hooks/Live"
SECRET = "s" * 40
NEW_SECRET = "n" * 40
ACTIONS = [{"key": "create_lead", "label": "Create lead"}]
NEW_ACTIONS = [{"key": "assign_staff", "label": "Assign to staff"}]
ROUTES = {"host-connection": HostConnection, "host-connection/this-key": HostKeyConnection}


@pytest.fixture(params=list(ROUTES))
def host(request, client, session_factory):
    """``(put, stored)`` for one route, with a host already connected."""
    _, hdr = _key(client, _default_workspace_id(session_factory), "host-key")

    def put(url, actions=ACTIONS, **secret):
        body = {"url": url, "actions": actions, **secret}
        return client.put(f"{BASE}/{request.param}", json=body, headers=hdr)

    def stored():
        db = session_factory()
        try:
            row = db.query(ROUTES[request.param]).one()
            return row.url, connection_secret(row), [a["key"] for a in row.actions_json]
        finally:
            db.close()

    assert put(URL, secret=SECRET).status_code == 200
    return put, stored


@pytest.mark.parametrize(
    "url",
    [
        NEW_URL,
        "https://host.example.com:8443/hooks/Live",
        "https://host.example.com/hooks/other",
        "https://host.example.com/hooks/live",
        "https://host.example.com/hooks/Live/",
        "https://host.example.com/hooks/Live?v=2",
    ],
    ids=["host", "port", "path", "path-case", "final-slash", "query"],
)
@pytest.mark.parametrize("secret", [{}, {"secret": None}], ids=["left-out", "null"])
def test_a_new_address_without_the_secret_is_refused_and_saves_nothing(host, url, secret):
    put, stored = host
    res = put(url, NEW_ACTIONS, **secret)
    assert res.status_code == 422, res.text
    error = res.json()["error"]
    assert error["code"] == "invalid_request"
    assert "secret" in error["message"] and "url" in error["message"]
    assert SECRET not in res.text
    assert stored() == (URL, SECRET, ["create_lead"])


@pytest.mark.parametrize("secret", [SECRET, NEW_SECRET], ids=["current", "new"])
def test_a_new_address_with_a_secret_is_saved(host, secret):
    put, stored = host
    res = put(NEW_URL, secret=secret)
    assert res.status_code == 200, res.text
    assert secret not in res.text
    assert stored() == (NEW_URL, secret, ["create_lead"])


@pytest.mark.parametrize(
    "url",
    [URL, f"  {URL} ", "HTTPS://Host.Example.COM/hooks/Live", "https://host.example.com:443/hooks/Live"],
    ids=["same", "spaces", "scheme-and-host-case", "default-port"],
)
def test_the_same_address_needs_no_secret(host, url):
    put, stored = host
    res = put(url, NEW_ACTIONS)
    assert res.status_code == 200, res.text
    assert stored() == (url.strip(), SECRET, ["assign_staff"])


def test_a_bare_host_and_its_root_path_are_the_same_address(host):
    put, stored = host
    assert put("https://host.example.com", secret=SECRET).status_code == 200
    assert put("https://host.example.com/").status_code == 200
    assert stored()[1] == SECRET


@pytest.mark.parametrize("secret", [{}, {"secret": NEW_SECRET}], ids=["left-out", "sent"])
def test_an_address_with_an_unreadable_port_is_refused(host, secret):
    put, stored = host
    res = put("https://host.example.com:70000/hooks/Live", NEW_ACTIONS, **secret)
    assert res.status_code == 422, res.text
    assert res.json()["error"]["code"] == "invalid_request"
    assert stored() == (URL, SECRET, ["create_lead"])


def test_an_unreadable_stored_address_counts_as_another_one(host, session_factory):
    put, stored = host
    unreadable = "https://host.example.com:70000/hooks/Live"
    db = session_factory()
    for model in ROUTES.values():
        db.query(model).update({"url": unreadable})
    db.commit()
    db.close()

    res = put(URL)
    assert res.status_code == 422, res.text
    assert "secret" in res.json()["error"]["message"]
    assert stored() == (unreadable, SECRET, ["create_lead"])

    assert put(URL, secret=NEW_SECRET).status_code == 200
    assert stored() == (URL, NEW_SECRET, ["create_lead"])
