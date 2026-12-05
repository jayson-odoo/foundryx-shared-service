"""PLANNER-3D-PUB-S5 review fix round 1 (B1, B2, B5, B6, B7): tests written red before the fixes."""
from __future__ import annotations

import io
import json

from PIL import Image, PngImagePlugin

from tests.test_planner3d_designs import BASE, _payload, planner, sent  # noqa: F401
from tests.test_planner3d_public import _company, crm, dev_env, prod_env  # noqa: F401
from tests.planner3d_helpers import err_code, job_count, p3, staff, worker_token  # noqa: F401
from tests.test_planner3d_renders_s5 import (  # noqa: F401
    _render_bytes,
    capture_rows,
    captures,
    no_worker,
    render,
    saved,
    scene_png,
    stub_tenant,
    view_parts,
)

from modules.planner3d.services import render_service


# ── B1: files in a fixed order ─────────────────────────────────────────────

def test_b1_present_lists_before_then_render_whatever_the_stored_order(monkeypatch, planner):
    from modules.planner3d.services import gateway_service

    monkeypatch.setattr(
        gateway_service, "result_files",
        lambda db, job: [
            {"role": "render", "url": "https://x/r", "expiresAt": "e"},
            {"role": "before", "url": "https://x/b", "expiresAt": "e"},
        ],
    )

    class Job:
        id = "job_1"
        status = "succeeded"
        view = "hero"
        design_revision = 1
        params_json = {"prompt": "", "productCodes": []}
        design_id = None
        error_code = None
        error_message = None
        tenant_id = "t"

    monkeypatch.setattr(gateway_service, "error_out", lambda job: None)
    out = render_service.present(None, Job())
    assert [f["role"] for f in out["files"]] == ["before", "render"]


# ── B2: captures are ignored when renders are off ──────────────────────────

def test_b2_captures_are_not_checked_or_stored_when_renders_are_off(client, no_worker):
    body, files = captures()
    # Even a capture the checks would refuse is ignored: the design saves as a plain Save.
    files = files + view_parts("side", ["#ff0000"])
    res = client.post(f"{BASE}/designs", data={"payload": json.dumps(body)}, files=files)
    assert res.status_code == 201, res.text
    assert capture_rows(no_worker) == []


def test_b2_save_again_ignores_captures_when_renders_are_off(client, no_worker):
    first = client.post(f"{BASE}/designs", json=_payload())
    assert first.status_code == 201, first.text
    design = first.json()
    body, files = captures()
    res = client.put(
        f"{BASE}/designs/{design['designId']}",
        data={"payload": json.dumps(body)},
        files=files,
        headers={"X-Planner3d-Edit-Token": design["editToken"]},
    )
    assert res.status_code == 200, res.text
    assert capture_rows(no_worker) == []


# ── B5: a capture blob gone between check and copy ─────────────────────────

def test_b5_capture_blob_gone_is_422_view_not_saved_and_no_job(client, planner, monkeypatch):
    from modules.planner3d.services import capture_service

    design = saved(client)

    def gone(db, row):
        raise FileNotFoundError(row.storage_key)

    monkeypatch.setattr(capture_service, "fetch", gone)
    res = render(client, design)
    assert res.status_code == 422, res.text
    assert err_code(res) == "view_not_saved"
    assert job_count(planner) == 0


# ── B6: the before picture is re-encoded ───────────────────────────────────

def _png_with_text() -> bytes:
    img = Image.open(io.BytesIO(scene_png()))
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "customer text that must never reach the CRM")
    buf = io.BytesIO()
    img.save(buf, "PNG", pnginfo=info)
    return buf.getvalue() + b"trailing bytes"


def test_b6_before_is_reencoded_without_text_chunks(client, stub_tenant):
    body, files = captures()
    scene = _png_with_text()
    files = [(n, (fn, scene if n.endswith(":scene") else data, mime)) for n, (fn, data, mime) in files]
    res = client.post(f"{BASE}/designs", data={"payload": json.dumps(body)}, files=files)
    assert res.status_code == 201, res.text
    out = render(client, res.json()).json()
    assert out["status"] == "succeeded", out
    before = _render_bytes(client, out, "before")
    assert b"tEXt" not in before and b"customer text" not in before
    assert not before.endswith(b"trailing bytes")
    a = Image.open(io.BytesIO(before)).convert("RGB")
    b = Image.open(io.BytesIO(scene_png())).convert("RGB")
    assert a.size == b.size and a.tobytes() == b.tobytes()


# ── B7: settings say whether a worker is configured ────────────────────────

def test_b7_settings_carry_worker_configured(client, staff, p3, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "planner3d_worker_token_sha256", "", raising=False)
    assert client.get("/planner3d/settings", headers=staff).json()["workerConfigured"] is False
    monkeypatch.setattr(settings, "planner3d_worker_token_sha256", "a" * 64, raising=False)
    assert client.get("/planner3d/settings", headers=staff).json()["workerConfigured"] is True
