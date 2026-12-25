"""DESIGNER-3D-FINISH S6: every guest call reaches SS from the studio server, so the per-visitor limits need the visitor.
The studio signs the visitor's address (fork ``sorento/visitor.ts``, same test vector) for the start; later calls count per guest."""
from __future__ import annotations

import time

import pytest
from fastapi import Request

from app.config import settings
from tests.planner3d_helpers import p3, worker_token  # noqa: F401
from tests.test_planner3d_studio_adapter import BASE, CODE, _h, crm, tok, world  # noqa: F401
from tests.test_planner3d_studio_guest import START, guest, pub  # noqa: F401
from modules.planner3d.studio_adapter import session_secret, visitor

VECTOR = ("test-secret-at-least-32-characters-long!!", "203.0.113.7", 1797937200,
          "10ed7c4c06297b7f3b9ab6ee970176d9d1cada32e8649602e590dc66fce63830")


def _start(client, header=None):
    return client.post(START, json={"company": CODE}, headers={"X-Studio-Visitor": header} if header else {}).status_code


def test_the_signature_is_the_one_the_studio_makes():
    secret, ip, at, mac = VECTOR
    assert visitor.sign(secret, ip, at) == f"{ip};{at};{mac}"


def test_each_visitor_has_their_own_start_limit(client, pub, monkeypatch):
    monkeypatch.setattr(settings, "throttle_planner3d_studio_start_max_requests", 1)
    sign = lambda ip: visitor.sign(session_secret.derive(), ip, int(time.time()))  # noqa: E731
    assert _start(client, sign("203.0.113.7")) == 200
    assert _start(client, sign("203.0.113.7")) == 429
    assert _start(client, sign("203.0.113.8")) == 200
    assert _start(client, sign("2001:db8::1")) == 200


def test_one_ipv6_home_network_is_one_visitor(client, pub, monkeypatch):
    """A visitor gets a whole /64, so a new address in it is not a new visitor."""
    monkeypatch.setattr(settings, "throttle_planner3d_studio_start_max_requests", 1)
    sign = lambda ip: visitor.sign(session_secret.derive(), ip, int(time.time()))  # noqa: E731
    assert _start(client, sign("2001:db8:1:2::1")) == 200
    assert _start(client, sign("2001:db8:1:2:ffff::9")) == 429
    assert _start(client, sign("2001:db8:1:3::1")) == 200
    assert _start(client, sign("::ffff:203.0.113.7")) == 200
    assert _start(client, sign("203.0.113.7")) == 429


@pytest.mark.parametrize("case", ["wrong_secret", "changed_ip", "old", "future", "junk", "not_an_ip"])
def test_a_start_that_is_not_signed_right_counts_with_every_other_unsigned_start(client, pub, monkeypatch, case):
    monkeypatch.setattr(settings, "throttle_planner3d_studio_start_max_requests", 1)
    now, secret = int(time.time()), session_secret.derive()
    header = {
        "wrong_secret": visitor.sign("another", "203.0.113.7", now),
        "changed_ip": visitor.sign(secret, "203.0.113.7", now).replace("113.7", "113.9"),
        "old": visitor.sign(secret, "203.0.113.7", now - 3600),
        "future": visitor.sign(secret, "203.0.113.7", now + 3600),
        "junk": "a;b;c;\u00e9".encode("latin-1"),
        "not_an_ip": visitor.sign(secret, "everyone", now),
    }[case]
    assert _start(client) == 200
    assert _start(client, header) == 429


def test_unsigned_starts_from_different_addresses_share_one_count():
    """The studio always signs, so an unsigned start is not a visitor of the page: its address gives it no count of its own."""
    ask = lambda ip: visitor.address(Request({"type": "http", "headers": [], "client": (ip, 1)}))  # noqa: E731
    assert ask("198.51.100.7") == ask("198.51.100.8") == visitor.UNSIGNED


def test_one_busy_guest_does_not_use_up_another_guests_calls(client, pub, crm, monkeypatch):
    a, b = (client.post(START, json={"company": CODE}).json()["access_token"] for _ in range(2))
    monkeypatch.setattr(settings, "throttle_planner3d_studio_guest_max_requests", 1)
    me = lambda token: client.get(f"{BASE}/v1/auth/me", headers=_h(token)).status_code  # noqa: E731
    assert [me(a), me(a), me(b)] == [200, 429, 200]
