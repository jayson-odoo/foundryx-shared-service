"""FOSS-21 - WhatsApp onboarding binds only a number the exchanged token reaches.

Exploit: the Embedded Signup callback took ``phoneNumberId`` / ``wabaId``
from the client body and only checked service-wide uniqueness, so a tenant
could bind another business's phone number id (inbound routing then hands
that business's messages to this tenant). The ids must now come from (or be
proven by) the token Meta exchanged. Meta is faked with an httpx
MockTransport; every id and token here is a fake stable value.
"""
import httpx
import pytest

from app.config import settings
from tests.test_omnichannel_api_gateway import _default_workspace_id
from tests.test_omnichannel_partner_keys import _auth

CB = "/omnichannel/onboarding/oauth-callback"
MANUAL = "/omnichannel/onboarding/manual-connect"
REFUSED = "This WhatsApp number is not reachable with the account you connected."


@pytest.fixture
def real(monkeypatch):
    monkeypatch.setattr(settings, "meta_app_id", "test-app-id")
    monkeypatch.setattr(settings, "meta_app_secret", "test-app-secret")


def _fake_meta(monkeypatch, wabas):
    """``wabas`` = {waba_id: [phone ids]} the exchanged token was granted."""
    from modules.omnichannel.adapters.whatsapp_cloud import WhatsAppCloudAdapter
    from modules.omnichannel.services import onboarding_service

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/oauth/access_token"):
            return httpx.Response(200, json={"access_token": "fake-exchanged-token"})
        if path.endswith("/debug_token"):
            return httpx.Response(200, json={"data": {"granular_scopes": [
                {"scope": "whatsapp_business_management", "target_ids": list(wabas)}]}})
        for waba, ids in wabas.items():
            if path.endswith(f"/{waba}/phone_numbers"):
                return httpx.Response(200, json={"data": [
                    {"id": pid, "display_phone_number": f"+60 {i}"} for i, pid in enumerate(ids)]})
        if path.endswith("/phone_numbers"):
            # A WABA the token was not granted: Meta refuses.
            return httpx.Response(403, json={"error": {"code": 200, "message": "no permission"}})
        return httpx.Response(200, json={})

    fake = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(
        onboarding_service, "get_adapter",
        lambda channel_type="WHATSAPP": WhatsAppCloudAdapter(client=fake),
    )


def _channels_with(session_factory, phone_number_id):
    from modules.omnichannel.models import Channel

    db = session_factory()
    try:
        return db.query(Channel).filter(Channel.phone_number_id == phone_number_id).count()
    finally:
        db.close()


def test_foreign_phone_number_id_is_refused(client, session_factory, real, monkeypatch):
    _fake_meta(monkeypatch, {"waba-own": ["pn-own-1"]})
    res = client.post(CB, headers=_auth(client), json={
        "workspaceId": _default_workspace_id(session_factory), "code": "c1",
        "wabaId": "waba-victim", "phoneNumberId": "pn-victim-1",
    })
    assert res.status_code == 403, res.text
    assert res.json()["detail"] == REFUSED
    assert _channels_with(session_factory, "pn-victim-1") == 0


def test_foreign_waba_with_own_phone_is_refused(client, session_factory, real, monkeypatch):
    _fake_meta(monkeypatch, {"waba-own": ["pn-own-1"]})
    res = client.post(CB, headers=_auth(client), json={
        "workspaceId": _default_workspace_id(session_factory), "code": "c2",
        "wabaId": "waba-victim", "phoneNumberId": "pn-own-1",
    })
    assert res.status_code == 403, res.text
    assert _channels_with(session_factory, "pn-own-1") == 0


def test_every_number_of_an_own_waba_still_connects(client, session_factory, real, monkeypatch):
    """Who loses access: a tenant owning several numbers under one WABA keeps
    connecting any of them, with or without the WABA id."""
    _fake_meta(monkeypatch, {"waba-own": ["pn-own-1", "pn-own-2", "pn-own-3"]})
    ws = _default_workspace_id(session_factory)
    second = client.post(CB, headers=_auth(client), json={
        "workspaceId": ws, "code": "c3", "wabaId": "waba-own", "phoneNumberId": "pn-own-2"})
    assert second.status_code == 201, second.text
    assert second.json()["phoneNumberId"] == "pn-own-2"
    third = client.post(CB, headers=_auth(client), json={
        "workspaceId": ws, "code": "c4", "phoneNumberId": "pn-own-3"})
    assert third.status_code == 201, third.text
    assert third.json()["phoneNumberId"] == "pn-own-3"


def test_no_ids_still_takes_the_first_number_of_the_token(client, session_factory, real, monkeypatch):
    _fake_meta(monkeypatch, {"waba-own": ["pn-own-a", "pn-own-b"]})
    res = client.post(CB, headers=_auth(client), json={
        "workspaceId": _default_workspace_id(session_factory), "code": "c5"})
    assert res.status_code == 201, res.text
    assert res.json()["phoneNumberId"] == "pn-own-a"


def test_manual_connect_refuses_a_waba_the_number_is_not_on(client, session_factory, real, monkeypatch):
    """Same cause on the manual path: the pasted WABA id was stored unchecked."""
    _fake_meta(monkeypatch, {"waba-own": ["pn-own-m"]})
    ws = _default_workspace_id(session_factory)
    res = client.post(MANUAL, headers=_auth(client), json={
        "workspaceId": ws, "accessToken": "fake-system-user-token",
        "wabaId": "waba-victim", "phoneNumberId": "pn-own-m"})
    assert res.status_code == 400, res.text
    assert res.json()["detail"] == REFUSED
    assert _channels_with(session_factory, "pn-own-m") == 0

    ok = client.post(MANUAL, headers=_auth(client), json={
        "workspaceId": ws, "accessToken": "fake-system-user-token",
        "wabaId": "waba-own", "phoneNumberId": "pn-own-m"})
    assert ok.status_code == 201, ok.text


def test_a_number_on_a_second_waba_connects_with_that_waba(client, session_factory, real, monkeypatch):
    """Review L4: the client sends only the phone id; the number sits on the
    token's SECOND WABA. It connects, and the stored WABA is the number's own."""
    _fake_meta(monkeypatch, {"waba-a": ["pn-a1"], "waba-b": ["pn-b1"]})
    res = client.post(CB, headers=_auth(client), json={
        "workspaceId": _default_workspace_id(session_factory), "code": "c6", "phoneNumberId": "pn-b1"})
    assert res.status_code == 201, res.text
    from modules.omnichannel.models import Channel

    db = session_factory()
    try:
        assert db.query(Channel).filter(Channel.phone_number_id == "pn-b1").one().waba_id == "waba-b"
    finally:
        db.close()
