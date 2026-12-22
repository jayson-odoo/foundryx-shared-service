"""Client of the planner3d_runner container: the ``run_script`` the shared engine calls.

Same signature and result as ``planner3d_engine.sandbox.run_script`` so the engine cannot
tell where the script ran. Model-written code never runs in this (secret-holding) process:
the script and ``params.json`` go over HTTP to the runner, the GLB comes back.
"""

from __future__ import annotations

import base64
import json
import logging
from pathlib import Path

import httpx

from app.config import settings
from planner3d_engine import sandbox

logger = logging.getLogger(__name__)

MAX_RESPONSE = 80 * 1024 * 1024  # a 50 MB GLB in base64 plus the envelope


def _params(work: Path) -> dict:
    try:
        return json.loads((Path(work) / "params.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def run_script(src: str, work_dir, limits: sandbox.Limits) -> sandbox.RunResult:
    url = settings.planner3d_runner_url.rstrip("/") + "/run"
    try:
        with httpx.Client(timeout=httpx.Timeout(limits.wall_s + 60.0, connect=10.0)) as http:
            with http.stream("POST", url, json={"script": src, "params": _params(work_dir)}) as res:
                chunks, total = [], 0
                for chunk in res.iter_bytes():
                    total += len(chunk)
                    if total > MAX_RESPONSE:
                        return sandbox.RunResult(False, None, "", 0.0, "bad_output")
                    chunks.append(chunk)
                status = res.status_code
    except httpx.HTTPError as exc:
        logger.warning("planner3d runner unreachable: %s", type(exc).__name__)
        raise sandbox.SandboxUnavailable("the 3D script runner is not reachable") from None
    try:
        body = json.loads(b"".join(chunks).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise sandbox.SandboxUnavailable("the 3D script runner answered with an unreadable reply") from None
    if status == 422:
        raise sandbox.ScriptRejected(str(body.get("rejected") or "rejected by the runner"))
    if status != 200 or not isinstance(body, dict):
        raise sandbox.SandboxUnavailable(f"the 3D script runner answered {status}")
    glb = None
    if body.get("ok") and body.get("glb"):
        try:
            glb = base64.b64decode(body["glb"], validate=True)
        except (ValueError, TypeError):
            return sandbox.RunResult(False, None, "", float(body.get("seconds") or 0), "bad_output")
        if len(glb) > limits.output_mb * 1024 * 1024:
            return sandbox.RunResult(False, None, "", float(body.get("seconds") or 0), "bad_output")
    ok = bool(body.get("ok")) and glb is not None
    return sandbox.RunResult(
        ok,
        None,
        str(body.get("stderrTail") or "")[-2000:],
        float(body.get("seconds") or 0.0),
        None if ok else (body.get("reason") or "no_output"),
        glb_bytes=glb,
    )
