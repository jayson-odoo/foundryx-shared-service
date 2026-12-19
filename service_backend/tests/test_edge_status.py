"""The backend never answers 502 or 504: the edge in front of it (Cloudflare) swaps an
origin's 502 or 504 for its own error page, so the caller lost the service's JSON error,
such as the dashboards builder's ``ai_failed``. Every such answer leaves as 503 with its
own headers and body; every other status leaves as it was.
"""
import json

import pytest
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from app.edge_status import EdgeStatusMiddleware

AI_FAILED = {"error": "ai_failed", "message": "The builder could not produce a dashboard. Nothing was saved."}


def _client(status: int) -> TestClient:
    async def answer(_request):
        return JSONResponse(AI_FAILED, status_code=status, headers={"Retry-After": "5"})

    inner = Starlette(routes=[Route("/answer", answer, methods=["POST"])])
    return TestClient(EdgeStatusMiddleware(inner))


@pytest.mark.parametrize("status", [502, 504])
def test_bad_gateway_and_gateway_timeout_leave_as_503_with_their_body(status):
    res = _client(status).post("/answer")

    assert res.status_code == 503
    assert res.json() == AI_FAILED
    assert res.headers["content-type"] == "application/json"
    assert res.headers["retry-after"] == "5"
    assert res.headers["content-length"] == str(len(json.dumps(AI_FAILED, separators=(",", ":"))))


@pytest.mark.parametrize("status", [200, 400, 500, 503])
def test_other_statuses_leave_unchanged(status):
    res = _client(status).post("/answer")

    assert res.status_code == status
    assert res.json() == AI_FAILED
