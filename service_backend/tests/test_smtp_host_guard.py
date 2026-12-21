"""A tenant's SMTP host is reached only at a public address.

Pen-test finding: the SMTP connection Test (and every send) connected to any
host a tenant typed, internal ones included, and the Test echoed what answered.
The platform's own row, the deployment's relay, may still use any host.

No real network: the resolver answer is scripted and every TCP connect is
recorded and refused, so "nothing was reached" is observed.
"""
import socket

import pytest

from app.integrations.smtp_provider import SmtpProvider
from app.models.tenant import PLATFORM_TENANT_ID
from app.services.url_guard import UrlGuardError

RESOLVES = {"smtp.internal.example": "10.0.0.5", "smtp.public.example": "93.184.216.34"}
CONFIG = {"port": 587, "security": "none"}


@pytest.fixture
def connects(monkeypatch):
    seen = []

    def getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (RESOLVES[host], port))]

    def create_connection(address, *args, **kwargs):
        seen.append(address)
        raise ConnectionRefusedError("test network: no connections")

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", create_connection)
    return seen


def test_a_tenant_test_to_an_internal_host_is_refused_without_connecting(connects):
    result = SmtpProvider().test(
        {**CONFIG, "host": "smtp.internal.example"}, {}, tenant_id="tenant-a"
    )

    assert result.ok is False
    assert result.message == "The SMTP host resolves to a private or reserved IP."
    assert connects == []


def test_a_tenant_send_to_an_internal_host_is_refused_without_connecting(connects):
    with pytest.raises(UrlGuardError):
        SmtpProvider().send(
            {**CONFIG, "host": "smtp.internal.example"}, {}, "a@example.com", "s", "<p>h</p>", "t"
        )
    assert connects == []


def test_a_public_host_is_reached_at_the_address_that_was_checked(connects):
    with pytest.raises(ConnectionRefusedError):
        SmtpProvider().send(
            {**CONFIG, "host": "smtp.public.example"}, {}, "a@example.com", "s", "<p>h</p>", "t"
        )
    assert connects == [("93.184.216.34", 587)]


def test_the_platform_relay_may_be_an_internal_host(connects):
    result = SmtpProvider().test(
        {**CONFIG, "host": "smtp.internal.example"}, {}, tenant_id=PLATFORM_TENANT_ID
    )

    assert result.ok is False  # the scripted network refuses every connect
    assert connects == [("smtp.internal.example", 587)]
