"""A tenant-set HTTP address never reaches an internal address.

Pen-test findings: a tenant admin could set the Sorento CRM base URL to an
internal address (cloud metadata, a private service) and have the server send
the stored API key there, and an anonymous visitor could set it off through the
feedback phone check; the older AutoCount sign-in client checked its base URL
only when it was saved. A CRM address saved as plain http before the save-time
check existed would still have sent the key in clear. Every call site of such an address goes through the
egress guard: the address is refused before anything is sent, and at connect
time. (SMTP hosts: ``test_smtp_host_guard.py``.)

The real network is never touched: ``connections`` records every TCP connect
any client would have made and refuses it, so "nothing was sent" is observed,
not assumed.
"""
import logging

import httpcore
import pytest

PRIVATE_BASE = "https://10.0.0.5"
METADATA_BASE = "https://169.254.169.254"
# A public address over plain http: the stored key would cross the network in
# clear. A row saved before the save-time check can still hold one.
PLAIN_HTTP_BASE = "http://8.8.8.8"
KEY = "egress-test-key-not-real"


@pytest.fixture
def connections(monkeypatch):
    seen = []

    def record(self, host, port, timeout=None, local_address=None, socket_options=None):
        seen.append((host, port))
        raise httpcore.ConnectError("test network: no connections")

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", record)
    return seen


def _sink(base_url):
    from modules.autocount.sinks_sorento import SorentoSink

    return SorentoSink(base_url=base_url, api_key=KEY, entity_type="customer")


def test_a_sorento_push_to_a_private_address_is_refused_before_sending(connections):
    from modules.autocount.sinks_sorento import SorentoSinkError

    with pytest.raises(SorentoSinkError, match="not allowed"):
        _sink(PRIVATE_BASE).read_back(["C-001"])

    assert connections == []


def test_the_sorento_contract_read_never_reaches_a_private_address(connections):
    assert _sink(METADATA_BASE).fetch_contract_detail() is None
    assert connections == []


def test_the_sorento_connection_test_names_the_refusal_and_sends_nothing(connections):
    from modules.autocount.sorento_provider import SorentoProvider

    result = SorentoProvider().test({"baseUrl": METADATA_BASE}, {"apiKey": KEY})

    assert result.ok is False
    assert result.message == "The base URL cannot target a private or reserved IP."
    assert connections == []


def test_the_save_check_refuses_a_private_or_plain_http_sorento_address():
    from modules.autocount.sorento_provider import SorentoProvider

    provider = SorentoProvider()
    assert provider.validate_config({"baseUrl": PRIVATE_BASE}) is not None
    assert provider.validate_config({"baseUrl": "http://crm.example.com"}) is not None
    assert provider.validate_config({"baseUrl": "https://8.8.8.8"}) is None


def test_the_feedback_phone_check_never_reaches_a_private_address(connections):
    from modules.ideation.services import phone_verify

    with pytest.raises(phone_verify.PortalError) as caught:
        phone_verify._call((PRIVATE_BASE, KEY), "/api/v1/external/phone-check", {"phone": "60123456789"})

    assert caught.value.status_code == 503
    assert connections == []


def test_the_feedback_phone_check_never_sends_the_key_over_plain_http(connections):
    from modules.ideation.services import phone_verify

    with pytest.raises(phone_verify.PortalError) as caught:
        phone_verify._call((PLAIN_HTTP_BASE, KEY), "/api/v1/external/phone-check", {"phone": "60123456789"})

    assert caught.value.status_code == 503
    assert connections == []


def test_the_feedback_status_poke_never_sends_the_key_over_plain_http(connections, caplog):
    from modules.ideation.services import crm_poke

    with caplog.at_level(logging.WARNING, logger=crm_poke.logger.name):
        crm_poke._post(f"{PLAIN_HTTP_BASE}{crm_poke.POKE_PATH}", KEY, {"event_ids": [1]})

    assert connections == []
    assert "The CRM address must use https://." in caplog.text


def test_the_feedback_status_poke_never_reaches_a_private_address(connections, caplog):
    from modules.ideation.services import crm_poke

    with caplog.at_level(logging.WARNING, logger=crm_poke.logger.name):
        crm_poke._post(f"{METADATA_BASE}{crm_poke.POKE_PATH}", KEY, {"event_ids": [1]})

    assert connections == []
    assert "not a public address" in caplog.text


def test_the_autocount_sign_in_never_reaches_a_private_address(connections):
    from modules.autocount.client import AutoCountClient, AutoCountTransportError

    client = AutoCountClient(base_url=PRIVATE_BASE, app_id="app", user_id="user", password=KEY)

    with pytest.raises(AutoCountTransportError, match="not allowed"):
        client.login()
    assert connections == []


def test_the_development_loopback_exemption_is_an_address_not_a_name_prefix(monkeypatch):
    """Development lets a CRM on loopback through; a host NAME that merely
    starts with "127." can resolve anywhere and must not ride that exemption."""
    from app.config import settings
    from app.services.url_guard import dev_loopback_exempt

    monkeypatch.setattr(settings, "environment", "development")
    assert dev_loopback_exempt("localhost")
    assert dev_loopback_exempt("127.0.0.1")
    assert dev_loopback_exempt("127.5.6.7")
    assert not dev_loopback_exempt("127.attacker.example")
    assert not dev_loopback_exempt("127.0.0.1.attacker.example")
    monkeypatch.setattr(settings, "environment", "production")
    assert not dev_loopback_exempt("127.0.0.1")
