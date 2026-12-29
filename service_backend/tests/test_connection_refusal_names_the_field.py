"""F585 / F624: a refused connection save says WHICH field is wrong, and names the service in words.

``detail`` stays the plain sentence every caller reads; ``fieldErrors`` sits beside it and is what the
form puts next to the field."""
import re

import pytest

from app.integrations import all_providers, get_provider
from modules.autocount.sql_source.host_list import SqlHostListProvider
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD

URL = "/integrations/connections"
AC = {"baseUrl": "https://erp.example.com", "auth": "none"}


@pytest.fixture
def h(client):
    res = client.post("/auth/login", json={"email": ACTIVE_EMAIL, "password": ACTIVE_PASSWORD})
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _smtp(host="smtp.example.com"):
    return {"provider": "smtp", "name": "Mail", "config": {"host": host, "port": "587"}, "credentials": {}}


def _llm(provider, name="Mine"):
    return {"provider": provider, "name": name, "config": {}, "credentials": {"apiKey": "k"}}


def test_a_refused_value_names_its_field_on_create_and_on_save(client, h):
    res = client.post(URL, json=_smtp("10.0.0.1"), headers=h)
    assert res.status_code == 422
    assert isinstance(res.json()["detail"], str)
    assert res.json()["fieldErrors"] == {"config.host": res.json()["detail"]}

    made = client.post(URL, json=_smtp(), headers=h).json()
    res = client.patch(f"{URL}/{made['id']}", json={"config": {"host": "10.0.0.2"}}, headers=h)
    assert res.status_code == 422
    assert res.json()["fieldErrors"] == {"config.host": res.json()["detail"]}


def test_a_secret_sent_as_plain_config_names_the_secret(client, h):
    body = _smtp()
    body["config"]["password"] = "x"
    assert list(client.post(URL, json=body, headers=h).json()["fieldErrors"]) == ["credentials.password"]


def test_a_second_connection_of_one_type_is_refused_beside_the_provider(client, h):
    client.post(URL, json=_smtp(), headers=h)
    res = client.post(URL, json=_smtp(), headers=h)
    assert res.status_code == 409
    assert res.json()["fieldErrors"] == {"provider": res.json()["detail"]}
    unknown = client.post(URL, json={**_smtp(), "provider": "nope"}, headers=h)
    assert list(unknown.json()["fieldErrors"]) == ["provider"]


@pytest.mark.parametrize("provider", ["stripe", "anthropic", "openai"])
def test_a_second_connection_of_one_service_names_it_in_words(client, h, provider):
    """F624: this branch printed the provider key."""
    title = get_provider(provider).title
    first = client.post(URL, json=_llm(provider), headers=h)
    assert first.status_code == 201, first.text
    res = client.post(URL, json=_llm(provider), headers=h)
    assert res.status_code == 409
    article = "An" if title[0] in "AEIOU" else "A"
    said = f'{article} {title} connection ("Mine") already exists for this workspace - disconnect it first.'
    assert res.json()["detail"] == said
    assert res.json()["fieldErrors"] == {"provider": said}


def test_a_refusal_about_no_field_carries_none(client, h):
    res = client.get(f"{URL}/missing", headers=h)
    assert res.status_code == 404 and "fieldErrors" not in res.json()


@pytest.mark.parametrize("provider, config, field", [
    ("smtp", {"host": "10.0.0.1"}, "host"),
    ("s3", {"cdnBaseUrl": "ftp://x"}, "cdnBaseUrl"),
    ("s3", {"cdnBaseUrl": "http://cdn.example.com"}, "cdnBaseUrl"),
    ("s3", {"endpointUrl": "https://s3.example.com/?a=1"}, "endpointUrl"),
    ("r2", {"accountId": "a/b"}, "accountId"),
    ("respondio", {"baseUrl": "http://localhost"}, "baseUrl"),
    ("studio_image_registry", {"username": "a b"}, "username"),
    ("sorento", {"baseUrl": "ftp://x"}, "baseUrl"),
    ("google_forms", {"switch": "maybe"}, "switch"),
    ("google_forms", {"switch": "on", "clientId": "x"}, "clientId"),
    ("autocount", {"baseUrl": "ftp://x"}, "baseUrl"),
    ("autocount", {"baseUrl": "https://10.0.0.1"}, "baseUrl"),
    ("autocount", {"pageSize": "x"}, "pageSize"),
    ("autocount", {"pageSize": "0"}, "pageSize"),
    ("autocount", {"requestTimeoutSeconds": "x"}, "requestTimeoutSeconds"),
    ("autocount", {"requestTimeoutSeconds": "-1"}, "requestTimeoutSeconds"),
    ("autocount", {"maxConcurrentPages": "x"}, "maxConcurrentPages"),
    ("autocount", {"maxConcurrentPages": "999"}, "maxConcurrentPages"),
    ("autocount", {"pagePauseSeconds": "x"}, "pagePauseSeconds"),
    ("autocount", {"pagePauseSeconds": "-1"}, "pagePauseSeconds"),
    ("autocount", {"oneRequestAtATime": "maybe"}, "oneRequestAtATime"),
    ("autocount", {"slowPageSeconds": "x"}, "slowPageSeconds"),
    ("autocount", {"stockPageSize": "x"}, "stockPageSize"),
    ("autocount", {"stopMinutes": "-1"}, "stopMinutes"),
    ("autocount", {"printDoorUrl": "http://x"}, "printDoorUrl"),
    ("autocount", {"printLayoutIV": "a\nb"}, "printLayoutIV"),
    ("autocount", {"apiKeyHeader": "a b"}, "apiKeyHeader"),
    ("autocount", {"apiKeyFormat": "none"}, "apiKeyFormat"),
    ("autocount", {**AC, "apiKeyOnReads": "yes"}, "apiKeyOnReads"),
    ("autocount_sql_hosts", {"refuse": "maybe", "hosts": ""}, "refuse"),
    ("autocount_sql_hosts", {"refuse": "on"}, "hosts"),
    ("autocount_sql_hosts", {"refuse": "on", "hosts": "a b"}, "hosts"),
])
def test_every_provider_rule_names_a_field_of_its_own_form(provider, config, field):
    p = get_provider(provider)
    problem = p.validate_config(config)
    assert problem and problem.field == field
    assert field in {f["key"] for f in p.fields()}
    # SHARED-SERVICE-3 F1008: the field is named as on the form, never by its raw key.
    raw = {f["key"] for f in p.fields() if f["key"] != f["key"].lower()}
    assert not raw & set(re.findall(r"\w+", problem)), str(problem)


def test_the_database_host_rule_names_the_host(monkeypatch):
    p = get_provider("sql_database")
    monkeypatch.setattr("modules.autocount.sql_provider.save_error", lambda *_: "Not allowed.")
    problem = p.validate_config({"dbType": "mssql", "host": "10.0.0.1", "port": "1433"})
    assert problem == "Not allowed." and problem.field == "host"


@pytest.mark.parametrize("before, after, field", [
    ("off", "on", "refuse"),
    ("on", "on", "hosts"),
])
def test_the_server_list_names_what_was_changed(monkeypatch, before, after, field):
    from modules.autocount.services import sql_host_service

    monkeypatch.setattr(sql_host_service.SqlHostService, "__init__", lambda self, db: None)
    monkeypatch.setattr(sql_host_service.SqlHostService, "change_refusal", lambda *a: "Not saved.")
    problem = SqlHostListProvider().check_change(
        None, {"hosts": "a", "refuse": before}, {"hosts": "", "refuse": after}
    )
    assert problem == "Not saved." and problem.field == field


def test_no_provider_with_a_save_rule_is_left_out():
    """A new provider with a save rule belongs in the table above."""
    covered = {
        "smtp", "s3", "r2", "respondio", "studio_image_registry", "sorento", "autocount", "autocount_sql_hosts",
        "sql_database", "google_forms",
    }
    assert {p.provider for p in all_providers() if hasattr(p, "validate_config")} == covered
