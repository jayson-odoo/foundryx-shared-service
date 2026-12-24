"""One real AI room picture on a crew test copy (lane DESIGNER-3D-AI-RENDER).

    python -m scripts.planner3d_picture_handtest check-model          # free
    python -m scripts.planner3d_picture_handtest one-picture --pay    # one paid Google call

Runs the real studio routes and the real job inside this process, with the sample 3D view of the hand test, because
the designer's own panel is built elsewhere. Saves the 3D view, Google's own answer and the finished picture.
Refuses any database but the crew's test Postgres. The key is read from the Gemini connection chosen in 3D Planner
settings and is never printed. ``--again`` is needed after the first paid call; five calls per database is the end.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import List, Optional

import app.main as host  # first: loads the modules and their job handlers
from app.config import settings
from app.database import SessionLocal
from app.integrations.base import ImageResult, LLMError
from app.integrations.gemini_provider import GeminiProvider
from app.models import Tenant
from modules.planner3d.models import ENGINE_GEMINI, P3Company, P3Job
from modules.planner3d.services import key_service, paste_back, picture_service, settings_service
from scripts.crew_test_guard import CrewTestRefused, assert_crew_test_url

VIEW = Path(__file__).resolve().parents[2] / "documentation/plans/planner3d-studio/s7-handtest-view"
STUDIO = "/planner3d/studio/v1"
MAX_CALLS = 5


class Stop(Exception):
    """A plain reason to stop before (or instead of) a picture."""


def _tenant_id(db) -> str:
    row = db.query(Tenant).filter(Tenant.slug == "default").first()
    if row is None:
        raise Stop("This database has no default workspace.")
    return row.id


def _check_model(key: str) -> None:
    try:
        names = [m.id for m in GeminiProvider().models({}, {"apiKey": key})]
    except LLMError as exc:
        raise Stop(f"The model list could not be read: {str(exc).replace(key, '[key]')}") from None
    if picture_service.MODEL not in names:
        close = [n for n in names if "image" in n or "banana" in n]
        raise Stop(f"{picture_service.MODEL} is NOT on the list. Picture models on it: {', '.join(close) or 'none'}")
    print(f"{picture_service.MODEL} is on the model list. Nothing was paid.")


class _Watched(GeminiProvider):
    """Keeps Google's own answer and its error for the person running this test."""

    answer: Optional[bytes] = None
    problem: Optional[str] = None

    def generate_image(self, credentials, **kwargs) -> ImageResult:
        try:
            out = super().generate_image(credentials, **kwargs)
        except LLMError as exc:
            _Watched.problem = str(exc)  # our own text, never the vendor's
            raise
        _Watched.answer = out.data
        return out


def _ok(res, status: int, what: str):
    if res.status_code != status:
        raise Stop(f"{what}: {res.status_code} {res.text[:200]}")
    return res


def _one_picture(db, tenant_id: str, style: str, again: bool, out_dir: Path) -> None:
    from fastapi.testclient import TestClient

    made = db.query(P3Job).filter(P3Job.engine == ENGINE_GEMINI, P3Job.cost_usd.isnot(None)).count()
    if made >= MAX_CALLS:
        raise Stop(f"{made} paid calls were already made on this copy. Ask the owner before more.")
    if made and not again:
        raise Stop(f"{made} paid call(s) were already made on this copy. Look at the result first, then add --again.")

    try:  # everything that can fail on this machine fails before the paid call
        scene, mask = (VIEW / "scene.png").read_bytes(), (VIEW / "mask.png").read_bytes()
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "3d-view.png").write_bytes(scene)
    except OSError as exc:
        raise Stop(f"The sample view or the output folder cannot be used: {exc}") from None

    company = db.query(P3Company).filter(P3Company.tenant_id == tenant_id, P3Company.active.is_(True)).first()
    if company is None:
        company = P3Company(tenant_id=tenant_id, code="PICTEST", code_lookup="pictest", display_name="Picture test")
        db.add(company)
        db.commit()
    code = company.code
    row, gateway_key = key_service.issue(db, tenant_id, name="Picture hand test", created_by=None)
    db.commit()
    key_id = row.id

    client = TestClient(host.app)
    _Watched.answer = _Watched.problem = None
    eager, provider = settings.celery_task_always_eager, picture_service.GeminiProvider
    settings.celery_task_always_eager, picture_service.GeminiProvider = True, _Watched
    try:
        ticket = _ok(client.post(
            "/api/v1/planner3d/studio/tickets", headers={"Authorization": f"Bearer {gateway_key}"},
            json={"company": code, "user": {"id": "picture-hand-test", "name": "Crew tester", "role": "DESIGNER"}},
        ), 201, "Ticket").json()["ticket"]
        token = _ok(client.post(f"{STUDIO}/sorento/launch", json={"ticket": ticket}), 200, "Sign-in").json()["access_token"]
        auth = {"Authorization": f"Bearer {token}"}
        design = _ok(client.post(f"{STUDIO}/studio/designs", json={"name": "Picture hand test"}, headers=auth), 201, "Design").json()
        url = f"{STUDIO}/studio/designs/{design['id']}/renders"
        started = _ok(client.post(
            url, headers=auth, data={"payload": json.dumps({"style": style})},
            files={"scene": ("scene.png", scene, "image/png"), "mask": ("mask.png", mask, "image/png")},
        ), 202, "Start").json()
        done = _ok(client.get(f"{url}/{started['id']}", headers=auth), 200, "Read").json()
        picture = client.get(done["url"][done["url"].index("/planner3d/files/"):]).content if done["url"] else None
    finally:
        settings.celery_task_always_eager, picture_service.GeminiProvider = eager, provider
        key_service.revoke(db, tenant_id, key_id)
        db.commit()

    db.expire_all()
    job = db.query(P3Job).filter(P3Job.id == started["id"], P3Job.tenant_id == tenant_id).one()
    print(f"Status: {done['status']}. Cost row: US$ {job.cost_usd or 0:.4f}. Usage: {json.dumps(job.usage_json)}")
    if _Watched.answer:
        (out_dir / "google-answer.png").write_bytes(_Watched.answer)
    if picture is None:
        raise Stop(f"No picture. {_Watched.problem or 'The answer could not be used.'} Do not run it again before crew looks.")
    (out_dir / "picture.png").write_bytes(picture)
    same = paste_back.product_diff(scene, picture, mask)["changed_pixels"] == 0
    print(f"Products unchanged: {'yes' if same else 'NO'}. Files: {out_dir}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="planner3d_picture_handtest")
    parser.add_argument("step", choices=["check-model", "one-picture"])
    parser.add_argument("--pay", action="store_true", help="really make one paid call")
    parser.add_argument("--again", action="store_true", help="after an earlier paid call was looked at")
    parser.add_argument("--style", default=picture_service.DEFAULT_STYLE, choices=[s for s, _ in picture_service.STYLES])
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        assert_crew_test_url(settings.database_url)
    except CrewTestRefused as exc:
        print(f"Refused: {exc}")
        return 1
    db = SessionLocal()
    try:
        tenant_id = _tenant_id(db)
        key = settings_service.pictures_key(db, tenant_id)
        if key is None:
            raise Stop("AI room pictures are off. In 3D Planner settings turn on Designer for sales staff, choose the "
                       "Gemini connection and turn on AI room pictures.")
        _check_model(key)
        if args.step == "one-picture":
            if not args.pay:
                raise Stop("This makes one paid call. Add --pay to do it.")
            _one_picture(db, tenant_id, args.style, args.again, args.out or Path(tempfile.mkdtemp(prefix="room-picture-")))
    except Stop as exc:
        print(f"Stopped: {exc}")
        return 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
