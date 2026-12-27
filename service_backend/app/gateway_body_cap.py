"""Request body size cap for the API-key gateway (`/api/v1/omnichannel/`).

Pure ASGI. Bytes are counted as they stream through `receive()`, so a chunked
body with no Content-Length and a body longer than its declared length are
both stopped at the cap, and a declared Content-Length over the cap is refused
before any body is read. It runs before routing and before the key dependency,
so it holds for a missing or bad key too.

The answer is the gateway's own envelope: 422 `invalid_request` built with
`ApiError(...).to_body()`, the shape `install_api_error_handler`'s ApiError
handler emits (app/api_errors.py).
"""
from typing import Optional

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
            else STUDIO_BODY_CAP if studio
            else None
        )
        if not path.startswith(GATEWAY_PREFIX) and not dashboards and events_cap is None:
            await self.app(scope, receive, send)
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
