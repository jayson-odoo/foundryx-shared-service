"""Crew test guard: tests and test copies use only the crew's own Postgres and Redis.

The crew's services are Postgres on localhost:15432 and Redis on localhost:16379.
This refuses any URL that is not on this machine, and any on 5432 or 6379, the
ports a machine's own services take. Same rule as sorento-crm's crew_test_services.

Inputs, first set wins: the CREW_TEST_PG_URL / CREW_TEST_REDIS_URL environment,
the crew env file (CREW_TEST_ENV_FILE, default /srv/crew-test/crew-test.env),
then the defaults below.

  python -m scripts.crew_test_guard URL...   exit 3 unless every URL is on the
                                             crew's service of its scheme
Library use: assert_crew_test_url(url); bootstrap_db calls it only when
CREW_TEST_GUARD=1, because the same script bootstraps production.
"""
import os
import sys
from urllib.parse import parse_qs, urlsplit

PG_DEFAULT = "postgresql://foundryx:foundryx@localhost:15432"
REDIS_DEFAULT = "redis://localhost:16379"
ENV_FILE_DEFAULT = "/srv/crew-test/crew-test.env"
_LOCAL = {"localhost", "127.0.0.1", "::1"}
_OWN_PORTS = {"postgres": 5432, "redis": 6379}


class CrewTestRefused(Exception):
    pass


def _kind(url: str) -> str:
    scheme = urlsplit(url).scheme.split("+")[0]
    if scheme in ("postgres", "postgresql"):
        return "postgres"
    if scheme in ("redis", "rediss"):
        return "redis"
    raise CrewTestRefused(f"not a Postgres or Redis URL: {scheme or url!r}")


def endpoint(url: str) -> tuple[str, int]:
    """(host, port) the URL connects to; a libpq host= or port= query wins over the authority."""
    kind = _kind(url)
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    host = (query.get("host", [parts.hostname or ""])[0]).lower()
    port = int(query["port"][0]) if "port" in query else (parts.port or _OWN_PORTS[kind])
    if host in _LOCAL:
        host = "localhost"
    return host or "<socket>", port


def _env_file_value(name: str, path: str) -> str:
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError:
        return ""
    values = [ln.split("=", 1)[1] for ln in lines if ln.startswith(name + "=")]
    return values[-1].strip("\"'") if values else ""


def crew_url(kind: str) -> str:
    name = "CREW_TEST_PG_URL" if kind == "postgres" else "CREW_TEST_REDIS_URL"
    default = PG_DEFAULT if kind == "postgres" else REDIS_DEFAULT
    path = os.environ.get("CREW_TEST_ENV_FILE", ENV_FILE_DEFAULT)
    return os.environ.get(name) or _env_file_value(name, path) or default


def assert_crew_test_url(url: str) -> None:
    kind = _kind(url)
    host, port = endpoint(url)
    label = "Postgres" if kind == "postgres" else "Redis"
    if host != "localhost":
        raise CrewTestRefused(f"{label} URL is on {host}:{port}, not on this machine")
    if port == _OWN_PORTS[kind]:
        raise CrewTestRefused(
            f"{label} URL is on localhost:{port}, the port a machine's own {label} takes; "
            f"crew tests use their own ({endpoint(crew_url(kind))[1]})"
        )
    want = endpoint(crew_url(kind))
    if (host, port) != want:
        raise CrewTestRefused(f"{label} URL is on {host}:{port}, not the crew's service on {want[0]}:{want[1]}")


def main(argv: list[str]) -> int:
    try:
        for url in argv:
            assert_crew_test_url(url)
    except CrewTestRefused as exc:
        print(f"crew test guard: {exc}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
