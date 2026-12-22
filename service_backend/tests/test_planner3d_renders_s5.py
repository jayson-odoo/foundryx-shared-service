"""PLANNER-3D-PUB-S5 red tests: captures at Save, the public render routes, the stub engine,
the render settings and the ``render.ready`` event.

UAC: documentation/plans/planner3d-public/s5-render-after-save-acceptance-criteria.md
(S5-AC-01..06, 10..17, 20..24). Contract: documentation/planner3d/module-contract.md 3.4, 5.6,
6.3, 7.3.
"""
from __future__ import annotations

import hashlib
import io
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import pytest
from PIL import Image, ImageDraw

from app.config import settings
from tests.conftest import DEFAULT_TENANT_ID
from tests.planner3d_helpers import (  # noqa: F401
    TENANT_B,
    err_code,
    finish,
    job_count,
    jpeg_bytes,
    login,
    p3,
    pull_claim,
    staff,
    submit_render,
    worker_token,
)
from tests.test_planner3d_designs import BASE, CODE, _payload, _receiver, planner, sent  # noqa: F401
from tests.test_planner3d_public import _company, crm, dev_env, prod_env  # noqa: F401

from modules.planner3d.models import P3Design, P3Job, P3JobFile, P3Settings

TOKEN_HEADER = "X-Planner3d-Edit-Token"
W, H = 64, 48
RENDER_KEYS = {"jobId", "status", "view", "revision", "prompt", "files", "products", "error"}


# ── images ──────────────────────────────────────────────────────────────────

def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _rgb(hex_colour: str):
    h = hex_colour.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def scene_png(w: int = W, h: int = H) -> bytes:
    img = Image.new("RGB", (w, h))
    img.putdata([((x * 4) % 256, (y * 5) % 256, 90) for y in range(h) for x in range(w)])
    return _png(img)


def depth_png(w: int = W, h: int = H) -> bytes:
    return _png(Image.new("RGB", (w, h), (128, 128, 128)))


def _box(k: int, w: int, h: int):
    x0 = k * w // 4
    return (x0, 0, x0 + max(w // 8, 1) - 1, h - 1)


def mask_png(colours, w: int = W, h: int = H, stray=None) -> bytes:
    """Black mask, one flat rectangle per colour (no anti-aliasing). The right quarter is
    always background. ``stray``: (x, y, rgb) of one extra pixel."""
    img = Image.new("RGB", (w, h), (0, 0, 0))
    draw = ImageDraw.Draw(img)
    for k, colour in enumerate(colours):
        draw.rectangle(_box(k, w, h), fill=_rgb(colour))
    if stray is not None:
        x, y, rgb = stray
        img.putpixel((x, y), rgb)
    return _png(img)


def view_parts(view: str, colours, w: int = W, h: int = H, **over):
    parts = {
        "scene": scene_png(w, h),
        "depth": depth_png(w, h),
        "mask": mask_png(colours, w, h),
    }
    parts.update(over)
    return [
        (f"capture:{view}:{role}", (f"{role}.png", data, "image/png"))
        for role, data in parts.items()
        if data is not None
    ]


def captures(views=None, **payload_over):
    """(payload, files) for a valid captured Save. ``views``: {view: {lineId: colour}}."""
    views = views or {"hero": {"i1": "#ff0000"}}
    body = _payload(**payload_over)
    body["views"] = [{"name": name, "maskColours": colours} for name, colours in views.items()]
    files = []
    for name, colours in views.items():
        files += view_parts(name, list(colours.values()))
    return body, files


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ── requests ────────────────────────────────────────────────────────────────

def msave(client, body=None, files=None):
    if body is None and files is None:
        body, files = captures()
    return client.post(f"{BASE}/designs", data={"payload": json.dumps(body)}, files=files or [])


def saved(client, **kw):
    res = msave(client, *captures(**kw)) if kw else msave(client)
    assert res.status_code == 201, res.text
    return res.json()


def render(client, design, body=None, token=None, base=BASE):
    body = {"view": "hero", "prompt": "warmer lighting"} if body is None else body
    tok = design["editToken"] if token is None else token
    headers = {TOKEN_HEADER: tok} if tok else {}
    return client.post(f"{base}/designs/{design['designId']}/renders", json=body, headers=headers)


def get_render(client, design, job_id, token=None):
    tok = design["editToken"] if token is None else token
    return client.get(f"{BASE}/designs/{design['designId']}/renders/{job_id}", headers={TOKEN_HEADER: tok})


def fields(res):
    return res.json()["error"]["details"]["fields"]


def fetch(client, url: str) -> bytes:
    u = urlparse(url)
    res = client.get(f"{u.path}?{u.query}")
    assert res.status_code == 200, res.text
    return res.content


# ── DB helpers ──────────────────────────────────────────────────────────────

def _capture_model():
    from modules.planner3d.models import P3DesignCapture  # noqa: WPS433 - new in S5

    return P3DesignCapture


def capture_rows(sf, design_id=None):
    model = _capture_model()
    db = sf()
    try:
        q = db.query(model)
        if design_id:
            q = q.filter(model.design_id == design_id)
        rows = q.all()
        for r in rows:
            db.expunge(r)
        return rows
    finally:
        db.close()


def designs(sf):
    db = sf()
    try:
        return db.query(P3Design).all()
    finally:
        db.close()


def job_row(sf, job_id):
    db = sf()
    try:
        row = db.get(P3Job, job_id)
        db.expunge(row)
        return row
    finally:
        db.close()


def set_settings(sf, **values):
    db = sf()
    try:
        row = db.query(P3Settings).filter(P3Settings.tenant_id == DEFAULT_TENANT_ID).first()
        if row is None:
            row = P3Settings(tenant_id=DEFAULT_TENANT_ID)
            db.add(row)
        for key, value in values.items():
            setattr(row, key, value)
        db.commit()
    finally:
        db.close()


@pytest.fixture
def no_worker(planner, monkeypatch):
    """No pull worker configured (contract 6.1): PLANNER3D_WORKER_TOKEN_SHA256 unset."""
    monkeypatch.setattr(settings, "planner3d_worker_token_sha256", "", raising=False)
    return planner


@pytest.fixture
def stub_tenant(no_worker):
    """No worker + the staff-only test-tenant switch on: Render runs on the stub."""
    set_settings(no_worker, stub_renders_on_public_page=True)
    return no_worker


# ════════════════════════════════════════════════════════════════════════════
# A. Captures at Save
# ════════════════════════════════════════════════════════════════════════════

def test_s5_ac01_multipart_save_stores_one_capture_row_per_part(client, planner):
    body, files = captures()
    res = msave(client, body, files)
    assert res.status_code == 201, res.text
    design_id = res.json()["designId"]
    assert res.json()["revision"] == 1
    rows = capture_rows(planner, design_id)
    assert sorted((r.view, r.role) for r in rows) == [("hero", "depth"), ("hero", "mask"), ("hero", "scene")]
    sent_bytes = {name.split(":")[2]: data for name, (_, data, _) in files}
    for r in rows:
        assert r.tenant_id == DEFAULT_TENANT_ID and r.revision == 1
        assert r.mime == "image/png"
        assert r.size == len(sent_bytes[r.role]) and r.sha256 == _sha(sent_bytes[r.role])
        assert (r.width, r.height) == (W, H)
        assert r.storage_key
    mask = next(r for r in rows if r.role == "mask")
    assert mask.mask_colours_json == {"i1": "#ff0000"}


def test_s5_ac01_three_views_store_nine_rows(client, planner):
    views = {"hero": {"i1": "#ff0000"}, "top": {"i1": "#ff0000"}, "current": {"i1": "#ff0000"}}
    first = saved(client, views=views)
    rows = capture_rows(planner, first["designId"])
    assert len(rows) == 9
    assert {r.view for r in rows} == {"hero", "top", "current"}


def test_s5_ac01_plain_json_save_still_works_and_stores_no_capture(client, planner):
    res = client.post(f"{BASE}/designs", json=_payload())
    assert res.status_code == 201, res.text
    assert capture_rows(planner) == []


def _case_bad_view_name():
    body, files = captures()
    body["views"].append({"name": "side", "maskColours": {"i1": "#ff0000"}})
    return body, files + view_parts("side", ["#ff0000"])


def _case_missing_part():
    body, _ = captures()
    return body, view_parts("hero", ["#ff0000"], depth=None)


def _case_two_missing_parts():
    body, _ = captures()
    return body, view_parts("hero", ["#ff0000"], depth=None, mask=None)


def _case_no_hero():
    return captures(views={"top": {"i1": "#ff0000"}})


def _case_files_not_in_views():
    body, files = captures()
    body["views"] = []
    return body, files


def _case_view_without_files():
    body, files = captures()
    body["views"].append({"name": "top", "maskColours": {"i1": "#ff0000"}})
    return body, files


def _case_not_png():
    body, _ = captures()
    return body, view_parts("hero", ["#ff0000"], scene=jpeg_bytes())


def _case_part_over_5mb():
    body, _ = captures()
    big = scene_png() + b"\0" * (5 * 1024 * 1024 + 100)
    return body, view_parts("hero", ["#ff0000"], scene=big)


def _case_sizes_differ():
    body, _ = captures()
    return body, view_parts("hero", ["#ff0000"], depth=depth_png(32, 24))


def _case_long_side_over_1536():
    body, _ = captures()
    return body, view_parts("hero", ["#ff0000"], w=1537, h=4)


def _case_colour_key_not_a_line():
    body, files = captures()
    body["views"][0]["maskColours"] = {"zz": "#ff0000"}
    return body, files


def _case_colour_not_hex():
    body, files = captures()
    body["views"][0]["maskColours"] = {"i1": "red"}
    return body, files


def _case_colour_short_hex():
    body, files = captures()
    body["views"][0]["maskColours"] = {"i1": "#f00"}
    return body, files


def _case_colour_red_zero():
    body, _ = captures()
    body["views"][0]["maskColours"] = {"i1": "#00ff00"}
    return body, view_parts("hero", ["#00ff00"])


def _case_colour_repeats():
    lines = [
        {"lineId": "i1", "productCode": "SMP-VAN-80", "quantity": 1, "zone": None},
        {"lineId": "i2", "productCode": "SMP-VAN-60", "quantity": 1, "zone": None},
    ]
    body, _ = captures(lines=lines)
    body["views"][0]["maskColours"] = {"i1": "#ff0000", "i2": "#ff0000"}
    return body, view_parts("hero", ["#ff0000"])


def _case_stray_mask_colour():
    body, _ = captures()
    mask = mask_png(["#ff0000"], stray=(W - 1, H - 1, (0, 200, 0)))
    return body, view_parts("hero", ["#ff0000"], mask=mask)


def _case_colour_without_pixels():
    body, _ = captures()
    return body, view_parts("hero", [], mask=mask_png([]))


def _case_unknown_part_name():
    body, files = captures()
    return body, files + [("capture:hero:normal", ("normal.png", depth_png(), "image/png"))]


def _case_other_file_part():
    body, files = captures()
    return body, files + [("photo", ("photo.png", depth_png(), "image/png"))]


@pytest.mark.parametrize(
    "case",
    [
        _case_bad_view_name,
        _case_missing_part,
        _case_two_missing_parts,
        _case_no_hero,
        _case_files_not_in_views,
        _case_view_without_files,
        _case_not_png,
        _case_part_over_5mb,
        _case_sizes_differ,
        _case_long_side_over_1536,
        _case_colour_key_not_a_line,
        _case_colour_not_hex,
        _case_colour_short_hex,
        _case_colour_red_zero,
        _case_colour_repeats,
        _case_stray_mask_colour,
        _case_colour_without_pixels,
        _case_unknown_part_name,
        _case_other_file_part,
    ],
    ids=lambda f: f.__name__[len("_case_"):],
)
def test_s5_ac02_bad_captures_are_422_captures_and_store_nothing(client, planner, case):
    body, files = case()
    res = msave(client, body, files)
    assert res.status_code == 422, res.text
    assert err_code(res) == "invalid_design"
    assert "captures" in fields(res)
    assert designs(planner) == []
    assert capture_rows(planner) == []


def test_s5_ac03_multipart_over_46mb_is_413(client, planner):
    body, _ = captures()
    big = scene_png() + b"\0" * (47 * 1024 * 1024)
    res = msave(client, body, [("capture:hero:scene", ("scene.png", big, "image/png"))])
    assert res.status_code == 413, res.text
    assert err_code(res) == "body_too_large"
    assert designs(planner) == []
    assert capture_rows(planner) == []


def test_s5_ac04_save_again_replaces_the_captures(client, planner):
    first = saved(client)
    old_keys = {r.storage_key for r in capture_rows(planner, first["designId"])}
    body, _ = captures()
    files = view_parts("hero", ["#ff0000"], scene=scene_png(), depth=_png(Image.new("RGB", (W, H), (60, 60, 60))))
    res = client.put(
        f"{BASE}/designs/{first['designId']}",
        data={"payload": json.dumps(body)},
        files=files,
        headers={TOKEN_HEADER: first["editToken"]},
    )
    assert res.status_code == 200, res.text
    assert res.json()["revision"] == 2
    rows = capture_rows(planner, first["designId"])
    assert len(rows) == 3
    assert {r.revision for r in rows} == {2}
    assert not ({r.storage_key for r in rows} & old_keys)


def test_s5_ac05_honeypot_stores_no_capture(client, planner):
    body, files = captures(_hp_company="bot")
    res = msave(client, body, files)
    assert res.status_code == 201, res.text
    assert designs(planner) == []
    assert capture_rows(planner) == []


def test_s5_ac06_capture_storage_key_is_registered(planner):
    from app.storage_migration.core_locations import ensure_all_storage_locations
    from app.storage_migration.registry import registered_scalar_columns

    ensure_all_storage_locations()
    assert ("p3_design_capture", "storage_key") in registered_scalar_columns()


# ════════════════════════════════════════════════════════════════════════════
# B. Public render routes (worker configured unless a test says otherwise)
# ════════════════════════════════════════════════════════════════════════════

def test_s5_ac10_render_answers_202_with_the_render_object(client, planner):
    design = saved(client)
    res = render(client, design)
    assert res.status_code == 202, res.text
    body = res.json()
    assert set(body) == RENDER_KEYS
    assert isinstance(body["jobId"], str) and body["jobId"]
    assert body["view"] == "hero" and body["revision"] == 1 and body["prompt"] == "warmer lighting"
    assert body["status"] == "queued"
    assert body["files"] == [] and body["products"] == [] and body["error"] is None


def test_s5_ac10_prompt_is_optional(client, planner):
    design = saved(client)
    res = render(client, design, body={"view": "hero"})
    assert res.status_code == 202, res.text
    assert res.json()["view"] == "hero"


def test_s5_ac10_render_uses_the_current_revision(client, planner):
    design = saved(client)
    body, files = captures()
    res = client.put(
        f"{BASE}/designs/{design['designId']}", data={"payload": json.dumps(body)}, files=files,
        headers={TOKEN_HEADER: design["editToken"]},
    )
    assert res.status_code == 200, res.text
    res = render(client, design)
    assert res.status_code == 202, res.text
    assert res.json()["revision"] == 2


@pytest.mark.parametrize("case", ["no_token", "wrong_token", "unknown_design", "other_company", "other_tenant"])
def test_s5_ac11_bad_token_or_design_is_the_same_404(client, planner, case):
    design = saved(client)
    expected = client.get(f"{BASE}/designs/dsn_nope").json()
    base = BASE
    token = None
    if case == "no_token":
        token = ""
    elif case == "wrong_token":
        token = "wrong-token-0000000000000"
    elif case == "unknown_design":
        design = {**design, "designId": "dsn_nope"}
    elif case == "other_company":
        _company(planner, code="Other-Co", name="Other")
        base = "/public/planner3d/Other-Co"
    elif case == "other_tenant":
        db = planner()
        try:
            db.query(P3Design).first().tenant_id = TENANT_B
            db.commit()
        finally:
            db.close()
    res = render(client, design, token=token, base=base)
    assert res.status_code == 404, res.text
    assert err_code(res) == "not_found"
    assert res.json() == expected
    assert job_count(planner) == 0


def test_s5_ac12_renders_unavailable_without_worker_or_stub_switch(client, no_worker):
    design = saved(client)
    res = render(client, design)
    assert res.status_code == 409, res.text
    assert err_code(res) == "renders_unavailable"
    assert job_count(no_worker) == 0


@pytest.mark.parametrize(
    "body, field",
    [
        ({"view": "hero", "prompt": "x", "engine": "paid"}, "body"),
        ({"view": "hero", "stubOutcome": "failed"}, "body"),
        ({"view": "hero", "seed": 1}, "body"),
        ({"view": "side", "prompt": "x"}, "view"),
        ({"prompt": "x"}, "view"),
        ({"view": "hero", "prompt": 5}, "prompt"),
        ({"view": "hero", "prompt": "x" * 301}, "prompt"),
    ],
)
def test_s5_ac13_bad_render_body_is_422_invalid_render(client, planner, body, field):
    design = saved(client)
    res = render(client, design, body=body)
    assert res.status_code == 422, res.text
    assert err_code(res) == "invalid_render"
    assert field in fields(res)
    assert job_count(planner) == 0


def test_s5_ac13_prompt_of_300_characters_is_accepted(client, planner):
    design = saved(client)
    assert render(client, design, body={"view": "hero", "prompt": "x" * 300}).status_code == 202


def test_s5_ac13_view_not_captured_is_view_not_saved(client, planner):
    design = saved(client)  # hero only
    res = render(client, design, body={"view": "top", "prompt": "x"})
    assert res.status_code == 422, res.text
    assert err_code(res) == "view_not_saved"
    assert job_count(planner) == 0


def test_s5_ac13_json_saved_design_has_no_view_to_render(client, planner):
    design = client.post(f"{BASE}/designs", json=_payload()).json()
    res = render(client, design)
    assert res.status_code == 422, res.text
    assert err_code(res) == "view_not_saved"


def test_s5_ac14_five_render_requests_per_ip_counted_before_the_token(client, planner):
    design = saved(client)
    codes = [render(client, design, token="wrong-token-0000000000000").status_code for _ in range(5)]
    assert codes == [404] * 5
    res = render(client, design)
    assert res.status_code == 429, res.text
    assert err_code(res) == "rate_limited"
    assert job_count(planner) == 0


def test_s5_ac14_render_bucket_is_its_own_scope(client, planner):
    design = saved(client)
    for _ in range(5):
        render(client, design, token="wrong-token-0000000000000")
    assert render(client, design).status_code == 429
    assert msave(client).status_code == 201  # Save keeps its own bucket
    assert client.get(f"{BASE}/config").status_code == 200


def test_s5_ac14_three_renders_per_design_by_default(client, planner):
    design = saved(client)
    codes = [render(client, design).status_code for _ in range(4)]
    assert codes == [202, 202, 202, 429]
    assert job_count(planner) == 3


def test_s5_ac14_renders_per_design_follows_the_setting(client, planner):
    set_settings(planner, public_renders_per_design=1)
    design = saved(client)
    assert render(client, design).status_code == 202
    res = render(client, design)
    assert res.status_code == 429 and err_code(res) == "rate_limited"


def test_s5_ac14_daily_renders_per_tenant(client, planner):
    set_settings(planner, public_daily_renders=1)
    a, b = saved(client), saved(client)
    assert render(client, a).status_code == 202
    res = render(client, b)
    assert res.status_code == 429 and err_code(res) == "rate_limited"
    assert job_count(planner) == 1


def test_s5_ac14_yesterdays_renders_do_not_count(client, planner):
    set_settings(planner, public_daily_renders=1)
    a, b = saved(client), saved(client)
    job_id = render(client, a).json()["jobId"]
    db = planner()
    try:
        db.get(P3Job, job_id).created_at = datetime.now(timezone.utc) - timedelta(days=2)
        db.commit()
    finally:
        db.close()
    assert render(client, b).status_code == 202


def test_s5_ac15_job_is_a_render_linked_to_the_design(client, planner):
    design = saved(client)
    job_id = render(client, design).json()["jobId"]
    job = job_row(planner, job_id)
    assert job.kind == "render" and job.tenant_id == DEFAULT_TENANT_ID
    assert job.design_id == design["designId"] and job.design_revision == 1 and job.view == "hero"
    assert job.engine != "paid"


def test_s5_ac15_inputs_are_copies_of_the_view_captures(client, planner):
    views = {"hero": {"i1": "#ff0000"}, "top": {"i1": "#ff0000"}}
    body, _ = captures(views=views)
    # make top differ from hero so the right view's captures are checked
    top_scene = _png(Image.new("RGB", (W, H), (10, 200, 10)))
    files = view_parts("hero", ["#ff0000"]) + view_parts("top", ["#ff0000"], scene=top_scene)
    res = msave(client, body, files)
    assert res.status_code == 201, res.text
    design = res.json()
    job_id = render(client, design, body={"view": "top", "prompt": "x"}).json()["jobId"]
    caps = {r.role: r for r in capture_rows(planner, design["designId"]) if r.view == "top"}
    db = planner()
    try:
        ins = db.query(P3JobFile).filter(P3JobFile.job_id == job_id, P3JobFile.direction == "in").all()
        got = {f.name: (f.sha256, f.storage_key) for f in ins}
    finally:
        db.close()
    assert set(got) == {"scene.png", "mask.png", "depth.png"}
    for role in ("scene", "mask", "depth"):
        sha, key = got[f"{role}.png"]
        assert sha == caps[role].sha256
        assert key != caps[role].storage_key  # a copy, not the capture itself


def test_s5_ac16_get_answers_the_render_object(client, planner):
    design = saved(client)
    posted = render(client, design).json()
    res = get_render(client, design, posted["jobId"])
    assert res.status_code == 200, res.text
    assert set(res.json()) == RENDER_KEYS
    assert res.json()["jobId"] == posted["jobId"] and res.json()["view"] == "hero"


def test_s5_ac16_job_of_another_design_or_wrong_token_is_404(client, planner):
    a, b = saved(client), saved(client)
    job_id = render(client, a).json()["jobId"]
    res = get_render(client, b, job_id)
    assert res.status_code == 404 and err_code(res) == "not_found"
    res = get_render(client, a, job_id, token="wrong-token-0000000000000")
    assert res.status_code == 404 and err_code(res) == "not_found"


def test_s5_ac16_staff_job_id_is_404(client, planner, staff):
    design = saved(client)
    staff_job = submit_render(client, staff).json()["id"]
    res = get_render(client, design, staff_job)
    assert res.status_code == 404 and err_code(res) == "not_found"


def test_s5_ac17_running_job_has_no_files_or_products(client, planner):
    design = saved(client)
    job_id = render(client, design).json()["jobId"]
    got = pull_claim(client, ["render"])
    assert got.status_code == 200 and got.json()["jobId"] == job_id, got.text
    body = get_render(client, design, job_id).json()
    assert body["status"] == "running"
    assert body["files"] == [] and body["products"] == [] and body["error"] is None


def test_s5_ac17_failed_job_carries_the_error(client, planner):
    design = saved(client)
    job_id = render(client, design).json()["jobId"]
    assert pull_claim(client, ["render"]).status_code == 200
    res = finish(client, job_id, status="failed", error={"code": "worker_failed", "message": "x"})
    assert res.status_code == 200, res.text
    body = get_render(client, design, job_id).json()
    assert body["status"] == "failed"
    assert body["files"] == [] and body["products"] == []
    assert body["error"]["code"] == "worker_failed" and isinstance(body["error"]["message"], str)


def test_s5_ac17_success_carries_signed_files_and_products(client, stub_tenant):
    design = saved(client)
    body = render(client, design).json()
    assert body["status"] == "succeeded", body
    assert [f["role"] for f in body["files"]] == ["before", "render"]
    for f in body["files"]:
        assert set(f) >= {"role", "url", "expiresAt"}
        assert "sig=" in f["url"] and "exp=" in f["url"] and f["expiresAt"].endswith("Z")
    assert body["products"] == [{"productCode": "SMP-VAN-80", "unchanged": True}]
    assert body["error"] is None


def test_s5_ac17_products_are_lines_in_view_in_line_order_without_repeats(client, stub_tenant):
    lines = [
        {"lineId": "i1", "productCode": "SMP-VAN-80", "quantity": 1, "zone": None},
        {"lineId": "i2", "productCode": "SMP-VAN-60", "quantity": 1, "zone": None},
        {"lineId": "i3", "productCode": "SMP-VAN-80", "quantity": 1, "zone": None},
        {"lineId": "i4", "productCode": "SMP-VAN-60", "quantity": 1, "zone": None},
    ]
    # i1 is not in the view; colour keys are listed out of line order on purpose
    design = saved(client, lines=lines, views={"hero": {"i4": "#400000", "i3": "#800000", "i2": "#ff0000"}})
    body = render(client, design).json()
    assert body["status"] == "succeeded", body
    assert body["products"] == [
        {"productCode": "SMP-VAN-60", "unchanged": True},
        {"productCode": "SMP-VAN-80", "unchanged": True},
    ]


# ════════════════════════════════════════════════════════════════════════════
# C. Stub engine, settings, event
# ════════════════════════════════════════════════════════════════════════════

def _render_bytes(client, body, role="render") -> bytes:
    f = next(f for f in body["files"] if f["role"] == role)
    return fetch(client, f["url"])


def test_s5_ac20_stub_render_keeps_products_and_changes_the_rest(client, stub_tenant):
    design = saved(client)
    body = render(client, design).json()
    assert body["status"] == "succeeded", body
    job = job_row(stub_tenant, body["jobId"])
    assert job.engine == "stub" and job.status == "succeeded"
    out = Image.open(io.BytesIO(_render_bytes(client, body))).convert("RGB")
    scene = Image.open(io.BytesIO(scene_png())).convert("RGB")
    mask = Image.open(io.BytesIO(mask_png(["#ff0000"]))).convert("RGB")
    assert out.size == scene.size
    differs = 0
    for y in range(H):
        for x in range(W):
            if mask.getpixel((x, y))[0] > 0:
                assert out.getpixel((x, y)) == scene.getpixel((x, y)), (x, y)
            elif out.getpixel((x, y)) != scene.getpixel((x, y)):
                differs += 1
    assert differs > 0


def test_s5_ac20_before_is_the_scene_capture(client, stub_tenant):
    design = saved(client)
    body = render(client, design).json()
    assert _render_bytes(client, body, "before") == scene_png()


def test_s5_ac20_stub_is_deterministic(client, stub_tenant):
    design = saved(client)
    one = render(client, design).json()
    two = render(client, design).json()
    assert one["status"] == two["status"] == "succeeded"
    assert _sha(_render_bytes(client, one)) == _sha(_render_bytes(client, two))


def test_s5_ac20_ss_product_diff_runs_on_the_stub_output(client, stub_tenant, monkeypatch):
    from modules.planner3d.services import paste_back

    monkeypatch.setattr(
        paste_back, "product_diff",
        lambda *a, **k: {"product_pixels": 10, "changed_pixels": 3, "max_abs_diff": 9},
    )
    design = saved(client)
    body = render(client, design).json()
    assert body["status"] == "failed", body
    assert body["error"]["code"] == "product_changed"
    assert body["files"] == []


def test_s5_ac20_staff_render_runs_on_the_stub_without_worker(client, staff, monkeypatch):
    monkeypatch.setattr(settings, "planner3d_worker_token_sha256", "", raising=False)
    res = submit_render(client, staff)
    assert res.status_code in (201, 202), res.text
    body = res.json()
    assert body["engine"] == "stub" and body["status"] == "succeeded"


def test_s5_ac21_with_a_worker_the_job_queues_for_gpu(client, planner):
    design = saved(client)
    body = render(client, design).json()
    assert body["status"] == "queued" and body["files"] == [] and body["products"] == []
    assert job_row(planner, body["jobId"]).engine == "gpu"
    got = pull_claim(client, ["render"])
    assert got.status_code == 200 and got.json()["jobId"] == body["jobId"]


def test_s5_ac22_renders_enabled_with_a_worker(client, planner):
    assert client.get(f"{BASE}/config").json()["rendersEnabled"] is True


def test_s5_ac22_renders_disabled_without_worker(client, no_worker):
    assert client.get(f"{BASE}/config").json()["rendersEnabled"] is False


def test_s5_ac22_renders_enabled_with_the_stub_switch(client, stub_tenant):
    assert client.get(f"{BASE}/config").json()["rendersEnabled"] is True


SETTINGS_BASE = {"modelEngine": "claude", "jobCapUsd": 2, "monthlyCapUsd": 50}


def test_s5_ac23_settings_read_the_render_defaults(client, staff, p3):
    body = client.get("/planner3d/settings", headers=staff).json()
    assert body["publicRendersPerDesign"] == 3
    assert body["publicDailyRenders"] == 20
    assert body["stubRendersOnPublicPage"] is False


def test_s5_ac23_settings_save_the_render_fields(client, staff, p3):
    res = client.put("/planner3d/settings", headers=staff, json={
        **SETTINGS_BASE, "publicRendersPerDesign": 100, "publicDailyRenders": 10000, "stubRendersOnPublicPage": True})
    assert res.status_code == 200, res.text
    body = client.get("/planner3d/settings", headers=staff).json()
    assert body["publicRendersPerDesign"] == 100 and body["publicDailyRenders"] == 10000
    assert body["stubRendersOnPublicPage"] is True
    db = p3()
    try:
        row = db.query(P3Settings).filter(P3Settings.tenant_id == DEFAULT_TENANT_ID).first()
        assert row.public_renders_per_design == 100 and row.public_daily_renders == 10000
        assert row.stub_renders_on_public_page is True
    finally:
        db.close()


def test_s5_ac23_zero_is_allowed(client, staff, p3):
    res = client.put("/planner3d/settings", headers=staff, json={
        **SETTINGS_BASE, "publicRendersPerDesign": 0, "publicDailyRenders": 0})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["publicRendersPerDesign"] == 0 and body["publicDailyRenders"] == 0


@pytest.mark.parametrize(
    "over",
    [
        {"publicRendersPerDesign": 101},
        {"publicRendersPerDesign": -1},
        {"publicDailyRenders": 10001},
        {"publicDailyRenders": -1},
    ],
)
def test_s5_ac23_out_of_range_is_422(client, staff, p3, over):
    res = client.put("/planner3d/settings", headers=staff, json={**SETTINGS_BASE, **over})
    assert res.status_code == 422, res.text


def test_s5_ac24_receivers_may_subscribe_to_render_ready(client, staff, p3):
    res = client.post("/planner3d/receivers", json={
        "url": "https://crm.example.test/hook", "events": ["render.ready"]}, headers=staff)
    assert res.status_code == 201, res.text


def test_s5_ac24_stub_render_queues_render_ready(client, stub_tenant, staff, sent):
    from modules.planner3d.services import events_service

    receiver = _receiver(client, staff, ["render.ready"])
    design = saved(client)
    body = render(client, design).json()
    calls = [c for c in sent if c["headers"].get("X-Planner3d-Event") == "render.ready"]
    assert len(calls) == 1
    call = calls[0]
    assert events_service.verify(receiver["secret"], call["headers"]["X-Planner3d-Signature"], call["body"])
    env = json.loads(call["body"])
    assert env["type"] == "render.ready"
    data = env["data"]
    assert data["jobId"] == body["jobId"] and data["designId"] == design["designId"]
    assert data["revision"] == 1 and data["plannerCode"] == "K7QX2"
    assert data["status"] == "succeeded" and data["engine"] == "stub"
    assert sorted(f["role"] for f in data["files"]) == ["before", "render"]
    for f in data["files"]:
        assert "sig=" in f["url"] and f["expiresAt"].endswith("Z")
        assert set(f) >= {"role", "name", "mime", "size", "sha256", "url", "expiresAt"}
    assert data["products"] == [{"productCode": "SMP-VAN-80", "unchanged": True}]
    assert data["error"] is None


def test_s5_ac24_failed_render_queues_render_ready_without_files(client, planner, staff, sent):
    _receiver(client, staff, ["render.ready"])
    design = saved(client)
    job_id = render(client, design).json()["jobId"]
    assert pull_claim(client, ["render"]).status_code == 200
    assert finish(client, job_id, status="failed", error={"code": "worker_failed", "message": "x"}).status_code == 200
    calls = [c for c in sent if c["headers"].get("X-Planner3d-Event") == "render.ready"]
    assert len(calls) == 1
    data = json.loads(calls[0]["body"])["data"]
    assert data["jobId"] == job_id and data["status"] == "failed" and data["engine"] == "gpu"
    assert data["files"] == []
    assert data["error"]["code"] == "worker_failed"


def test_s5_ac24_only_render_ready_receivers_get_it(client, stub_tenant, staff, sent):
    _receiver(client, staff, ["design.saved"])
    design = saved(client)
    sent.clear()
    render(client, design)
    assert [c for c in sent if c["headers"].get("X-Planner3d-Event") == "render.ready"] == []
