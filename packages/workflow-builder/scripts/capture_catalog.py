"""Captures `GET /api/v1/omnichannel/workflows/catalog` from the backend app
into test/fixtures/catalog.json. Run through scripts/capture-catalog.sh, which
borrows service_backend's pytest app fixture (an in-memory seeded database, a
real workspace key, the real route)."""
import json
import os
from pathlib import Path

from tests.test_omnichannel_api_gateway import _default_workspace_id, _mint, _seed_channel

OUT = Path(os.environ["CATALOG_OUT"])


def test_capture_catalog(client, session_factory):
    ws = _default_workspace_id(session_factory)
    _seed_channel(session_factory, ws, "pn-capture")
    key = _mint(client, ws, "Capture key").json()["fullKey"]
    res = client.get(
        "/api/v1/omnichannel/workflows/catalog", headers={"Authorization": f"Bearer {key}"}
    )
    assert res.status_code == 200
    OUT.write_text(json.dumps(res.json(), indent=2, sort_keys=True) + "\n")
