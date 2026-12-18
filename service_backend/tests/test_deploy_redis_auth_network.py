"""Plan 39 (sprint-5): Redis password and a separate frontend network.

Source: pen-test High finding 4 - production Redis had no password and shared
`foundryx_ss_network` with the frontend container. These tests parse the real
`docker-compose.yml` (no Docker); the deploy order and the password checks are
exercised against the real script in `test_deploy_blue_green_script.py`.
"""
from __future__ import annotations

import ipaddress
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"
SCRIPT_PATH = REPO_ROOT / "scripts" / "blue_green_deploy.sh"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "deploy.yml"
DEPLOY_MD_PATH = REPO_ROOT / "DEPLOY.md"
ENV_EXAMPLE_PATH = REPO_ROOT / ".env.example"

NET = "foundryx_ss_network"
WEB = "foundryx_ss_web"
FRONTENDS = {"frontend_blue", "frontend_green", "studio"}
API_COLORS = {"backend_blue", "backend_green"}


@pytest.fixture(scope="module")
def compose():
    with open(COMPOSE_PATH) as f:
        return yaml.safe_load(f)


def _net_names(service: dict) -> set:
    nets = service.get("networks") or []
    return set(nets.keys()) if isinstance(nets, dict) else set(nets)


# AC-39-01
def test_redis_requires_the_password_and_compose_stops_without_it(compose):
    command = compose["services"]["redis"]["command"]
    assert re.search(r"--requirepass\s+\"?\$\{REDIS_PASSWORD:\?", command), command
    assert "--appendonly yes" in command, command


def test_no_redis_password_value_is_committed():
    """The repo is public: only an interpolation, a `<placeholder>`, a
    `${{ secrets.* }}` reference or the `.env.example` CHANGE_ME stand-in may
    follow REDIS_PASSWORD, `redis://default:` or `--requirepass`."""
    offenders = []
    for path in (COMPOSE_PATH, SCRIPT_PATH, WORKFLOW_PATH, DEPLOY_MD_PATH, ENV_EXAMPLE_PATH):
        for n, line in enumerate(path.read_text().splitlines(), start=1):
            values = re.findall(r"REDIS_PASSWORD=(\S*)", line)
            values += re.findall(r"redis://default:([^@\s]*)@", line)
            values += re.findall(r"--requirepass\s+(\S+)", line)
            for raw in values:
                val = raw.strip("`\"'")
                if val and not val.startswith(("$", "<", "CHANGE_ME")):
                    offenders.append(f"{path.name}:{n}: {line.strip()}")
    assert not offenders, offenders


# AC-39-02
def test_every_redis_client_uses_the_two_argument_default_user_url(compose):
    # `default:` and never `redis://:pw@`: an open Redis refuses the
    # one-argument `AUTH <pw>`, so only the two-argument form works both before
    # and after the deploy applies the password.
    carriers = {
        name for name, svc in compose["services"].items() if "REDIS_URL" in (svc.get("environment") or {})
    }
    assert API_COLORS | {"worker_workflow", "worker_jobs", "worker_jobs_docs", "worker_omni", "worker_planner3d", "beat"} <= carriers
    for name in carriers:
        url = compose["services"][name]["environment"]["REDIS_URL"]
        assert url == "redis://default:${REDIS_PASSWORD:?set in .env}@redis:6379/0", (name, url)


# AC-39-04 / AC-39-05
def test_only_redis_clients_and_infra_share_a_network_with_redis(compose):
    services = compose["services"]
    redis_nets = _net_names(services["redis"])
    neighbours = {name for name, svc in services.items() if _net_names(svc) & redis_nets} - {"redis"}
    non_clients = {
        name for name in neighbours if "REDIS_URL" not in (services[name].get("environment") or {})
    }
    assert non_clients == {"db", "pgbackups"}, non_clients
    assert not (neighbours & FRONTENDS), neighbours & FRONTENDS


def test_frontends_reach_the_api_colors_by_the_backend_alias_on_the_web_network(compose):
    services = compose["services"]
    on_web = {name for name, svc in services.items() if WEB in _net_names(svc)}
    assert on_web == FRONTENDS | API_COLORS, on_web
    for name in FRONTENDS:
        assert _net_names(services[name]) == {WEB}, name
    for name in API_COLORS:
        nets = services[name]["networks"]
        assert set(nets) == {NET, WEB}, name
        assert "backend" in nets[WEB]["aliases"], name


def test_web_network_keeps_routes_and_client_addresses(compose):
    nets = compose["networks"]
    assert not nets[WEB].get("internal"), "the frontends need egress and published ports"
    assert nets[NET]["ipam"]["config"][0] == {"subnet": "172.21.0.0/16", "gateway": "172.21.0.1"}
    # Docker takes a dual-homed container's default route from the network that
    # sorts first; the API colors must keep theirs on foundryx_ss_network.
    names = [nets[k].get("name", k) for k in (NET, WEB)]
    assert names == sorted(names), names
    web = ipaddress.ip_network(nets[WEB]["ipam"]["config"][0]["subnet"])
    for key in ("TRUSTED_PROXIES", "FORWARDED_ALLOW_IPS"):
        default = re.search(r":-([^}]*)\}", compose["x-backend-env"][key]).group(1)
        proxies = [ipaddress.ip_network(x.strip(), strict=False) for x in default.split(",")]
        assert any(web.subnet_of(p) for p in proxies if p.version == 4), (key, default)
