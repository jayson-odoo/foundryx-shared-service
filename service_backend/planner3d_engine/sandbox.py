"""Sandbox for model-written Python (plan planner3d-claude-procedural-engine, D6).

Defence in depth, outermost last:

1. ``check_script``: an AST allowlist. NOT a security boundary, only catches the
   obvious before anything runs.
2. The child is ``python -I gen.py`` with an EMPTY environment (so the API key can
   never reach it), cwd = the work dir, its own session/process group.
3. ``resource.setrlimit`` in the child: CPU seconds, file size, open files, processes, no core.
4. A macOS ``sandbox-exec`` deny-default profile (the real boundary): no network,
   file writes only in the work dir, file reads only the Python install, system
   libraries and the work dir, no fork.
5. A parent monitor: wall clock and RSS polling; the whole process group is killed on breach.

Non-darwin or no ``/usr/bin/sandbox-exec``: ``run_script`` raises ``SandboxUnavailable``
(fail closed, the engine refuses to run model code) - with ONE exception: inside the
``planner3d_runner`` container (Linux, ``PLANNER3D_RUNNER_CONTAINER=1`` set by its image)
layer 4 is the container itself (non-root, read-only root, no capabilities, no network,
no secrets in it) plus an address-space rlimit; layers 1, 2, 3 and 5 are the same code.
Shared Service never runs model code in its own processes: it sends the script to that
container (``modules/planner3d/services/runner_client.py``).
"""

from __future__ import annotations

import ast
import json
import os
import resource
import signal
import stat
import subprocess
import sys
import sysconfig
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import psutil

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
RUNNER_FLAG = "PLANNER3D_RUNNER_CONTAINER"
POLL_S = 0.1
NOFILE = 16
ALLOWED_IMPORTS = {"numpy", "math", "trimesh", "manifold3d", "scipy", "json", "itertools", "functools", "collections"}
BANNED_NAMES = {"eval", "exec", "compile", "__import__", "globals", "locals", "vars", "breakpoint", "input", "delattr", "setattr"}
ALLOWED_OPEN_FILES = {"params.json", "model.glb"}


class ScriptRejected(Exception):
    pass


class SandboxUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Limits:
    cpu_s: int = 240
    wall_s: int = 300
    mem_mb: int = 3072
    address_space_mb: int = 3584  # Linux runner only (RLIMIT_AS); the container mem_limit is 4 GB
    file_mb: int = 200
    output_mb: int = 50  # cap on the model.glb the parent reads back
    dir_mb: int = 300  # cap on the total size of the work dir
    max_entries: int = 2000  # cap on the number of files and directories in the work dir


@dataclass
class RunResult:
    ok: bool
    glb: Optional[Path]
    stderr_tail: str
    seconds: float
    reason: Optional[str]  # timeout | cpu | memory | disk | exit | no_output | bad_output
    glb_bytes: Optional[bytes] = None


# ── 1. AST pre-check ────────────────────────────────────────────────────────


def _reject(node: ast.AST, why: str) -> None:
    raise ScriptRejected(f"line {getattr(node, 'lineno', '?')}: {why}")


def _is_str_const(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def check_script(src: str) -> None:
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        raise ScriptRejected(f"syntax error: {exc.msg} (line {exc.lineno})") from exc
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] not in ALLOWED_IMPORTS:
                    _reject(node, f"import of '{alias.name}' is not allowed")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if node.level or root not in ALLOWED_IMPORTS:
                _reject(node, f"import from '{node.module}' is not allowed")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                _reject(node, f"attribute '{node.attr}' is not allowed")
        elif isinstance(node, ast.Name):
            if node.id in BANNED_NAMES or node.id.startswith("__"):
                _reject(node, f"name '{node.id}' is not allowed")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "getattr" and any(_is_str_const(a) and a.value.startswith("__") for a in node.args):
                _reject(node, "getattr on a dunder name is not allowed")
            if node.func.id == "open":
                first = node.args[0] if node.args else None
                if not (_is_str_const(first) and first.value in ALLOWED_OPEN_FILES):
                    _reject(node, "open() is only allowed for params.json and model.glb")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("__") and node.value.endswith("__"):
            _reject(node, "dunder strings are not allowed")
    # a bare reference to open (e.g. passed around) is rejected too
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "open":
            parent_ok = False
            for p in ast.walk(tree):
                if isinstance(p, ast.Call) and p.func is node:
                    parent_ok = True
                    break
            if not parent_ok:
                _reject(node, "open may only be called directly")


# ── availability ────────────────────────────────────────────────────────────


def available() -> bool:
    return sys.platform == "darwin" and os.path.exists(SANDBOX_EXEC)


def container_available() -> bool:
    """True only inside the planner3d_runner image (it sets the flag); never in the
    Shared Service backend or worker containers, which hold secrets."""
    return sys.platform.startswith("linux") and os.environ.get(RUNNER_FLAG) == "1"


# ── 4. sandbox profile ──────────────────────────────────────────────────────

# Every allow line, and why. Anything not listed is denied (deny default), so
# there is no network, no keychain, no mach service and no fork.
PROFILE = """\
(version 1)
(deny default)
; exec the interpreter (the venv symlink) and the framework binary it re-execs inside the base install. No process-fork: a fork bomb cannot start.
(allow process-exec (literal (param "PYEXE")) (subpath (param "PYBASE")))
; path traversal (lstat/stat, realpath) needs metadata only: allowed on the same trees as the read list,
; plus each parent directory of those trees as a literal (no contents of any other path).
(allow file-read-metadata (subpath (param "PYPREFIX")) (subpath (param "PYBASE")) (subpath (param "VENV")) (subpath (param "WORK")) (subpath "/System") (subpath "/usr") (subpath "/private/var/db/dyld"))
(allow file-read-metadata (literal "/") (literal "/private") (literal "/private/var") (literal "/private/var/db") (literal "/dev") (literal "/dev/null") (literal "/dev/urandom"))
(allow file-read-metadata PARENTS)
; the interpreter, its stdlib, site-packages (numpy/trimesh/manifold3d/scipy) and dylibs it links.
(allow file-read* (subpath (param "PYPREFIX")) (subpath (param "PYBASE")) (subpath (param "VENV")))
; system frameworks and libs every Mach-O binary needs (dyld shared cache, libSystem, Accelerate for numpy).
(allow file-read* (subpath "/System") (subpath "/usr/lib") (subpath "/usr/share") (subpath "/private/var/db/dyld"))
; the filesystem root directory itself (getcwd/realpath open "/"; its entries stay unreadable below it).
(allow file-read-data (literal "/"))
; random + null devices (hash seeds, numpy RNG, os.devnull).
(allow file-read* (literal "/dev/null") (literal "/dev/urandom"))
(allow file-write* (literal "/dev/null"))
; the only writable place: the per-job work dir (gen.py, params.json, model.glb, scratch).
(allow file-read* file-write* (subpath (param "WORK")))
; CPython and numpy read cpu/hw facts at import.
(allow sysctl-read)
; a process may signal itself (threads, faulthandler).
(allow signal (target self))
"""


def _real(p: str | Path) -> str:
    return os.path.realpath(str(p))


def _symlink_chain(path: str) -> list[str]:
    """Each hop of a symlinked interpreter path, so exec can resolve it (metadata only)."""
    hops: list[str] = []
    current = path
    for _ in range(16):
        hops.append(current)
        if not os.path.islink(current):
            break
        target = os.readlink(current)
        current = target if os.path.isabs(target) else os.path.join(os.path.dirname(current), target)
        current = os.path.normpath(current)
    return hops


def _profile_for(work: Path) -> tuple[list[str], str]:
    """``-D`` arguments plus the profile text with metadata allowed on each parent directory (literal)."""
    args = _profile_params(work)
    paths = [a.split("=", 1)[1] for a in args if "=" in a and not a == "-D"]
    paths += _symlink_chain(sys.executable) + [sys.base_prefix, sys.prefix]
    parents: list[str] = []
    for raw in paths:
        for parent in [Path(raw), *Path(raw).parents]:
            if str(parent) not in parents and str(parent) != "/":
                parents.append(str(parent))
    for i, parent in enumerate(parents):
        args += ["-D", f"PARENT{i}={parent}"]
    # a framework build (Homebrew) stats files beside Versions/<n> in its install root (metadata only)
    base = _real(sys.base_prefix)
    root = base.split("/Frameworks/Python.framework/")[0] if "/Frameworks/Python.framework/" in base else base
    args += ["-D", f"PYROOT={root}"]
    lines = "".join(f' (literal (param "PARENT{i}"))' for i in range(len(parents)))
    text = PROFILE.replace("(allow file-read-metadata PARENTS)", f'(allow file-read-metadata (subpath (param "PYROOT")){lines})')
    return args, text


def _profile_params(work: Path) -> list[str]:
    exe = sys.executable
    prefix = _real(sys.prefix)
    base = _real(sys.base_prefix)
    venv = prefix
    params = {
        "PYEXE": exe,
        "PYREAL": _real(exe),
        "PYPREFIX": prefix,
        "PYBASE": base,
        "VENV": venv,
        "WORK": _real(work),
    }
    out: list[str] = []
    for k, v in params.items():
        out += ["-D", f"{k}={v}"]
    return out


# CPython itself injects LC_CTYPE (locale coercion) into an empty environment at start-up;
# clear it so the script sees a truly empty os.environ, then run gen.py as __main__.
BOOTSTRAP = "import os, runpy; os.environ.clear(); runpy.run_path('gen.py', run_name='__main__')"
# Linux runner: RLIMIT_NPROC counts threads, so the BLAS pools stay single-threaded (set after
# the clear, before gen.py imports numpy; these are the only variables the script sees).
CONTAINER_BOOTSTRAP = (
    "import os, runpy; os.environ.clear(); "
    "os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1'); "
    "runpy.run_path('gen.py', run_name='__main__')"
)


# ── 3. rlimits (run in the child between fork and exec) ─────────────────────


def _child_limits(limits: Limits, address_space: bool = False):
    def apply() -> None:
        mb = 1024 * 1024
        if address_space:  # Linux runner: a hard ceiling below the container's 4 GB, on top of the RSS poll
            cap = limits.address_space_mb * mb
            resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
        resource.setrlimit(resource.RLIMIT_CPU, (limits.cpu_s, limits.cpu_s + 5))
        # Residual bound: a file that is deleted while still open keeps its blocks until the process
        # is killed, so the most such data is NOFILE x FSIZE. The group is killed on every exit path.
        fsize = min(limits.file_mb, limits.output_mb + 14) * mb
        resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
        resource.setrlimit(resource.RLIMIT_NOFILE, (NOFILE, NOFILE))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        try:
            resource.setrlimit(resource.RLIMIT_NPROC, (8, 8))
        except (ValueError, OSError):
            pass

    return apply


# ── 2/5. run + monitor ──────────────────────────────────────────────────────


def _group_rss_mb(pid: int) -> float:
    try:
        root = psutil.Process(pid)
        procs = [root, *root.children(recursive=True)]
    except psutil.Error:
        return 0.0
    total = 0
    for p in procs:
        try:
            total += p.memory_info().rss
        except psutil.Error:
            continue
    return total / (1024 * 1024)


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        pass


def scan_dir(path: Path) -> tuple[int, int]:
    """(total bytes of the regular files, number of entries) under ``path``; links are not followed."""
    total = entries = 0
    stack = [str(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for entry in it:
                    entries += 1
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(entry.path)
                    else:
                        total += st.st_size
        except OSError:
            continue
    return total, entries


def dir_size_bytes(path: Path) -> int:
    return scan_dir(path)[0]


def _over_disk(work: Path, limits: Limits) -> bool:
    size, entries = scan_dir(work)
    return size > limits.dir_mb * 1024 * 1024 or entries > limits.max_entries


def read_regular_file(path: Path, cap_bytes: int) -> Optional[bytes]:
    """The bytes of ``path`` when it is a regular, unlinked file within ``cap_bytes``; else None.
    Opened without following links and checked again on the open descriptor, read once."""
    try:
        before = os.lstat(path)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > cap_bytes:
            return None
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        after = os.fstat(fd)
        if not stat.S_ISREG(after.st_mode) or after.st_nlink != 1 or after.st_size > cap_bytes:
            return None
        if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
            return None
        data = os.read(fd, cap_bytes + 1)
        chunks = [data]
        while data and sum(map(len, chunks)) <= cap_bytes:
            data = os.read(fd, 1 << 20)
            chunks.append(data)
        out = b"".join(chunks)
        return out if len(out) <= cap_bytes else None
    finally:
        os.close(fd)


def run_script(src: str, work_dir: Path, limits: Limits, check: bool = True) -> RunResult:
    if check:
        check_script(src)  # pure: writes nothing, runs nothing
    in_container = False
    if not available():
        if not container_available():
            raise SandboxUnavailable("the script sandbox is not available; model code is never run unsandboxed")
        in_container = True
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    (work / "gen.py").write_text(src, encoding="utf-8")
    (work / "params.json").write_text(json.dumps(_read_params(work)), encoding="utf-8")
    glb = work / "model.glb"
    glb.unlink(missing_ok=True)

    if in_container:
        cmd = [sys.executable, "-I", "-c", CONTAINER_BOOTSTRAP]
    else:
        args, profile = _profile_for(work)
        cmd = [SANDBOX_EXEC, *args, "-p", profile, sys.executable, "-I", "-c", BOOTSTRAP]
    started = time.monotonic()
    reason: Optional[str] = None
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(
            cmd,
            cwd=str(work),
            env={},  # truly empty: nothing (API key included) leaks into the child
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=err,
            start_new_session=True,
            preexec_fn=_child_limits(limits, address_space=in_container),
        )
        try:
            while proc.poll() is None:
                if time.monotonic() - started > limits.wall_s:
                    reason = "timeout"
                elif _group_rss_mb(proc.pid) > limits.mem_mb:
                    reason = "memory"
                elif _over_disk(work, limits):
                    reason = "disk"
                if reason:
                    _kill_group(proc)
                    break
                time.sleep(POLL_S)
        finally:
            if proc.poll() is None:
                _kill_group(proc)
        seconds = time.monotonic() - started
        err.seek(0, os.SEEK_END)
        size = err.tell()
        err.seek(max(0, size - 2000))
        tail = err.read().decode("utf-8", "replace")
    # whatever the child left behind must not outlive it
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass

    if reason is None and _over_disk(work, limits):
        reason = "disk"
    if reason is None:
        code = proc.returncode
        if code == -signal.SIGXCPU or code == -signal.SIGKILL:
            reason = "cpu"
        elif code != 0:
            reason = "exit"
        elif not os.path.lexists(glb):
            reason = "no_output"
    data: Optional[bytes] = None
    if reason is None:
        data = read_regular_file(glb, limits.output_mb * 1024 * 1024)
        if data is None:
            reason = "bad_output"
        elif not data:
            reason = "no_output"
    if reason:
        return RunResult(False, None, tail, seconds, reason)
    return RunResult(True, glb, tail, seconds, None, glb_bytes=data)


def _read_params(work: Path) -> dict:
    """The engine writes ``inputs.json`` beside; here params come from an optional
    ``params.json`` already placed by the caller, else an empty object."""
    existing = work / "params.json"
    if existing.exists():
        try:
            return json.loads(existing.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    return {}
