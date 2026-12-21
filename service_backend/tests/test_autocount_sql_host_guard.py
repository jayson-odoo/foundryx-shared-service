"""FOSS-22 exploit tests: a tenant cannot aim the AutoCount SQL source at an
internal address.

The SQL source connects with a database driver, not an HTTP client, so the
house egress guard (``app.services.url_guard``) never ran on it: a tenant with
``autocount.companies.manage`` could type ``127.0.0.1`` / ``169.254.169.254`` /
a ``10.x`` address / a name resolving inward and make the backend open a TCP
connection there (an internal port scan through the Test button, and a login
attempt against whatever database answers).

The guard runs at SAVE (``SqlDatabaseProvider.validate_config``) and again
right before connecting (``build_url``, shared by the Test button engine and
the cached run engine), where it also pins the connection to the address it
checked. An operator-only setting (``AUTOCOUNT_SQL_ALLOWED_HOSTS``) keeps the
production relay host (``host.docker.internal``) working.
"""
from __future__ import annotations

import socket

import pytest

from app.config import settings
from modules.autocount.sql_provider import SqlDatabaseProvider
from modules.autocount.sql_source.errors import SqlSourceError
from modules.autocount.sql_source.runtime import build_url

REFUSED = "The database host points at a private or internal address."
CREDS = {"password": "fake-password"}


def _config(host: str, *, db_type: str = "mssql", port: str = "1433") -> dict:
    return {"dbType": db_type, "host": host, "port": port, "database": "AED_TEST", "username": "ro"}


def _validate(config: dict):
    """The save-time hook the integrations service calls (``validate_config``)."""
    validate = getattr(SqlDatabaseProvider(), "validate_config", None)
    return validate(config) if validate is not None else None


def _resolver(mapping: dict):
    """A fake getaddrinfo: name -> list of addresses; unknown names fail."""

    def fake(host, port, *args, **kwargs):
        if host not in mapping:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        out = []
        for addr in mapping[host]:
            family = socket.AF_INET6 if ":" in addr else socket.AF_INET
            sockaddr = (addr, port or 0, 0, 0) if family == socket.AF_INET6 else (addr, port or 0)
            out.append((family, socket.SOCK_STREAM, 6, "", sockaddr))
        return out

    return fake


@pytest.fixture
def dns(monkeypatch):
    mapping: dict = {}
    monkeypatch.setattr(socket, "getaddrinfo", _resolver(mapping))
    return mapping


@pytest.fixture(autouse=True)
def _default_allowlist(monkeypatch):
    if "autocount_sql_allowed_hosts" in type(settings).model_fields:  # absent before FOSS-22 (red run)
        monkeypatch.setattr(settings, "autocount_sql_allowed_hosts", "host.docker.internal")


INTERNAL_LITERALS = [
    "127.0.0.1",
    "169.254.169.254",
    "10.1.2.3",
    "192.168.0.10",
    "172.21.0.1",
    "100.64.0.1",
    "0.0.0.0",
    "::1",
    "[::1]",
    "fe80::1",
    "fd00::5",
    "::ffff:127.0.0.1",
    "localhost",
    "db.localhost",
    "127.0.0.1\\A2006",
]


@pytest.mark.parametrize("host", INTERNAL_LITERALS)
def test_save_refuses_an_internal_host(host, dns):
    assert _validate(_config(host)) == REFUSED


@pytest.mark.parametrize("host", INTERNAL_LITERALS)
def test_connect_refuses_an_internal_host(host, dns):
    with pytest.raises(SqlSourceError) as err:
        build_url(_config(host), CREDS)
    assert err.value.message == REFUSED


def test_a_name_resolving_inward_is_refused_at_save_and_connect(dns):
    dns["inward.example.test"] = ["10.0.0.7"]
    assert _validate(_config("inward.example.test")) == REFUSED
    with pytest.raises(SqlSourceError) as err:
        build_url(_config("inward.example.test"), CREDS)
    assert err.value.message == REFUSED


def test_a_name_with_one_inward_address_among_public_ones_is_refused(dns):
    dns["mixed.example.test"] = ["93.184.215.14", "169.254.169.254"]
    with pytest.raises(SqlSourceError) as err:
        build_url(_config("mixed.example.test"), CREDS)
    assert err.value.message == REFUSED


def test_the_refusal_never_echoes_the_resolved_address(dns):
    dns["inward.example.test"] = ["10.0.0.7"]
    message = _validate(_config("inward.example.test"))
    assert "10.0.0.7" not in message


def test_the_test_button_refuses_before_any_connection(dns):
    def factory(config, credentials):  # pragma: no cover - must never be reached
        raise AssertionError("the engine factory must not run for an internal host")

    # The production probe engine goes through build_url: no injected factory.
    result = SqlDatabaseProvider().test(_config("169.254.169.254"), CREDS)
    assert result.ok is False
    assert result.message == REFUSED


def test_a_public_name_passes_and_the_connection_is_pinned_to_the_checked_address(dns):
    dns["db.example.test"] = ["93.184.215.14"]
    assert _validate(_config("db.example.test")) is None
    url = build_url(_config("db.example.test", port="1433"), CREDS)
    assert url.host == "93.184.215.14"
    assert url.port == 1433


def test_postgres_keeps_the_name_and_connects_to_the_checked_address(dns):
    """Hosted Postgres routes on the TLS server name (SNI): libpq keeps the
    typed name as ``host`` and connects to ``hostaddr`` without a lookup of
    its own (security review of this PR)."""
    dns["db.example.test"] = ["93.184.215.14"]
    url = build_url(_config("db.example.test", db_type="postgresql", port="5432"), CREDS)
    assert url.host == "db.example.test"
    assert url.query == {"hostaddr": "93.184.215.14"}


def test_postgres_with_a_literal_address_needs_no_hostaddr(dns):
    url = build_url(_config("93.184.215.15", db_type="postgresql", port="5432"), CREDS)
    assert url.host == "93.184.215.15"
    assert url.query == {}


def test_a_public_literal_passes(dns):
    url = build_url(_config("93.184.215.15"), CREDS)
    assert url.host == "93.184.215.15"


def test_a_named_instance_keeps_its_instance_after_the_pin(dns):
    dns["db.example.test"] = ["93.184.215.14"]
    url = build_url(_config("db.example.test\\A2006"), CREDS)
    assert url.host == "93.184.215.14\\A2006"


def test_save_accepts_a_name_that_does_not_resolve_yet(dns):
    """Save stays lenient on DNS (offline CI, a name created later): the
    connect-time check is the authoritative one."""
    assert _validate(_config("not-yet.example.test")) is None


def test_connect_refuses_a_name_that_does_not_resolve(dns):
    """At connect an unresolvable name is not handed to the driver, which
    would resolve it again (a second answer could point inward)."""
    with pytest.raises(SqlSourceError) as err:
        build_url(_config("not-yet.example.test"), CREDS)
    assert err.value.message == "The database server could not be reached. Check the host and port."


# ── who loses access: the production relay host keeps working ─────────────


def test_the_production_relay_host_passes_through_the_operator_allowlist(dns):
    """docker-compose.yml maps host.docker.internal to the compose gateway
    (172.21.0.1, private), where the Sorento SQL relay listens
    (documentation/ops/sorento-sql-relay.md). It stays reachable by NAME."""
    dns["host.docker.internal"] = ["172.21.0.1"]
    assert _validate(_config("host.docker.internal")) is None
    url = build_url(_config("host.docker.internal", port="14330"), CREDS)
    assert url.host == "host.docker.internal"


def test_the_allowlist_matches_the_name_only_not_its_address(dns):
    dns["host.docker.internal"] = ["172.21.0.1"]
    assert _validate(_config("172.21.0.1")) == REFUSED


def test_an_allowlist_entry_with_a_port_allows_only_that_port(monkeypatch, dns):
    monkeypatch.setattr(settings, "autocount_sql_allowed_hosts", "host.docker.internal:14330")
    dns["host.docker.internal"] = ["172.21.0.1"]
    assert build_url(_config("host.docker.internal", port="14330"), CREDS).host == "host.docker.internal"
    with pytest.raises(SqlSourceError):
        build_url(_config("host.docker.internal", port="5432"), CREDS)


def test_an_operator_can_allow_a_private_vpn_address(monkeypatch, dns):
    """Local dev on the VPN types the SQL host's private address; the
    operator adds it to the setting (never tenant-editable)."""
    monkeypatch.setattr(settings, "autocount_sql_allowed_hosts", "host.docker.internal, 10.20.30.40")
    assert build_url(_config("10.20.30.40"), CREDS).host == "10.20.30.40"


@pytest.mark.parametrize("entry", ["fd00::1", "[fd00::1]", "[fd00::1]:1433"])
def test_an_ipv6_allowlist_entry_matches(monkeypatch, dns, entry):
    monkeypatch.setattr(settings, "autocount_sql_allowed_hosts", entry)
    assert build_url(_config("fd00::1"), CREDS).host == "fd00::1"


@pytest.mark.parametrize("entry", ["[fd00::1]:5432", "[fd00::1", "host.docker.internal:x"])
def test_a_malformed_or_other_port_allowlist_entry_does_not_match(monkeypatch, dns, entry):
    monkeypatch.setattr(settings, "autocount_sql_allowed_hosts", entry)
    with pytest.raises(SqlSourceError):
        build_url(_config("fd00::1"), CREDS)


def test_an_empty_allowlist_refuses_the_relay_name(monkeypatch, dns):
    monkeypatch.setattr(settings, "autocount_sql_allowed_hosts", "")
    dns["host.docker.internal"] = ["172.21.0.1"]
    assert _validate(_config("host.docker.internal")) == REFUSED


# -- the cached run engine (code-review round) --------------------------------


def _pg(host: str) -> dict:
    return _config(host, db_type="postgresql", port="5432")


def test_a_resolver_outage_keeps_serving_the_engine_already_checked(dns):
    """A short DNS outage must not stop every run: the engine already built
    for the same target stays pinned to the address that passed the guard."""
    from modules.autocount.sql_source.runtime import SqlSourceRuntime

    runtime = SqlSourceRuntime()
    dns["db.example.test"] = ["93.184.215.14"]
    first = runtime.engine_for("conn-1", _pg("db.example.test"), CREDS)
    dns.clear()
    assert runtime.engine_for("conn-1", _pg("db.example.test"), CREDS) is first
    # A target with no engine yet still fails closed.
    with pytest.raises(SqlSourceError) as exc:
        runtime.engine_for("conn-2", _pg("db.example.test"), CREDS)
    assert "could not be reached" in str(exc.value)
    runtime.dispose_all()


def test_a_name_that_turns_inward_is_refused_even_with_a_cached_engine(dns):
    from modules.autocount.sql_source.runtime import SqlSourceRuntime

    runtime = SqlSourceRuntime()
    dns["db.example.test"] = ["93.184.215.14"]
    runtime.engine_for("conn-1", _pg("db.example.test"), CREDS)
    dns["db.example.test"] = ["10.0.0.5"]
    with pytest.raises(SqlSourceError) as exc:
        runtime.engine_for("conn-1", _pg("db.example.test"), CREDS)
    assert str(exc.value) == REFUSED


def test_the_host_lookup_runs_outside_the_shared_runtime_lock(monkeypatch):
    """A slow resolver for one connection must not stall every other
    connection's callers, so the lookup never runs under the shared lock."""
    from modules.autocount.sql_source.runtime import SqlSourceRuntime

    runtime = SqlSourceRuntime()
    held = []

    def fake(host, port, *args, **kwargs):
        held.append(runtime._lock.locked())
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port or 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    runtime.engine_for("conn-1", _pg("db.example.test"), CREDS)
    assert held and not any(held)
