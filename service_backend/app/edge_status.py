"""Answer 503 wherever the backend would answer 502 or 504.

Cloudflare, in front of the backend, replaces an origin's 502 or 504 with its own HTML
error page, so the caller never sees the service's JSON error (the dashboards builder's
``ai_failed``, a Meta or GitHub outage, an AutoCount write outcome). A 503 passes through
the edge untouched. Only the status line changes: headers and body go out as the route
wrote them, so every error code and message reaches the caller.

Pure ASGI and registered innermost in ``app.main``: every route and exception handler
answers through it, and the outer middlewares, the gateway activity log included, see
and record the 503 the caller receives. No middleware answers 502 or 504 itself.
"""
from starlette.types import ASGIApp, Message, Receive, Scope, Send

EDGE_REPLACED_STATUSES = frozenset({502, 504})
EDGE_SAFE_STATUS = 503


class EdgeStatusMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_edge_safe(message: Message) -> None:
            if message["type"] == "http.response.start" and message["status"] in EDGE_REPLACED_STATUSES:
                message = {**message, "status": EDGE_SAFE_STATUS}
            await send(message)

        await self.app(scope, receive, send_edge_safe)
