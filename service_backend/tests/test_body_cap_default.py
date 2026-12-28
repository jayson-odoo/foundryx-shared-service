"""FOSS-20 exploit tests: every route reachable without a session refuses an
oversize body before reading it.

FastAPI reads (and parses) a request body BEFORE it runs the route's
dependencies, so a session check, an API key, an HMAC signature or a token in
the URL all ran after the whole body was in memory, and in-handler checks
(``integrations.py`` 1 MB, ``webhooks.py`` 1 MB, AutoCount pull 16 KB) ran
after ``await request.body()``. The body cap (``app/gateway_body_cap.py``)
covered only the API-key gateway prefixes.

Each family below gets an oversize body twice: with a declared Content-Length
(refused before anything is read) and chunked with no length (refused while
streaming). The body used is 2 MiB, over the 1 MiB default.
"""
from __future__ import annotations

import pytest

from app import gateway_body_cap as cap
from app.security import create_access_token
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD

BIG = 2 * 1024 * 1024
TOO_LARGE = {"error": {"code": "body_too_large", "message": "Request body is too large."}}


def _chunks(total: int, size: int = 64 * 1024):
    sent = 0
    while sent < total:
        n = min(size, total - sent)
        sent += n
        yield b"x" * n


# (method, path, content type) per unauthenticated route family. Every path is
# a real route of the app (core or a module router marked public).
FAMILIES = [
    ("POST", "/auth/login", "application/json"),
    ("POST", "/auth/forgot-password", "application/json"),
    ("POST", "/auth/set-password", "application/json"),
    ("POST", "/public/forms/default/some-form/submissions", "application/json"),
    ("POST", "/public/documents/some-token/unlock", "application/json"),
    ("POST", "/integrations/webhooks/meta/some-connection", "application/json"),
    ("POST", "/omnichannel/webhooks/some-channel", "application/json"),
    ("POST", "/api/v1/autocount/snapshots", "application/json"),
    ("POST", "/api/v1/lead-capture/sources/facebook", "application/json"),
    ("POST", "/public/lead-capture/connect/redeem", "application/json"),
    ("POST", "/mcp/some-connection/oauth/register", "application/json"),
    ("POST", "/embed/session", "application/json"),
    ("POST", "/portal/ideas/session/link", "application/json"),
    ("POST", "/ideation/intake/create-idea", "application/json"),
    ("POST", "/planner3d/worker/claim", "application/json"),
    ("POST", "/api/v1/planner3d/studio/tickets", "application/json"),
]


# Routes that answer an unknown key / connection before reading the body.
EARLY_REFUSAL = {"/mcp/some-connection/oauth/register", "/api/v1/planner3d/studio/tickets"}


@pytest.mark.parametrize("method,path,ctype", FAMILIES)
def test_declared_oversize_body_is_refused_before_it_is_read(client, method, path, ctype):
    res = client.request(method, path, content=b"x" * BIG, headers={"content-type": ctype})
    assert res.status_code == 413, (path, res.status_code, res.text[:200])
    assert res.json() == TOO_LARGE


@pytest.mark.parametrize("method,path,ctype", FAMILIES)
def test_chunked_oversize_body_is_refused_while_streaming(client, method, path, ctype):
    """413 while streaming, unless the route refuses (401 / 404) before reading
    any body (its answer then comes before the cap is reached)."""
    res = client.request(method, path, content=_chunks(BIG), headers={"content-type": ctype})
    if res.status_code in (401, 404):
        assert path in EARLY_REFUSAL, (path, res.status_code, res.text[:200])
        return
    assert res.status_code == 413, (path, res.status_code, res.text[:200])
    assert res.json() == TOO_LARGE


def test_a_body_under_the_default_reaches_the_route(client):
    """900 KB of JSON to login is the route's own answer (422 bad body), not 413."""
    res = client.post("/auth/login", content=b"x" * (900 * 1024), headers={"content-type": "application/json"})
    assert res.status_code != 413


def test_a_forged_bearer_token_does_not_lift_the_cap(client):
    res = client.post(
        "/auth/login",
        content=b"x" * BIG,
        headers={"content-type": "application/json", "authorization": "Bearer not.a.token"},
    )
    assert res.status_code == 413


# ── who loses access ────────────────────────────────────────────────────────


@pytest.fixture
def admin_token(client) -> str:
    res = client.post("/auth/login", json={"email": ACTIVE_EMAIL, "password": ACTIVE_PASSWORD})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def test_a_staff_session_keeps_its_uploads_uncapped(client, admin_token):
    """The app's own frontend sends the staff session bearer: its uploads (Drive,
    imports, branding, avatars) keep the routes' own caps. A 2 MiB body to a
    session route still reaches the route (any answer but 413)."""
    res = client.post(
        "/roles",
        content=b"x" * BIG,
        headers={"content-type": "application/json", "authorization": f"Bearer {admin_token}"},
    )
    assert res.status_code != 413


@pytest.mark.parametrize(
    "claims",
    [
        {"sub": "visitor-1", "typ": "webchat"},  # handed out by the anonymous webchat session route
        {"sub": "embed-user", "typ": "embed"},
        {"sub": "profile-1", "kind": "profile"},
        {"tenant_id": "t"},  # no subject
    ],
)
def test_a_scoped_token_signed_with_the_same_secret_does_not_lift_the_cap(client, claims):
    """Security review of this PR: scoped tokens share the JWT secret and some
    are issued to anonymous callers (``POST /public/omnichannel/webchat/
    {widget_key}/session``), so only a staff session token lifts the cap."""
    token = create_access_token(claims, expires_minutes=60)
    res = client.post(
        "/auth/login", content=b"x" * BIG,
        headers={"content-type": "application/json", "authorization": f"Bearer {token}"},
    )
    assert res.status_code == 413


def test_bearer_scheme_casing_is_irrelevant_to_the_cap(client):
    token = create_access_token({"sub": "visitor-1", "typ": "webchat"}, expires_minutes=60)
    res = client.post(
        "/auth/login", content=b"x" * BIG,
        headers={"content-type": "application/json", "authorization": f"bEaReR {token}"},
    )
    assert res.status_code == 413


def test_an_expired_session_token_is_capped(client):
    token = create_access_token({"sub": "nobody", "tenant_id": "t"}, expires_minutes=-1)
    res = client.post(
        "/roles", content=b"x" * BIG,
        headers={"content-type": "application/json", "authorization": f"Bearer {token}"},
    )
    assert res.status_code == 413


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/public/documents/some-token/upload"),
        ("POST", "/public/forms/default/some-form/submissions"),
        ("POST", "/embed/ideas/some-idea/attachments"),
        ("POST", "/portal/ideas/some-idea/attachments"),
        ("POST", "/omnichannel/contacts/some-contact/media"),
        ("POST", "/omnichannel/contacts/some-contact/template"),
        ("POST", "/omnichannel/contacts/some-contact/interactive"),
        ("POST", "/api/v1/planner3d/uploads"),
        ("POST", "/public/planner3d/some-company/designs"),
        ("PUT", "/public/planner3d/some-company/designs/some-design"),
    ],
)
def test_named_upload_allowances_let_a_multipart_upload_past_the_default(client, method, path):
    """A 2 MiB multipart upload to a route with a named allowance reaches the
    route (its own auth answers; never 413 from the cap)."""
    body = b"--b\r\ncontent-disposition: form-data; name=\"file\"; filename=\"a.pdf\"\r\n\r\n" + b"x" * BIG + b"\r\n--b--\r\n"
    res = client.request(method, path, content=body, headers={"content-type": "multipart/form-data; boundary=b"})
    assert res.status_code != 413 or res.json() != TOO_LARGE, (path, res.text[:200])


def test_a_named_allowance_is_multipart_only(client):
    """The JSON branch of the public form submit keeps the 1 MiB default: the
    client's content type raises only the file-upload routes."""
    res = client.post(
        "/public/forms/default/some-form/submissions",
        content=b"x" * BIG, headers={"content-type": "application/json"},
    )
    assert res.status_code == 413


def test_planner_worker_output_upload_keeps_its_allowance(client):
    res = client.put(
        "/planner3d/worker/jobs/some-job/outputs/model.glb",
        content=b"x" * BIG, headers={"content-type": "application/octet-stream"},
    )
    assert res.status_code != 413


def test_allowances_are_not_below_the_module_ceilings():
    """Core restates the module ceilings (core must not import module code);
    this pins each allowance >= the constant it serves."""
    from app.config import settings
    from app.services.storage import READ_CAP_BYTES
    from modules.ideation.routers import embed as ideation_embed
    from modules.ideation.routers import portal as ideation_portal
    from modules.omnichannel.services.media_pipeline import META_CEILINGS
    from modules.planner3d.routers.planner_public import MULTIPART_MAX_BYTES
    from modules.planner3d.services.gateway_service import UPLOAD_CAP
    from modules.planner3d.services.job_service import GLB_CAP, JSON_CAP, PNG_CAP

    def allowance(method: str, path: str, ctype: str = "multipart/form-data; boundary=b") -> int:
        scope = {"method": method, "headers": [(b"content-type", ctype.encode())]}
        return cap.default_cap(scope, path)

    assert allowance("POST", "/public/documents/t/upload") >= READ_CAP_BYTES
    assert allowance("POST", "/public/forms/a/b/submissions") >= settings.form_upload_max_total_mb * cap.MB
    attachment_caps = [v for k, v in vars(ideation_embed).items() if k.isupper() and isinstance(v, int) and v >= cap.MB]
    attachment_caps += [v for k, v in vars(ideation_portal).items() if k.isupper() and isinstance(v, int) and v >= cap.MB]
    assert attachment_caps and allowance("POST", "/embed/ideas/i/attachments") >= max(attachment_caps)
    assert allowance("POST", "/portal/ideas/i/attachments") >= max(attachment_caps)
    assert allowance("POST", "/omnichannel/contacts/c/media") >= max(META_CEILINGS.values())
    # An embed caller's template and interactive sends carry a media header
    # file read up to the same Meta ceiling (conversations.py).
    assert allowance("POST", "/omnichannel/contacts/c/template") >= max(META_CEILINGS.values())
    assert allowance("POST", "/omnichannel/contacts/c/interactive") >= max(META_CEILINGS.values())
    assert allowance("POST", "/api/v1/planner3d/uploads") >= UPLOAD_CAP + 64 * 1024
    assert allowance("PUT", "/planner3d/worker/jobs/j/outputs/a.glb", "application/octet-stream") >= max(
        GLB_CAP, PNG_CAP, JSON_CAP
    )
    assert allowance("POST", "/public/planner3d/c/designs") >= MULTIPART_MAX_BYTES
