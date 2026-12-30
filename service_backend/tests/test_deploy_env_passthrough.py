"""Deploy env passthrough guard (SS-PROJREG-FLAG-PASSTHROUGH).

The backend containers get their environment ONLY from the explicit
``x-backend-env`` allow-list in the repo-root ``docker-compose.yml`` (no
``env_file``), and the server ``.env`` is rendered by ``deploy.yml``. A
Settings field missing from either side can never be set in production:
``AUTOCOUNT_PROJECT_REGISTRATION_ENABLED`` was in neither, so the GitHub
variable had no effect and a hand edit on the server was overwritten by the
next deploy.

Parses the REAL files, like ``test_s11_compose_worker_jobs.py``.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from app.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"
DEPLOY_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "deploy.yml"
DEPLOY_DOC_PATH = REPO_ROOT / "DEPLOY.md"

# Admin switches the owner turns on per environment through a GitHub
# variable. Each must be rendered by deploy.yml AND passed by compose, with
# the same OFF default as app/config.py.
ADMIN_SWITCHES = ("AUTOCOUNT_PROJECT_REGISTRATION_ENABLED", "AUTOCOUNT_SINK_LINE_NOTES")


@pytest.fixture(scope="module")
def backend_env() -> dict:
    with open(COMPOSE_PATH) as f:
        return yaml.safe_load(f)["x-backend-env"]


@pytest.fixture(scope="module")
def rendered_env() -> dict[str, str]:
    text = DEPLOY_WORKFLOW_PATH.read_text()
    block = re.search(r"ENV_CONTENT: \|\n(.*?)\n\s*with:", text, re.S)
    assert block, "deploy.yml no longer has an ENV_CONTENT block to render .env"
    return dict(re.findall(r"^\s+([A-Z][A-Z0-9_]*)=(.*)$", block.group(1), re.M))


def _settings_env_names() -> set[str]:
    return {name.upper() for name in Settings.model_fields}


def test_every_rendered_setting_reaches_the_backend_containers(backend_env, rendered_env):
    """A Settings key deploy.yml writes into .env but compose does not pass
    is a silent no-op in production."""
    missing = sorted((set(rendered_env) & _settings_env_names()) - set(backend_env))
    assert not missing, (
        f"deploy.yml renders {missing} into .env but docker-compose.yml "
        "x-backend-env does not pass them to the containers"
    )


def test_write_timeout_retries_is_settable_in_production(backend_env, rendered_env):
    """The retry count is a setting, not fixed in code (owner, 18 Dec): a GitHub variable must reach it."""
    name = "AUTOCOUNT_WRITE_TIMEOUT_RETRIES"
    default = Settings.model_fields[name.lower()].default
    assert backend_env.get(name) == f"${{{name}:-{default}}}"
    assert rendered_env.get(name) == f"${{{{ vars.{name} || '{default}' }}}}"


@pytest.mark.parametrize("name", ADMIN_SWITCHES)
def test_admin_switch_is_settable_from_a_github_variable(name, backend_env, rendered_env):
    field = name.lower()
    assert field in Settings.model_fields, f"{name} is not a Settings field"
    default = Settings.model_fields[field].default
    assert default is False, f"{name} must default OFF in app/config.py"

    assert backend_env.get(name) == f"${{{name}:-false}}", (
        f"docker-compose.yml x-backend-env must pass {name} with an OFF default"
    )
    assert rendered_env.get(name) == f"${{{{ vars.{name} || 'false' }}}}", (
        f"deploy.yml must render {name} from the GitHub variable, default 'false'"
    )
    assert f"`{name}`" in DEPLOY_DOC_PATH.read_text(), (
        f"DEPLOY.md variables list must mention {name}"
    )


def test_planner3d_worker_token_hash_reaches_the_prod_backend(backend_env, rendered_env):
    """Without it prod worker auth is always 401 (planner3d worker_auth)."""
    name = "PLANNER3D_WORKER_TOKEN_SHA256"
    assert name.lower() in Settings.model_fields
    assert backend_env.get(name) == f"${{{name}:-}}"
    assert rendered_env.get(name) == f"${{{{ secrets.{name} }}}}"
    assert f"`{name}`" in DEPLOY_DOC_PATH.read_text()


def test_the_sql_server_list_is_not_an_environment_variable(backend_env, rendered_env):
    """The list lives in the database (Settings > Integrations of the platform),
    so allowing a server never needs a deploy."""
    name = "AUTOCOUNT_SQL_ALLOWED_HOSTS"
    assert name not in backend_env and name not in rendered_env
    assert name.lower() not in Settings.model_fields
    assert name not in DEPLOY_DOC_PATH.read_text()


def test_the_3d_job_limit_reaches_the_backend(backend_env):
    """SHARED-SERVICE-3 F968: compose dropped it, so the limit stayed 20 whatever the env file said."""
    name = "PLANNER3D_MAX_QUEUED_JOBS"
    default = Settings.model_fields[name.lower()].default
    assert backend_env.get(name) == f"${{{name}:-{default}}}"
