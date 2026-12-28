"""SHARED-SERVICE-2 guards: what worked before the lane and must go on working.

Every test here is green on main without the lane's changes, and after them."""
import csv
import io

import pytest

from modules.autocount.models import RUN_MODE_INCREMENTAL, RUN_MODE_MANUAL, RUN_MODE_RECONCILE
from tests.test_autocount_bulk_load import (  # noqa: F401
    DB_NAME,
    _config_row,
    _insert_rows,
    _make_rig,
    _rows,
    _run,
    _run_row,
    consumer,
)
from tests.test_autocount_full_read_and_no_change_column import _sent, _waiting
from tests.test_connection_refusal_names_the_field import URL, _smtp, h  # noqa: F401


# ── AutoCount runs (F633, F634) ──────────────────────────────────────────────


@pytest.mark.parametrize("mode", [RUN_MODE_INCREMENTAL, RUN_MODE_MANUAL, RUN_MODE_RECONCILE])
@pytest.mark.parametrize("change_column", [True, False])
def test_a_run_delivers_every_record_and_leaves_none_waiting(session_factory, consumer, mode, change_column):  # noqa: F811
    company_id, _connection, engine = _make_rig(session_factory)
    db = session_factory()
    if not change_column:
        config = _config_row(db, company_id)
        config.source_config = {**config.source_config, "watermarkColumn": None}
        db.commit()
    _insert_rows(engine, _rows(4))

    _run(db, company_id, mode)

    assert _sent(consumer) == {f"{DB_NAME}:300-B000{n}": 1 for n in range(4)}
    assert _waiting(db, company_id) == 0
    db.close()


def test_a_changed_and_a_new_record_reach_the_consumer(session_factory, consumer):  # noqa: F811
    company_id, _connection, engine = _make_rig(session_factory)
    db = session_factory()
    config = _config_row(db, company_id)
    config.source_config = {**config.source_config, "watermarkColumn": None}
    db.commit()
    rows = _rows(3)
    _insert_rows(engine, rows[:2])
    _run(db, company_id, RUN_MODE_INCREMENTAL)
    consumer.requests.clear()
    with engine.begin() as conn:
        conn.exec_driver_sql("UPDATE debtor SET company_name = 'New' WHERE acc_no = '300-B0001'")
    _insert_rows(engine, rows[2:])

    _run(db, company_id, RUN_MODE_INCREMENTAL)

    assert {f"{DB_NAME}:300-B0001", f"{DB_NAME}:300-B0002"} <= set(_sent(consumer))
    assert "New" in str(consumer.requests)
    db.close()


# ── Integrations (F584, F585) ────────────────────────────────────────────────


def test_a_refused_save_keeps_its_status_and_its_plain_sentence(client, h):  # noqa: F811
    refused = client.post(URL, json=_smtp("10.0.0.1"), headers=h)
    assert (refused.status_code, type(refused.json()["detail"])) == (422, str)
    unknown = client.post(URL, json={**_smtp(), "provider": "nope"}, headers=h)
    assert (unknown.status_code, unknown.json()["detail"]) == (422, 'Unknown provider "nope".')

    made = client.post(URL, json=_smtp(), headers=h)
    assert made.status_code == 201
    second = client.post(URL, json=_smtp(), headers=h)
    assert second.status_code == 409
    assert '("Mail") already exists' in second.json()["detail"]

    saved = client.patch(f"{URL}/{made.json()['id']}", json={"name": "Post"}, headers=h)
    assert (saved.status_code, saved.json()["name"]) == (200, "Post")


def test_the_export_keeps_its_rows_columns_and_order(client, h):  # noqa: F811
    client.post(URL, json=_smtp(), headers=h)
    res = client.get(f"{URL}/export?columns=name,provider,status,lastTestedAt,created", headers=h)
    assert res.status_code == 200
    head, *rows = csv.reader(io.StringIO(res.text))
    assert head[:3] == ["Name", "Provider", "Status"] and len(head) == 5
    assert [r[0] for r in rows] == [c["name"] for c in client.get(URL, headers=h).json()["data"]]
    assert all(len(r) == 5 and r[4] for r in rows)
