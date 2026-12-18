"""Intent (SOC-223): crew tests and test copies use only the crew's Postgres on
localhost:15432 and Redis on localhost:16379, never a remote service or 5432/6379."""
import pytest

from scripts.crew_test_guard import CrewTestRefused, assert_crew_test_url, endpoint, main


@pytest.fixture(autouse=True)
def _no_overrides(monkeypatch, tmp_path):
    monkeypatch.delenv("CREW_TEST_PG_URL", raising=False)
    monkeypatch.delenv("CREW_TEST_REDIS_URL", raising=False)
    monkeypatch.setenv("CREW_TEST_ENV_FILE", str(tmp_path / "absent.env"))


@pytest.mark.parametrize("url", [
    "postgresql://foundryx:foundryx@localhost:15432/foundryx_service_t1",
    "postgresql+psycopg2://u:p@127.0.0.1:15432/postgres",
    "redis://localhost:16379/3",
])
def test_crew_services_pass(url):
    assert_crew_test_url(url)


@pytest.mark.parametrize("url,reason", [
    ("postgresql://u:p@localhost:5432/x", "own Postgres"),
    ("postgresql://u:p@localhost/x", "own Postgres"),
    ("redis://localhost:6379/0", "own Redis"),
    ("redis://localhost/0", "own Redis"),
    ("postgresql://u:p@db.example.com:15432/x", "not on this machine"),
    ("redis://cache.example.com:16379/0", "not on this machine"),
    ("postgresql://u:p@localhost:15432/x?host=db.example.com", "not on this machine"),
    ("postgresql://u:p@localhost:15432/x?port=5432", "own Postgres"),
    ("postgresql://u:p@localhost:15433/x", "not the crew's service"),
])
def test_other_services_refused(url, reason):
    with pytest.raises(CrewTestRefused, match=reason):
        assert_crew_test_url(url)


def test_env_file_moves_crew_service(monkeypatch, tmp_path):
    f = tmp_path / "crew.env"
    f.write_text("CREW_TEST_PG_URL=postgresql://u:p@localhost:25432\n")
    monkeypatch.setenv("CREW_TEST_ENV_FILE", str(f))
    assert endpoint("postgresql://u:p@localhost:25432/x") == ("localhost", 25432)
    assert_crew_test_url("postgresql://u:p@localhost:25432/x")


def test_cli_exit_codes():
    assert main(["postgresql://u:p@localhost:15432/x", "redis://localhost:16379"]) == 0
    assert main(["postgresql://u:p@localhost:5432/x"]) == 3


def test_bootstrap_refuses_non_crew_services(monkeypatch):
    from scripts import bootstrap_db

    monkeypatch.setenv("CREW_TEST_GUARD", "1")
    monkeypatch.setenv("POSTGRES_ADMIN_URL", "postgresql://u:p@localhost:5432/postgres")
    with pytest.raises(SystemExit, match="bootstrap refused"):
        bootstrap_db._guard_crew_test_services()
    monkeypatch.delenv("CREW_TEST_GUARD")
    bootstrap_db._guard_crew_test_services()
