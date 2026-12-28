"""Request body size cap: the API-key gateways' own caps, and a default cap for
every request that carries no staff session token this server signed (FOSS-20).

Pure ASGI. Bytes are counted as they stream through `receive()`, so a chunked
body with no Content-Length and a body longer than its declared length are
both stopped at the cap, and a declared Content-Length over the cap is refused
before any body is read. It runs before routing and before the key dependency,
so it holds for a missing or bad key too.

The answer is the gateway's own envelope: 422 `invalid_request` built with
`ApiError(...).to_body()`, the shape `install_api_error_handler`'s ApiError
handler emits (app/api_errors.py).

FOSS-20: the caps above were an allowlist of prefixes, so every other route read
its whole body before any check: FastAPI reads (and parses) the body before it
runs the route's dependencies, so a session check, an API key, an HMAC
signature or a token in the URL all ran AFTER the body was in memory, and
in-handler size checks ran after ``await request.body()``. So a request with
no staff session token this server signed (``_staff_session_bearer``) now
gets ``DEFAULT_BODY_CAP`` on every route, refused on the declared length and
while streaming, before the route reads anything. Routes whose legitimate
upload is larger get a NAMED allowance below (``ALLOWANCES``); each one is
pinned against the module's own ceiling by tests/test_body_cap_default.py. A
request with a valid staff session token keeps today's behaviour (the route's
own caps); a scoped token (webchat visitor, embed ...) does not, since anonymous
callers can obtain one.
"""
import re
from typing import Callable, Optional, Tuple

from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api_errors import ApiError

GATEWAY_PREFIX = "/api/v1/omnichannel/"
JSON_BODY_CAP = 256 * 1024
# Multipart sends carry a media file: the largest Meta media ceiling (DOCUMENT,
# 100 MiB, modules/omnichannel/services/media_pipeline.META_CEILINGS) plus a
# 1 MiB margin for the form framing and the payload part. Core must not import
# module code, so this is a core constant; tests keep it >= the module ceiling.
MULTIPART_BODY_CAP = 100 * 1024 * 1024 + 1024 * 1024
SEND_PATH = "/api/v1/omnichannel/messages"
# A workflow step's file upload: 16 MiB of file (modules/omnichannel/services/
# workflow_files.MAX_FILE_BYTES) plus framing. Refused with 413 body_too_large.
WORKFLOW_FILES_PATH = "/api/v1/omnichannel/workflows/files"
WORKFLOW_FILES_BODY_CAP = 17 * 1024 * 1024
TOO_LARGE = "Request body is too large."

# Dashboards gateway (`/api/v1/dashboards`): the builder turn carries up to 5 images (15 MB decoded, ~20 MB
# base64) plus the catalogue; every other route is small JSON. Refused with the gateway's flat 413 body.
DASHBOARDS_PREFIX = "/api/v1/dashboards"
DASHBOARDS_TURN_PATH = "/api/v1/dashboards/builder/turn"
DASHBOARDS_TURN_CAP = 24 * 1024 * 1024
DASHBOARDS_BODY_CAP = 1024 * 1024

# Hub Connector Events E2: the CRM's signed signals / standing reads
# (`/crm/v1/`, no session, HMAC only) and the hubs' event pushes. Capped while
# streaming so an unsigned multi-GB body is never held in memory; refused
# with the core envelope's 413 ``body_too_large``.
CRM_EVENTS_PREFIX = "/crm/v1/"
CRM_EVENTS_BODY_CAP = 16 * 1024
HUB_EVENTS_PREFIX = "/api/v1/hub-connector/events/"
HUB_EVENTS_BODY_CAP = 1024 * 1024
# Planner 3D designer studio (`/planner3d/studio/`, incl. the unauthenticated guest start): a draft is at
# most 2 MB compact (studio_adapter/designs.DRAFT_MAX_BYTES), so 4 MB leaves room for whitespace. Refused
# with the studio's own ``{"detail": ...}`` 413.
STUDIO_PREFIX = "/planner3d/studio/"
STUDIO_BODY_CAP = 4 * 1024 * 1024
# A room picture start sends two PNGs of the 3D view, at most 5 MB each (contract 3.10 G6).
STUDIO_PICTURE_BODY_CAP = 2 * 5 * 1024 * 1024 + 64 * 1024
_STUDIO_PICTURE = re.compile(r"^/planner3d/studio/v1/studio/designs/[^/]+/renders/?$")

MB = 1024 * 1024
# FOSS-20 default for a request with no bearer token this server signed.
DEFAULT_BODY_CAP = 1 * MB
# Framing margin on top of a route's own file ceiling (multipart boundaries,
# the payload part).
_MARGIN = 1 * MB


def _form_submit_cap() -> int:
    """Public form submit, multipart: the per-submission upload total
    (``form_upload_max_total_mb``, read per call) plus the framing margin."""
    from app.config import settings

    return int(settings.form_upload_max_total_mb * MB) + _MARGIN


# Named allowances: (methods, path pattern, multipart only, cap). Core must not
# import module code, so the module ceilings are restated here; the test pins
# each one >= the module constant it serves.
ALLOWANCES: Tuple[Tuple[frozenset, "re.Pattern[str]", bool, Callable[[], int]], ...] = (
    # Public share upload: storage.READ_CAP_BYTES (200 MB) per file.
    (frozenset({"POST"}), re.compile(r"^/public/documents/[^/]+/upload/?$"), True, lambda: 200 * MB + _MARGIN),
    # Public form submit with files (app/api/v1/forms.py caps each file).
    (frozenset({"POST"}), re.compile(r"^/public/forms/[^/]+/[^/]+/submissions/?$"), True, _form_submit_cap),
    # Ideation embed / portal attachments: 25 MB per file (embed.py, portal.py).
    (frozenset({"POST"}), re.compile(r"^/(embed|portal)/ideas/[^/]+/attachments/?$"), True, lambda: 25 * MB + _MARGIN),
    # Omnichannel embed media send: the Meta DOCUMENT ceiling, like the gateway.
    (frozenset({"POST"}), re.compile(r"^/omnichannel/contacts/[^/]+/(media|template|interactive)/?$"), True, lambda: MULTIPART_BODY_CAP),
    # Planner 3D gateway upload: 20 MB + 64 KB declared (gateway.py).
    (frozenset({"POST"}), re.compile(r"^/api/v1/planner3d/uploads/?$"), True, lambda: 20 * MB + 64 * 1024 + _MARGIN),
    # Planner 3D worker outputs: GLB_CAP 100 MB (job_service.cap_for).
    (frozenset({"PUT"}), re.compile(r"^/planner3d/worker/jobs/[^/]+/outputs/[^/]+/?$"), False, lambda: 100 * MB + _MARGIN),
    # Public planner designs: planner_public.MULTIPART_MAX_BYTES (640 KB + 45 MB).
    (frozenset({"POST", "PUT"}), re.compile(r"^/public/planner3d/[^/]+/designs(/[^/]+)?/?$"), True,
     lambda: 640 * 1024 + 45 * MB + _MARGIN),
)


def _route_path(scope: Scope) -> str:
    """The request path with `root_path` stripped. Mirrors Starlette's
    `starlette._utils.get_route_path` (a private helper, so copied, not imported)."""
    path: str = scope["path"]
    root_path = scope.get("root_path", "")
    if not root_path or not path.startswith(root_path):
        return path
    if path == root_path:
        return ""
    if path[len(root_path)] == "/":
        return path[len(root_path):]
    return path


def is_multipart(content_type: Optional[str]) -> bool:
    """The ONE multipart test, shared by this cap and the send route (case-insensitive)."""
    return (content_type or "").strip().lower().startswith("multipart/")


def _header(scope: Scope, name: bytes) -> Optional[str]:
    for key, value in scope.get("headers") or []:
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def _staff_session_bearer(scope: Scope) -> bool:
    """True when the request carries an unexpired STAFF SESSION token this
    server signed: a subject, no ``typ`` and not a profile-portal token (the
    rule of ``app.dependencies.assert_staff_token``). Scoped tokens signed with
    the same secret (webchat visitor, embed, wizard ...) are handed to
    anonymous callers, so they never lift the cap. Signature, expiry and kind
    only, no database: the route still runs every check of its own."""
    auth = _header(scope, b"authorization") or ""
    scheme, _, token = auth.strip().partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return False
    from app.dependencies import assert_staff_token
    from app.security import decode_access_token

    try:
        payload = decode_access_token(token.strip())
        if not payload.get("sub"):
            return False
        assert_staff_token(payload)
    except Exception:  # noqa: BLE001 - any decode or kind failure means "not a staff session"
        return False
    return True


def studio_cap(method: str, path: str, content_type: Optional[str]) -> int:
    if method == "POST" and is_multipart(content_type) and _STUDIO_PICTURE.match(path):
        return STUDIO_PICTURE_BODY_CAP
    return STUDIO_BODY_CAP


def default_cap(scope: Scope, path: str) -> int:
    """The cap of a request with no staff session token: a named allowance or
    ``DEFAULT_BODY_CAP``."""
    method = scope.get("method") or ""
    multipart = is_multipart(_header(scope, b"content-type"))
    for methods, pattern, multipart_only, cap in ALLOWANCES:
        if method in methods and pattern.match(path) and (multipart or not multipart_only):
            return cap()
    return DEFAULT_BODY_CAP


class GatewayBodyCapMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = _route_path(scope)  # root_path stripped, so a configured root cannot skip the cap
        dashboards = path == DASHBOARDS_PREFIX or path.startswith(DASHBOARDS_PREFIX + "/")
        studio = path.startswith(STUDIO_PREFIX)
        events_cap = (
            CRM_EVENTS_BODY_CAP if path.startswith(CRM_EVENTS_PREFIX)
            else HUB_EVENTS_BODY_CAP if path.startswith(HUB_EVENTS_PREFIX)
            else studio_cap(scope.get("method") or "", path, _header(scope, b"content-type")) if studio
            else None
        )
        if not path.startswith(GATEWAY_PREFIX) and not dashboards and events_cap is None:
            # FOSS-20: every other route gets the default cap unless the
            # request carries a staff session token this server signed.
            if _staff_session_bearer(scope):
                await self.app(scope, receive, send)
                return
            await self._capped(scope, receive, send, default_cap(scope, path), "events")
            return
        style = "dashboards" if dashboards else "studio" if studio else "events" if events_cap is not None else "gateway"
        upload = scope.get("method") == "POST" and path.rstrip("/") == WORKFLOW_FILES_PATH
        if upload:
            style = "events"  # the core envelope's 413 body_too_large

        # The multipart allowance is for the send route's file only; the client's
        # content type never raises the cap of any other route.
        is_send = scope.get("method") == "POST" and path.rstrip("/") == SEND_PATH
        multipart = is_send and is_multipart(_header(scope, b"content-type"))
        cap = MULTIPART_BODY_CAP if multipart else JSON_BODY_CAP
        if upload and is_multipart(_header(scope, b"content-type")):
            cap = WORKFLOW_FILES_BODY_CAP
        if dashboards:
            is_turn = scope.get("method") == "POST" and path.rstrip("/") == DASHBOARDS_TURN_PATH
            cap = DASHBOARDS_TURN_CAP if is_turn else DASHBOARDS_BODY_CAP
        if events_cap is not None:
            cap = events_cap
        await self._capped(scope, receive, send, cap, style)

    async def _capped(self, scope: Scope, receive: Receive, send: Send, cap: int, style: str) -> None:
        declared = _header(scope, b"content-length")
        if declared is not None:
            try:
                if int(declared) > cap:
                    await self._refuse(scope, receive, send, style)
                    return
            except ValueError:
                pass  # a malformed length is left to the server and the stream count

        counted = 0
        refused = False

        async def counting_receive() -> Message:
            nonlocal counted, refused
            if refused:
                return {"type": "http.disconnect"}
            message = await receive()
            if message.get("type") == "http.request":
                counted += len(message.get("body", b"") or b"")
                if counted > cap:
                    # The framework turns an error raised from receive() into its
                    # own 400, so answer here, then end the stream for the app.
                    refused = True
                    await self._refuse(scope, receive, send, style)
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: Message) -> None:
            if not refused:  # the refusal is already on the wire; drop the app's own answer
                await send(message)

        try:
            await self.app(scope, counting_receive, guarded_send)
        except ClientDisconnect:
            # Only the disconnect WE handed the app after refusing is expected;
            # a ClientDisconnect with no refusal, or any other error, still raises.
            if not refused:
                raise

    @staticmethod
    async def _refuse(scope: Scope, receive: Receive, send: Send, style: str = "gateway") -> None:
        if style == "events":
            body = ApiError(413, "body_too_large", TOO_LARGE).to_body()
            await JSONResponse(status_code=413, content=body, headers={"connection": "close"})(scope, receive, send)
            return
        if style == "studio":  # the studio's FastAPI-style error body (module contract 3.9)
            await JSONResponse(status_code=413, content={"detail": TOO_LARGE}, headers={"connection": "close"})(scope, receive, send)
            return
        if style == "dashboards":  # the dashboards contract's flat error body (3.8)
            await JSONResponse(status_code=413, content={"error": "payload_too_large", "message": TOO_LARGE},
                               headers={"connection": "close"})(scope, receive, send)
            return
        body = ApiError(422, "invalid_request", TOO_LARGE).to_body()
        await JSONResponse(status_code=422, content=body, headers={"connection": "close"})(scope, receive, send)
