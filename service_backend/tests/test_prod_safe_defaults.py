"""FOSS-29 exploit tests: production starts safe by default.

1. API docs: ``main.py`` turned FastAPI's own ``docs_url``/``redoc_url`` off
   but re-added ``/docs`` and ``/redoc`` as open routes, and ``/openapi.json``
   stayed open, so production published the whole route map (every internal,
   module and gateway route with its schema) to anyone.
2. ``environment`` defaulted to "development", so a host started without
   ENVIRONMENT ran every development relaxation (unsigned Meta webhooks
   accepted, the AI stub, loopback CRM / AutoCount hosts, the planner sample
   catalogue ...).
3. The PDF renderer fetched tenant-authored ``<img src>`` with WeasyPrint's own
   fetcher after a name check of its own: redirects were followed (a public
   URL answering 302 to 169.254.169.254 was fetched), the shared address
   space 100.64.0.0/10 passed, and the driver resolved the name again after
   the check (rebinding).
"""
from __future__ import annotations

import socket

import httpx
import pytest

from app.config import Settings, settings


# ── 1. API docs gated in production ─────────────────────────────────────────

DOC_PATHS = ("/docs", "/redoc", "/openapi.json")


@pytest.mark.parametrize("path", DOC_PATHS)
def test_api_docs_are_closed_in_production(client, monkeypatch, path):
    monkeypatch.setattr(settings, "environment", "production")
    assert client.get(path).status_code == 404


@pytest.mark.parametrize("path", DOC_PATHS)
def test_api_docs_are_closed_for_an_unknown_environment(client, monkeypatch, path):
    """Fail closed: a typo or a new name is not a development host."""
    monkeypatch.setattr(settings, "environment", "prod")
    assert client.get(path).status_code == 404


@pytest.mark.parametrize("environment", ["development", "test", "staging"])
@pytest.mark.parametrize("path", DOC_PATHS)
def test_api_docs_stay_open_on_dev_test_and_staging(client, monkeypatch, environment, path):
    """Who loses access: operators keep the docs on a dev box, in CI and on a
    crew test copy (test-copy.sh sets ENVIRONMENT=staging)."""
    monkeypatch.setattr(settings, "environment", environment)
    assert client.get(path).status_code == 200


def test_the_spec_is_still_generated_in_process():
    """packages/shared-service-client/scripts/dump_openapi.py and the gateway
    route tests read app.openapi() directly, never over HTTP."""
    from app.main import app

    assert "/auth/login" in app.openapi()["paths"]


# ── 2. environment defaults to production ───────────────────────────────────


def test_environment_defaults_to_production_when_unset(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    fresh = Settings(_env_file=None, database_url="postgresql://x:x@localhost/x", jwt_secret="fake-secret")
    assert fresh.environment == "production"


def test_an_explicit_environment_still_wins(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "staging")
    fresh = Settings(_env_file=None, database_url="postgresql://x:x@localhost/x", jwt_secret="fake-secret")
    assert fresh.environment == "staging"


def test_the_test_suite_sets_its_environment_explicitly():
    """conftest pins ENVIRONMENT=development before the app is imported, so
    the suite never rides the default."""
    import os

    assert os.environ.get("ENVIRONMENT") == "development"


# ── 3. PDF image fetch behind the shared egress guard ───────────────────────


def _fetcher(session_factory):
    from app.models.tenant import DEFAULT_TENANT_ID
    from app.template_engine.renderer import make_url_fetcher

    db = session_factory()
    return db, make_url_fetcher(db, DEFAULT_TENANT_ID)


@pytest.fixture
def weasy_calls(monkeypatch):
    """Record any call into WeasyPrint's own network fetcher."""
    import weasyprint

    calls = []
    real = weasyprint.default_url_fetcher

    def recorder(url, *args, **kwargs):
        calls.append(url)
        if url.startswith("data:"):
            return real(url, *args, **kwargs)
        raise OSError("network disabled in tests")

    monkeypatch.setattr(weasyprint, "default_url_fetcher", recorder)
    return calls


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/x.png",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/a.png",
        "http://100.64.0.1/a.png",
        "http://[::ffff:127.0.0.1]/a.png",
        "file:///etc/passwd",
    ],
)
def test_an_internal_image_url_is_refused_without_a_request(session_factory, weasy_calls, url):
    db, fetch = _fetcher(session_factory)
    try:
        with pytest.raises(Exception):
            fetch(url)
    finally:
        db.close()
    assert weasy_calls == []


def test_a_name_resolving_inward_is_refused(session_factory, weasy_calls, monkeypatch):
    def fake(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", port or 80))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    db, fetch = _fetcher(session_factory)
    try:
        with pytest.raises(Exception):
            fetch("http://img.example.test/logo.png")
    finally:
        db.close()
    assert weasy_calls == []


def test_a_redirect_is_not_followed(session_factory, weasy_calls, monkeypatch):
    """A public image URL answering 302 to the metadata address must not be
    fetched: the guarded client does not follow redirects."""
    from app.template_engine import renderer

    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})

    monkeypatch.setattr(renderer, "_image_transport", lambda: httpx.MockTransport(handler), raising=False)
    monkeypatch.setattr(renderer, "_is_blocked_fetch_url", lambda url: False)
    db, fetch = _fetcher(session_factory)
    try:
        with pytest.raises(Exception):
            fetch("https://img.example.test/logo.png")
    finally:
        db.close()
    assert seen == ["https://img.example.test/logo.png"]
    assert weasy_calls == []


def test_a_public_image_renders(session_factory, weasy_calls, monkeypatch):
    from app.template_engine import renderer

    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=png, headers={"content-type": "image/png"})

    monkeypatch.setattr(renderer, "_image_transport", lambda: httpx.MockTransport(handler), raising=False)
    monkeypatch.setattr(renderer, "_is_blocked_fetch_url", lambda url: False)
    db, fetch = _fetcher(session_factory)
    try:
        result = fetch("https://img.example.test/logo.png")
    finally:
        db.close()
    assert result["string"] == png
    assert result["mime_type"] == "image/png"
    assert weasy_calls == []


def test_an_oversize_image_is_refused(session_factory, monkeypatch):
    from app.template_engine import renderer

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * (renderer.IMAGE_FETCH_MAX_BYTES + 1))

    monkeypatch.setattr(renderer, "_image_transport", lambda: httpx.MockTransport(handler), raising=False)
    monkeypatch.setattr(renderer, "_is_blocked_fetch_url", lambda url: False)
    db, fetch = _fetcher(session_factory)
    try:
        with pytest.raises(Exception):
            fetch("https://img.example.test/big.png")
    finally:
        db.close()


def test_a_data_url_still_renders_inline(session_factory, weasy_calls):
    db, fetch = _fetcher(session_factory)
    try:
        result = fetch("data:image/png;base64,iVBORw0KGgo=")
    finally:
        db.close()
    assert result is not None


def test_autocount_writes_need_an_explicit_production_environment(monkeypatch):
    """Security review of this PR: the AutoCount write guard read the old
    "development" default as its fail-safe (db3 only, simulate by default).
    A host that only rides the new "production" default keeps that fail-safe;
    an explicit ENVIRONMENT=production (compose, deploy.yml) is production."""
    from modules.autocount.write_back import guard

    monkeypatch.delenv("ENVIRONMENT", raising=False)
    defaulted = Settings(_env_file=None, database_url="postgresql://x:x@localhost/x", jwt_secret="fake-secret")
    assert defaulted.environment == "production"
    monkeypatch.setattr(guard, "settings", defaulted)
    assert guard.is_production() is False
    assert guard.writable_books() <= guard.TEST_BOOKS

    monkeypatch.setenv("ENVIRONMENT", "production")
    explicit = Settings(_env_file=None, database_url="postgresql://x:x@localhost/x", jwt_secret="fake-secret")
    monkeypatch.setattr(guard, "settings", explicit)
    assert guard.is_production() is True
