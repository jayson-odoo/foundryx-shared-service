"""HTTP API of the runner (stdlib only, one script at a time).

``GET /health`` -> ``{"ok": true}``
``POST /run`` body ``{"script": str, "params": {...}}`` ->
  200 ``{"ok": bool, "reason": str|null, "stderrTail": str, "seconds": float, "glb": base64|null}``
  422 ``{"rejected": str}`` when the AST check refuses the script
  413 / 400 on an oversized or malformed body
"""

from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
import shutil
import tempfile
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil

from planner3d_engine import sandbox

logger = logging.getLogger("planner3d_runner")

MAX_BODY = 512 * 1024  # a script plus params; the engine's scripts are a few KB
WORK_ROOT = Path(os.environ.get("PLANNER3D_RUNNER_WORK", tempfile.gettempdir()))
_ONE_AT_A_TIME = threading.Lock()
SWEEP_FLAG = "PLANNER3D_RUNNER_SWEEP"  # set by the runner image only


def harden_process() -> None:
    """PR_SET_DUMPABLE=0: a script (same uid) can then neither ptrace this server nor read
    its /proc/<pid>/mem, so it cannot tamper with later jobs' results."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE
    except (OSError, AttributeError):  # pragma: no cover - non-Linux dev box
        logger.warning("prctl(PR_SET_DUMPABLE) unavailable")


def sweep() -> int:
    """Kill every process of this uid except this server and its parents (tini), repeated
    until none is left, and remove leftover work dirs. Run before AND after each job, so a
    process a script detached (``setsid``) can never outlive its job or touch the next
    job's files (cross-job / cross-tenant isolation inside one container)."""
    if os.environ.get(SWEEP_FLAG) != "1" or os.getuid() == 0:
        return 0  # only inside the runner image (its dedicated uid); never on a dev box or in tests
    me, uid = os.getpid(), os.getuid()
    keep = {me, 1}
    try:
        keep.update(p.pid for p in psutil.Process(me).parents())
    except psutil.Error:
        pass
    killed = 0
    for _ in range(20):
        found = []
        for proc in psutil.process_iter(["pid", "uids"]):
            try:
                if proc.info["pid"] not in keep and proc.info["uids"] and proc.info["uids"].real == uid:
                    found.append(proc)
            except psutil.Error:
                continue
        if not found:
            break
        for proc in found:
            try:
                os.kill(proc.pid, signal.SIGKILL)
                killed += 1
            except (ProcessLookupError, PermissionError):
                pass
        psutil.wait_procs(found, timeout=2)
    for entry in WORK_ROOT.glob("p3run-*"):
        shutil.rmtree(entry, ignore_errors=True)
    return killed


def run_job(script: str, params: dict) -> tuple[int, dict]:
    if not isinstance(script, str) or not isinstance(params, dict):
        return 400, {"error": "script must be a string and params an object"}
    try:
        sandbox.check_script(script)
    except sandbox.ScriptRejected as exc:
        return 422, {"rejected": str(exc)[:500]}
    with _ONE_AT_A_TIME:
        if sweep():
            logger.warning("killed processes left over from an earlier job")
        work = Path(tempfile.mkdtemp(prefix="p3run-", dir=str(WORK_ROOT)))
        try:
            (work / "params.json").write_text(json.dumps(params), encoding="utf-8")
            result = sandbox.run_script(script, work, sandbox.Limits(), check=False)
        except sandbox.SandboxUnavailable as exc:
            return 503, {"error": str(exc)}
        finally:
            shutil.rmtree(work, ignore_errors=True)
            sweep()
    return 200, {
        "ok": bool(result.ok),
        "reason": result.reason,
        "stderrTail": result.stderr_tail[-2000:],
        "seconds": round(float(result.seconds), 3),
        "glb": base64.b64encode(result.glb_bytes).decode("ascii") if result.ok and result.glb_bytes else None,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "planner3d-runner"
    sys_version = ""

    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._send(200, {"ok": sandbox.container_available()})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/run":
            self._send(404, {"error": "not found"})
            return
        length = self.headers.get("Content-Length", "")
        if not length.isdigit():
            self._send(411, {"error": "Content-Length required"})
            return
        if int(length) > MAX_BODY:
            self._send(413, {"error": "body too large"})
            return
        try:
            body = json.loads(self.rfile.read(int(length)).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._send(400, {"error": "body must be JSON"})
            return
        if not isinstance(body, dict):
            self._send(400, {"error": "body must be a JSON object"})
            return
        code, out = run_job(body.get("script"), body.get("params") or {})
        self._send(code, out)

    def log_message(self, fmt: str, *args) -> None:  # one line per request, no bodies
        logger.info("%s %s", self.command, self.path)


def serve(host: str = "0.0.0.0", port: int = 8012) -> None:
    harden_process()
    ThreadingHTTPServer((host, port), Handler).serve_forever()
