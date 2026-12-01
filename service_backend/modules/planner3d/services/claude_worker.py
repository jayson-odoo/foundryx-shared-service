"""The Claude 3D engine run inside Shared Service (SS-PLANNER3D-CLAUDE-WORKER).

A beat tick (``planner3d.claude_due``, `planner3d` Celery queue, one job at a time)
calls ``run_next``: it claims the oldest queued ``engine=claude`` model job through the
SAME ``job_service.claim`` the Mac pull worker uses (worker name ``ss-claude``), runs the
shared ``planner3d_engine`` loop and hands the candidates to the same ``put_output`` /
``finish`` path, so leases, requeue, cancel and ``model.candidates_ready`` behave exactly
as for a pull worker.

Where things run:
- Claude API calls, GLB measuring and rendering: this process.
- The script Claude wrote: the planner3d_runner container (``runner_client``), never here.

Spend: every API call's cost is written to ``p3_job.cost_usd`` / ``usage_json`` as it
returns. Before every call the job total is checked against the tenant's per-job cap and
the month total (all Claude jobs created this calendar month UTC) against the monthly cap.
"""

from __future__ import annotations

import logging
import os
import socket
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from sqlalchemy import update
from sqlalchemy.orm import Session

from planner3d_engine.claude_procedural import ClaudeProceduralEngine, EngineFailure
from planner3d_engine.routing import DEFAULT_PATH, Routing

from .. import schemas
from ..models import ENGINE_CLAUDE, KIND_MODEL, P3Job
from ..repositories import job_repository as repo
from . import job_service, runner_client, settings_service
from .errors import P3Error

logger = logging.getLogger(__name__)

# One name per process: lease checks compare worker_name, so two worker_planner3d
# processes (blue/green overlap) must never pass each other's heartbeat / finish.
WORKER_NAME = f"ss-claude:{socket.gethostname()[:40]}:{os.getpid()}"
HEARTBEAT_S = 60.0

# Plain-words failure messages (behaviour card). The engine's own text is kept for
# generation_failed only (it names how many versions worked).
MESSAGES = {
    "no_connection": "No Anthropic connection is set for Planner 3D.",
    "no_api_key": "The Anthropic key was refused. Check the Anthropic connection.",
    "runner_unavailable": "The 3D script runner is not reachable. Try again later.",
    "worker_failed": "The Claude engine stopped unexpectedly. Try again.",
    "timeout": "The model took too long to build. Try again.",
}


def make_client(api_key: str) -> Any:
    """The Anthropic client (tests replace this with a fake; nothing real is called)."""
    import anthropic

    return anthropic.Anthropic(api_key=api_key, max_retries=2)


def _session_factory() -> Callable[[], Session]:
    import app.database as database

    return database.SessionLocal


class JobLedger:
    """The engine's ledger for ONE job: ``append`` adds a call's cost to the job row
    (own short session, committed at once so the month total sees in-flight spend);
    ``total_usd`` is this job's spend so far."""

    def __init__(self, session_factory: Callable[[], Session], job_id: str, cost_usd: Optional[float] = None, usage: Optional[dict] = None):
        """Seeded from the job row: a requeued job keeps the spend of its earlier attempt
        (month total and per-job cap both count it)."""
        self._sf = session_factory
        self.job_id = job_id
        self.usd = float(cost_usd or 0.0)
        self.usage = {"calls": 0, "inputTokens": 0, "outputTokens": 0, "cacheReadTokens": 0, "cacheCreationTokens": 0, "model": None}
        if isinstance(usage, dict):
            self.usage.update({k: v for k, v in usage.items() if k in self.usage})

    def total_usd(self) -> float:
        return self.usd

    def append(self, entry: dict) -> None:
        self.usd += float(entry.get("usd") or 0.0)
        self.usage["calls"] += 1
        for k in ("inputTokens", "outputTokens", "cacheReadTokens", "cacheCreationTokens"):
            self.usage[k] += int(entry.get(k) or 0)
        self.usage["model"] = entry.get("model")
        db = self._sf()
        try:
            db.execute(
                update(P3Job)
                .where(P3Job.id == self.job_id)
                .values(cost_usd=round(self.usd, 6), usage_json=dict(self.usage))
            )
            db.commit()
        except Exception:  # noqa: BLE001 - a lost cost write must not kill the run; the cap still holds in memory
            logger.exception("planner3d: could not record spend for job %s", self.job_id)
            db.rollback()
        finally:
            db.close()


class _Heartbeat:
    """Keeps the lease while the engine runs; notices a cancel or a lost lease."""

    def __init__(self, session_factory: Callable[[], Session], job_id: str, every_s: float = HEARTBEAT_S):
        self._sf = session_factory
        self._job_id = job_id
        self._every = every_s
        self._stop = threading.Event()
        self.cancelled = threading.Event()
        self._thread = threading.Thread(target=self._loop, name=f"p3-heartbeat-{job_id[:8]}", daemon=True)

    def start(self) -> "_Heartbeat":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(5)

    def beat(self) -> None:
        db = self._sf()
        try:
            job_service.heartbeat(db, WORKER_NAME, self._job_id, None)
        except P3Error:  # 409 cancelled / 404 lease lost (requeued): either way, stop
            self.cancelled.set()
        except Exception:  # noqa: BLE001 - a DB blip is retried on the next beat
            logger.warning("planner3d heartbeat failed for job %s", self._job_id)
            db.rollback()
        finally:
            db.close()

    def _loop(self) -> None:
        while not self._stop.wait(self._every):
            self.beat()


def _fail(db: Session, job_id: str, code: str, message: str) -> None:
    try:
        job_service.finish(db, WORKER_NAME, job_id, "failed", schemas.FinishError(code=code, message=message[:200]), None, None)
    except P3Error:  # cancelled or requeued meanwhile: nothing to finish
        db.rollback()


def _spend_check(db_factory: Callable[[], Session], tenant_id: str, job_id: str, eff: settings_service.Effective):
    def check(ledger: JobLedger, routing: Routing) -> Optional[tuple]:
        if ledger.total_usd() >= eff.job_cap_usd:
            return "job_cap", f"This job reached its spend cap of US${eff.job_cap_usd:.2f}."
        db = db_factory()
        try:
            month = settings_service.monthly_spent(db, tenant_id, exclude_job_id=job_id) + ledger.total_usd()
        finally:
            db.close()
        if month >= eff.monthly_cap_usd:
            return "monthly_cap", f"The monthly spend cap of US${eff.monthly_cap_usd:.2f} is reached."
        return None

    return check


def run_next(db: Session, session_factory: Optional[Callable[[], Session]] = None) -> Optional[str]:
    """Claim and run at most one queued Claude model job. Returns its id, or None when idle."""
    sf = session_factory or _session_factory()
    got = job_service.claim(db, WORKER_NAME, [KIND_MODEL], ENGINE_CLAUDE)
    if got is None:
        return None
    job_id = got.jobId
    try:
        _run(db, sf, job_id, got)
    except Exception:  # noqa: BLE001 - never leave a claimed job running on an unexpected error
        logger.exception("planner3d claude job %s failed unexpectedly", job_id)
        db.rollback()
        _fail(db, job_id, "worker_failed", MESSAGES["worker_failed"])
    return job_id


def _run(db: Session, sf: Callable[[], Session], job_id: str, got: schemas.ClaimResponse) -> None:
    job = repo.get_by_id(db, job_id)
    tenant_id = job.tenant_id
    eff = settings_service.effective(db, tenant_id)

    # monthly cap first: an over-cap month starts nothing (and spends nothing)
    if settings_service.monthly_spent(db, tenant_id, exclude_job_id=job_id) >= eff.monthly_cap_usd:
        _fail(db, job_id, "monthly_cap", f"The monthly spend cap of US${eff.monthly_cap_usd:.2f} is reached.")
        return
    if not eff.anthropic_connection_id:
        _fail(db, job_id, "no_api_key", MESSAGES["no_connection"])
        return
    key = settings_service.anthropic_key(db, tenant_id)
    if not key:
        _fail(db, job_id, "no_api_key", MESSAGES["no_connection"])
        return

    ledger = JobLedger(sf, job_id, job.cost_usd, job.usage_json)
    heartbeat = _Heartbeat(sf, job_id).start()

    def checkpoint() -> None:
        # Cooperative cancel: re-read the job (and renew the lease) before every paid
        # call, so a cancel stops the spend at the next call, not at the next timer beat.
        heartbeat.beat()
        if heartbeat.cancelled.is_set():
            raise EngineFailure("cancelled", "The job was cancelled.")

    engine = ClaudeProceduralEngine(
        routing=Routing.load(DEFAULT_PATH),
        ledger=ledger,
        run_script=runner_client.run_script,
        client_factory=lambda: make_client(key),
        spend_check=_spend_check(sf, tenant_id, job_id, eff),
        checkpoint=checkpoint,
    )
    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="p3claude-") as tmp:
            work = Path(tmp)
            inputs = {}
            for item in got.inputs:
                data, _mime = job_service.input_bytes(db, WORKER_NAME, job_id, item.name)
                path = work / "in" / Path(item.name).name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(data)
                inputs[path.name] = str(path)
            params = dict(got.params or {})
            params["_jobId"] = job_id
            out = work / "out"
            out.mkdir()
            # end the read transaction: nothing may hold locks on p3_job / settings /
            # connections for the 10-50 minutes the engine runs
            db.commit()
            try:
                produced = engine.run(KIND_MODEL, inputs, params, out)
            except EngineFailure as exc:
                heartbeat.stop()
                if exc.code == "cancelled" or heartbeat.cancelled.is_set():
                    return  # cancelled / lease lost: the job is not ours to finish
                code, message = _failure(exc)
                _fail(db, job_id, code, message)
                return
            heartbeat.stop()
            if heartbeat.cancelled.is_set():
                return
            for name, role in produced:
                job_service.put_output(db, WORKER_NAME, job_id, name, role, (out / name).read_bytes())
        job_service.finish(db, WORKER_NAME, job_id, "succeeded", None, None, None)
        logger.info("planner3d claude job %s done in %.0fs, US$%.2f", job_id, time.monotonic() - started, ledger.usd)
    except P3Error as exc:
        # put_output / finish refused: cancelled or requeued meanwhile, or an output the
        # server would not take (that one fails the job with its own reason)
        db.rollback()
        if exc.status_code in (404, 409):
            return
        _fail(db, job_id, exc.code, exc.message)
    except Exception as exc:
        if type(exc).__name__ != "SoftTimeLimitExceeded":
            raise
        db.rollback()
        heartbeat.stop()
        if not heartbeat.cancelled.is_set():
            _fail(db, job_id, "timeout", MESSAGES["timeout"])
        return
    finally:
        heartbeat.stop()


def _failure(exc: EngineFailure) -> tuple[str, str]:
    text = str(exc).split(": ", 1)[-1]
    if exc.code == "sandbox_unavailable":
        return "runner_unavailable", MESSAGES["runner_unavailable"]
    if exc.code == "no_api_key":
        return "no_api_key", MESSAGES["no_api_key"]
    if exc.code in ("job_cap", "monthly_cap"):
        return exc.code, text
    if exc.code == "generation_failed":
        # "N of M versions produced a model; last error: <script stderr>" -> the plain first half
        head = text.split("; last error", 1)[0]
        return "generation_failed", f"Only {head}." if head and head[0].isdigit() else "No usable model was produced."
    return exc.code, text[:200]
