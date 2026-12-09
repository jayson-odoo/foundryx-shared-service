"""SS-KNOCKOFFS-NULL-KEY item 2b - a run whose consumer push partly failed must
not read as plain Success.

The run row already stores ``requests`` / ``requests_failed`` (chunk POSTs this
run made / that failed). The task view now carries the LAST finished run's two
counts (``lastRunRequests`` / ``lastRunRequestsFailed``) so the Activate tab
can say "Delivered with errors (N of M sends failed)" instead of a bare
"Last run failed"; the Runs list derives the same label from the run row. The
stored outcome stays ``SUCCESS`` (alert / health counting unchanged). All
values are fake.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.models import DEFAULT_TENANT_ID
from modules.autocount.models import RUN_SUCCESS, AcSyncRun
from modules.autocount.services.etl_service import EtlService

from tests.test_autocount_gl_journal_lines_prefixes import _company, _config, db  # noqa: F401

ENTITY = "ar_outstanding"


def _run(db, company, *, requests, failed, minutes_ago, outcome=RUN_SUCCESS, entity=ENTITY):  # noqa: F811
    now = datetime.now(timezone.utc)
    row = AcSyncRun(
        tenant_id=DEFAULT_TENANT_ID, company_id=company.id, entity_type=entity,
        outcome=outcome, requests=requests, requests_failed=failed,
        started_at=now - timedelta(minutes=minutes_ago + 1),
        finished_at=now - timedelta(minutes=minutes_ago),
    )
    db.add(row)
    db.commit()


def _view(db, company):  # noqa: F811
    return EtlService(db).get_task(DEFAULT_TENANT_ID, company.id, ENTITY)


def test_the_task_carries_the_last_runs_send_counts(db):  # noqa: F811
    company = _company(db, "FAKE_DB_LRD_A")
    _config(db, company, entity_type=ENTITY)
    _run(db, company, requests=5, failed=0, minutes_ago=30)
    _run(db, company, requests=3, failed=1, minutes_ago=5)
    view = _view(db, company)
    assert (view.last_run_requests, view.last_run_requests_failed) == (3, 1)


def test_an_unfinished_or_skipped_run_is_not_the_last_run(db):  # noqa: F811
    company = _company(db, "FAKE_DB_LRD_B")
    _config(db, company, entity_type=ENTITY)
    _run(db, company, requests=4, failed=4, minutes_ago=20)
    _run(db, company, requests=None, failed=None, minutes_ago=1, outcome=None)  # skipped tick
    db.add(AcSyncRun(tenant_id=DEFAULT_TENANT_ID, company_id=company.id, entity_type=ENTITY))
    db.commit()
    view = _view(db, company)
    assert (view.last_run_requests, view.last_run_requests_failed) == (4, 4)


def test_other_entities_and_no_runs_give_none(db):  # noqa: F811
    company = _company(db, "FAKE_DB_LRD_C")
    _config(db, company, entity_type=ENTITY)
    _run(db, company, requests=2, failed=2, minutes_ago=1, entity="invoice")
    view = _view(db, company)
    assert (view.last_run_requests, view.last_run_requests_failed) == (None, None)


def test_the_wire_carries_both_counts():
    from modules.autocount.schemas import EtlTaskResponse

    fields = EtlTaskResponse.model_fields
    assert "lastRunRequests" in fields and "lastRunRequestsFailed" in fields
