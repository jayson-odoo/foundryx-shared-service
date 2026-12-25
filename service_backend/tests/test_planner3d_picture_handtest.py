"""The one-picture hand test script (lane DESIGNER-3D-AI-RENDER): it may only ever pay when told to, once, on a crew
test copy, and only after the free model list names the model."""
from __future__ import annotations

import pytest

from app.integrations.base import LLMError, ModelOption
from app.integrations.gemini_provider import GeminiProvider
from tests.planner3d_helpers import p3, worker_token  # noqa: F401
from tests.test_planner3d_studio_adapter import world  # noqa: F401
from tests.test_planner3d_studio_pictures import KEY, _gemini, _jobs, _set, google  # noqa: F401

from modules.planner3d.models import P3ApiKey
from modules.planner3d.services import picture_service
from scripts import planner3d_picture_handtest as script


@pytest.fixture
def ready(world, client, monkeypatch, tmp_path):
    _set(world, studio_pictures_enabled=True, gemini_connection_id=_gemini(world))
    state = {"models": [picture_service.MODEL, "other"], "error": None}

    def models(self, config, credentials):
        if state["error"]:
            raise state["error"]
        return [ModelOption(id=m, label=m) for m in state["models"]]

    monkeypatch.setattr(GeminiProvider, "models", models)
    monkeypatch.setattr(script, "SessionLocal", world)
    monkeypatch.setattr(script, "assert_crew_test_url", lambda url: None)
    state["out"], state["sf"] = tmp_path, world
    return state


def _run(state, *args):
    return script.main([*args, "--out", str(state["out"])])


def test_the_model_check_is_free(ready, google, capsys):
    assert _run(ready, "check-model") == 0
    assert picture_service.MODEL in capsys.readouterr().out
    assert google["calls"] == [] and _jobs(ready["sf"]) == []


def test_one_picture_goes_through_the_real_routes(ready, google, capsys):
    assert _run(ready, "one-picture", "--pay") == 0
    out = capsys.readouterr().out
    assert len(google["calls"]) == 1 and KEY not in out
    assert "Products unchanged: yes" in out
    assert {p.name for p in ready["out"].iterdir()} == {"3d-view.png", "picture.png", "google-answer.png"}
    assert [j.status for j in _jobs(ready["sf"])] == ["succeeded"]


@pytest.mark.parametrize("case", ["no_pay", "model_missing", "list_fails", "switch_off"])
def test_nothing_is_paid(ready, google, capsys, case):
    args = ["one-picture", "--pay"]
    if case == "no_pay":
        args = ["one-picture"]
    elif case == "model_missing":
        ready["models"] = ["something-image-1"]
    elif case == "list_fails":
        ready["error"] = LLMError(f"HTTP 402 for {KEY}")
    else:
        _set(ready["sf"], studio_pictures_enabled=False)
    assert _run(ready, *args) == 1
    shown = capsys.readouterr()
    assert google["calls"] == [] and _jobs(ready["sf"]) == [] and KEY not in shown.out + shown.err
    assert case != "model_missing" or "something-image-1" in shown.out


def test_a_second_picture_needs_again_and_never_more_than_five(ready, google):
    _set(ready["sf"], public_renders_per_design=50, public_daily_renders=50)
    google["status"] = 402
    assert _run(ready, "one-picture", "--pay") == 1  # no credit: said plainly, no picture
    assert _run(ready, "one-picture", "--pay") == 1
    assert len(google["calls"]) == 1
    for _ in range(6):
        _run(ready, "one-picture", "--pay", "--again")
    assert len(google["calls"]) == 5


@pytest.mark.parametrize("status", [200, 402])
def test_it_leaves_no_open_key_and_no_patch_behind(ready, google, status):
    google["status"] = status
    before = (picture_service.GeminiProvider, script.settings.celery_task_always_eager)
    _run(ready, "one-picture", "--pay")
    assert (picture_service.GeminiProvider, script.settings.celery_task_always_eager) == before
    db = ready["sf"]()
    keys = db.query(P3ApiKey).filter(P3ApiKey.name == "Picture hand test").all()
    db.close()
    assert len(keys) == 1 and keys[0].revoked_at is not None


@pytest.mark.parametrize("case", ["folder", "view"])
def test_a_missing_folder_or_view_stops_before_paying(ready, google, monkeypatch, tmp_path, case):
    if case == "folder":
        (tmp_path / "file").write_text("x")
        ready["out"] = tmp_path / "file" / "out"
    else:
        monkeypatch.setattr(script, "VIEW", tmp_path / "nowhere")
    assert _run(ready, "one-picture", "--pay") == 1
    db = ready["sf"]()
    assert google["calls"] == [] and db.query(P3ApiKey).filter(P3ApiKey.name == "Picture hand test").count() == 0
    db.close()


def test_no_credit_is_said_plainly(ready, google, capsys):
    google["status"] = 402
    _run(ready, "one-picture", "--pay")
    assert "HTTP 402" in capsys.readouterr().out


def test_it_refuses_any_database_but_the_crews(ready, google, monkeypatch):
    from scripts.crew_test_guard import assert_crew_test_url

    monkeypatch.setattr(script, "assert_crew_test_url", assert_crew_test_url)
    monkeypatch.setattr(script.settings, "database_url", "postgresql://u:p@db.example.com:5432/live")
    assert _run(ready, "one-picture", "--pay") == 1
    assert google["calls"] == []
