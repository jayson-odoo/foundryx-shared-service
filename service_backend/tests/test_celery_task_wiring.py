"""Every Celery task defined in the code is registered on a worker that
docker-compose runs, routed to a queue that worker reads.

A task can be defined, and even enqueued by the API, while no worker ever
runs it: its module is never imported by the worker's ``-A`` app (the worker
does not know the task), or it is routed to a queue no worker reads (the
message waits forever). Both happened: ``imports.validate`` / ``imports.commit``
were not imported by the workflow worker, and ``payments.process_webhook``
sat on its own Celery app's default ``celery`` queue.

Each worker app is loaded in a fresh interpreter, the way ``celery -A <app>``
loads it, so a task that only the API process happens to import does not
count.

Scope: the queue checked is the task's route (``task_routes`` or the app's
default queue). A per-call ``apply_async(queue=...)`` override is not seen;
today ``jobs.run`` uses one for the ``stt`` and ``bots`` job types, whose
workers run on a separate pilot host.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

BACKEND = Path(__file__).resolve().parents[1]
COMPOSE_PATH = BACKEND.parent / "docker-compose.yml"

# Queues served by a worker that docker-compose does not run, with the reason.
OFF_COMPOSE_QUEUES = {
    # The meeting bot fleet runs on a separate pilot host (docker-compose.yml,
    # the commented `worker_bots` service).
    ("modules.meetings.worker", "bots"),
}

# ``@app.task(...)`` and a bare ``@app.task`` (which then has no name and fails).
_TASK_DECORATOR = re.compile(r"@\w+\.task\b(?:\((.*?)\))?\s*\ndef ", re.S)
_TASK_NAME = re.compile(r"""name\s*=\s*["']([^"']+)["']""")

_PROBE = """
import importlib, json, sys
app = importlib.import_module(sys.argv[1]).celery_app
tasks = {}
for name in sorted(app.tasks):
    if name.startswith("celery."):
        continue
    queue = app.amqp.router.route({}, name, args=(), kwargs={}).get("queue")
    tasks[name] = getattr(queue, "name", queue)
print("PROBE" + json.dumps(tasks))
"""


def _compose_workers():
    """``{app module: set of queues}`` for every Celery worker docker-compose runs."""
    with open(COMPOSE_PATH) as f:
        services = yaml.safe_load(f)["services"]
    workers = {}
    for service in services.values():
        command = service.get("command")
        if not isinstance(command, list) or command[:1] != ["celery"] or "worker" not in command:
            continue
        app = command[command.index("-A") + 1]
        queues = command[command.index("-Q") + 1].split(",") if "-Q" in command else ["celery"]
        workers.setdefault(app, set()).update(queues)
    for app, queue in OFF_COMPOSE_QUEUES:
        workers.setdefault(app, set()).add(queue)
    return workers


def _defined_task_names():
    names = {}
    for root in ("app", "modules"):
        for path in (BACKEND / root).rglob("*.py"):
            for args in _TASK_DECORATOR.findall(path.read_text(encoding="utf-8")):
                match = _TASK_NAME.search(args or "")
                assert match, f"{path.relative_to(BACKEND)}: a Celery task without an explicit name="
                names[match.group(1)] = str(path.relative_to(BACKEND))
    return names


def _registered(app_module):
    """Tasks the worker app knows when loaded alone, with the queue each routes to."""
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, app_module],
        cwd=BACKEND, env={**os.environ, "PYTHONPATH": str(BACKEND)},
        capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    line = next(l for l in result.stdout.splitlines() if l.startswith("PROBE"))
    return json.loads(line[len("PROBE"):])


@pytest.fixture(scope="module")
def served():
    """``{task name: [(app, queue)]}`` for tasks a running worker would execute."""
    out = {}
    for app, queues in _compose_workers().items():
        for name, queue in _registered(app).items():
            if queue in queues:
                out.setdefault(name, []).append((app, queue))
    return out


def test_the_scan_finds_the_known_tasks():
    names = _defined_task_names()
    for expected in ("workflows.run_workflow", "jobs.run", "omnichannel.send_message",
                     "imports.validate", "imports.commit", "payments.process_webhook"):
        assert expected in names


@pytest.mark.parametrize("name", sorted(_defined_task_names()))
def test_every_task_has_a_worker_that_reads_its_queue(name, served):
    assert name in served, (
        f"{name} ({_defined_task_names()[name]}) is never run: no docker-compose worker "
        "registers it on a queue that worker reads"
    )
