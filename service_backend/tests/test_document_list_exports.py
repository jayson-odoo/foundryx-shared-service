"""The Document types and Shared links files hold what the screen holds: the
rows asked for, the columns asked for, its words, and dd/mm/yyyy dates. A job
writes them and My downloads hands them over, so a long list never runs inside
the request (standing rule BD5)."""
import csv
import io
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import event

from app.jobs.service import JobService
from app.models.background_job import JOB_FAILED, JOB_RUNNING, BackgroundJob
from app.models.document import AttachmentType, DownloadJob, FileShare
from app.models.tenant import Tenant
from app.models.user import User
from app.services import list_export_service, storage
from tests.conftest import ACTIVE_EMAIL
from tests.test_foss26_file_outputs import _admin
from tests.test_job_reads import _user

TYPES, SHARES = "/documents/types/export", "/documents/shares/export"


@pytest.fixture
def h(client):
    return _admin(client)


def _ask(client, h, url, columns="", ids="", **body):
    asked = {"columns": [c for c in columns.split(",") if c], "ids": [i for i in ids.split(",") if i], **body}
    return client.post(url, json=asked, headers=h)


def _file(client, h, url, **asked):
    res = _ask(client, h, url, **asked)
    assert res.status_code == 202, res.text
    res = client.get(f"/documents/download-jobs/{res.json()['id']}/content", headers=h)
    assert res.status_code == 200, res.text
    assert res.headers["content-type"].startswith("text/csv")
    return list(csv.reader(io.StringIO(res.text)))


def _type(client, h, name, **body):
    res = client.post("/documents/types", json={"name": name, "allowedExts": [], "maxMb": None, **body}, headers=h)
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _share(client, h, name, access="restricted"):
    folder = client.post("/documents/folders", json={"name": name, "parentId": None}, headers=h).json()
    made = client.post("/documents/shares/ensure", json={"targetKind": "folder", "targetId": folder["id"]}, headers=h)
    assert made.status_code == 200, made.text
    share = made.json()["id"]
    if access != "restricted":
        assert client.patch(f"/documents/shares/{share}", json={"generalAccess": access}, headers=h).status_code == 200
    return share


def test_types_file_holds_the_ticked_rows_and_columns(client, h):
    _type(client, h, "Zz one")
    two = _type(client, h, "Zz two", allowedExts=["pdf", "docx"], maxMb=5)
    three = _type(client, h, "Zz three")
    assert _file(client, h, TYPES, columns="maxMb,name", ids=f"{two},{three}", sortBy="name", sortDir="desc") == [
        ["Max size", "Name"], ["5 MB", "Zz two"], ["Tenant default", "Zz three"],
    ]
    assert _file(client, h, TYPES, columns="allowedExts,fileCount", ids=two) == [["Allowed types", "Files"], ["pdf, docx", "0"]]


def test_types_file_follows_the_search(client, h):
    _type(client, h, "Zz contract")
    _type(client, h, "Zz other", description="old contract")
    _type(client, h, "Zz photo")
    assert _file(client, h, TYPES, columns="name", search="contract") == [["Name"], ["Zz contract"], ["Zz other"]]


def test_shares_file_holds_the_ticked_rows_and_columns_in_the_words_of_the_screen(client, h):
    one, _two = _share(client, h, "Zz one", "workspace"), _share(client, h, "Zz two")
    assert _file(client, h, SHARES, columns="target,access,capability,expiry", ids=one) == [
        ["Target", "General access", "Access", "Expiry"], ["Zz one", "Workspace", "View", "Never"],
    ]


def test_shares_file_follows_the_search_and_the_view(client, h):
    _share(client, h, "Zz one", "workspace")
    gone = _share(client, h, "Zz two")
    assert _file(client, h, SHARES, columns="target", search="workspace") == [["Target"], ["Zz one"]]
    client.post("/documents/shares/revoke", json={"ids": [gone]}, headers=h)
    assert _file(client, h, SHARES, columns="target", segment="revoked") == [["Target"], ["Zz two"]]


def test_shares_file_writes_dates_as_days_in_the_readers_zone(client, h, session_factory):
    db = session_factory()
    share = db.get(FileShare, _share(client, h, "Zz one"))
    share.created_at = datetime(2026, 1, 31, 16, 5, tzinfo=timezone.utc)
    # Ends when 31 March ends in Kuala Lumpur: the last day it works is the 31st.
    share.expires_at = datetime(2026, 3, 31, 16, 0, tzinfo=timezone.utc)
    db.commit()
    asked = {"columns": "createdAt,expiry", "ids": share.id}
    assert _file(client, h, SHARES, **asked, timezone="Asia/Kuala_Lumpur")[1][0] == "01/02/2026"
    assert _file(client, h, SHARES, **asked, timezone="Asia/Kuala_Lumpur")[1][1].startswith("31/03/2026")
    # No zone, or one that does not exist: the person's own setting, then UTC.
    assert _file(client, h, SHARES, **asked, timezone="No/Where")[1][0] == "31/01/2026"
    db.query(User).filter(User.email == ACTIVE_EMAIL).update({"timezone": "Asia/Kuala_Lumpur"})
    share.expires_at = datetime(2020, 3, 31, 16, 0, tzinfo=timezone.utc)
    db.commit()
    assert _file(client, h, SHARES, **asked)[1] == ["01/02/2026", "31/03/2020 (expired)"]


def test_the_id_of_another_tenants_row_brings_nothing(client, h, session_factory):
    db = session_factory()
    other = db.query(Tenant).filter(Tenant.slug == "platform").one()
    theirs = AttachmentType(tenant_id=other.id, name="Zz theirs", allowed_exts_json=[])
    link = db.get(FileShare, _share(client, h, "Zz one"))
    link.tenant_id = other.id
    db.add(theirs)
    db.commit()
    assert _file(client, h, TYPES, columns="name", ids=theirs.id) == [["Name"]]
    assert _file(client, h, SHARES, columns="target", ids=link.id) == [["Target"]]


def test_ticked_rows_stay_in_the_file_when_the_search_has_moved_on(client, h):
    kept, link = _type(client, h, "Zz one"), _share(client, h, "Zz one")
    assert _file(client, h, TYPES, columns="name", ids=kept, search="nothing like it") == [["Name"], ["Zz one"]]
    assert _file(client, h, SHARES, columns="target", ids=link, search="nothing like it") == [["Target"], ["Zz one"]]


def test_a_file_without_a_column_choice_holds_every_column(client, h):
    assert _file(client, h, TYPES)[0] == ["Name", "Description", "Allowed types", "Max size", "Files"]
    assert _file(client, h, SHARES)[0] == ["Target", "General access", "Access", "Created by", "Expiry", "Created"]


def test_a_ticked_link_revoked_meanwhile_stays_in_the_file(client, h):
    link = _share(client, h, "Zz one")
    client.post("/documents/shares/revoke", json={"ids": [link]}, headers=h)
    assert _file(client, h, SHARES, columns="target", ids=link) == [["Target"], ["Zz one"]]


def test_the_request_only_starts_the_job_and_my_downloads_lists_the_file(client, h, monkeypatch):
    started = []
    monkeypatch.setattr(JobService, "enqueue", lambda self, job_id: started.append(job_id))
    res = _ask(client, h, TYPES, columns="name")
    assert res.status_code == 202, res.text
    job = res.json()
    assert (job["id"], job["filename"], job["status"], job["readyAt"]) == (started[0], "document-types.csv", "pending", None)
    assert client.get("/documents/download-jobs", headers=h).json()[0]["id"] == job["id"]
    assert client.get(f"/documents/download-jobs/{job['id']}/content", headers=h).status_code == 409


def test_a_long_list_is_written_in_batches_with_the_same_queries_per_batch(client, h, session_factory, monkeypatch):
    monkeypatch.setattr(list_export_service, "BATCH_ROWS", 50)
    engine = session_factory().get_bind()

    def statements(url, columns):
        seen = []
        listen = lambda *_a: seen.append(1)  # noqa: E731
        event.listen(engine, "before_cursor_execute", listen)
        try:
            rows = _file(client, h, url, columns=columns)
        finally:
            event.remove(engine, "before_cursor_execute", listen)
        return len(rows), len(seen)

    for url, columns, make in (
        (TYPES, "name,fileCount", _type), (SHARES, "target,creator", _share),
    ):
        make(client, h, "Zz 0")
        few_rows, few = statements(url, columns)
        for n in range(1, 13):
            make(client, h, f"Zz {n}")
        rows, many = statements(url, columns)
        assert rows == few_rows + 12
        assert many == few, url
    monkeypatch.setattr(list_export_service, "BATCH_ROWS", 5)
    names = [r[0] for r in _file(client, h, SHARES, columns="target", sortBy="createdAt", sortDir="asc")[1:]]
    assert sorted(names) == sorted(f"Zz {n}" for n in range(13))


def test_a_list_over_the_limit_is_refused_before_a_job_starts(client, h, monkeypatch):
    monkeypatch.setattr(list_export_service, "MAX_ROWS", 1)
    _share(client, h, "Zz one"), _share(client, h, "Zz two")
    res = _ask(client, h, SHARES, columns="target")
    assert res.status_code == 422
    assert res.json()["detail"] == "Too many rows for one file (2). Search first, then export up to 1."
    assert client.get("/documents/download-jobs", headers=h).json() == []


def test_a_file_that_cannot_be_written_says_so(client, h, session_factory, monkeypatch):
    def full(*_a, **_k):
        raise OSError("disk /srv/x is full")

    monkeypatch.setattr(list_export_service, "storage_for_tenant", full)
    job = _ask(client, h, TYPES, columns="name").json()
    assert (job["status"], job["error"]) == ("failed", "The file could not be made. Please export again.")
    assert session_factory().get(BackgroundJob, job["id"]).status == JOB_FAILED


def test_an_export_whose_worker_died_does_not_stay_queued(client, h, session_factory, monkeypatch):
    monkeypatch.setattr(JobService, "enqueue", lambda self, job_id: None)
    job_id = _ask(client, h, TYPES, columns="name").json()["id"]
    db = session_factory()
    db.get(BackgroundJob, job_id).status = JOB_FAILED
    db.commit()
    job = client.get("/documents/download-jobs", headers=h).json()[0]
    assert (job["status"], job["error"]) == ("failed", "The file could not be made. Please export again.")


def test_a_worker_that_stops_beating_is_swept_and_the_export_shows_failed(client, h, session_factory, monkeypatch):
    monkeypatch.setattr(JobService, "enqueue", lambda self, job_id: None)
    job_id = _ask(client, h, TYPES, columns="name").json()["id"]
    db = session_factory()
    job, old = db.get(BackgroundJob, job_id), datetime.now(timezone.utc) - timedelta(hours=1)
    job.status, job.started_at, job.heartbeat_at = JOB_RUNNING, old, old
    db.commit()
    assert JobService(db).fail_orphaned_running_jobs() == 1
    assert client.get("/documents/download-jobs", headers=h).json()[0]["status"] == "failed"


def test_each_batch_beats_and_the_time_limit_still_stops_it(client, h, session_factory, monkeypatch):
    job_id = _ask(client, h, TYPES, columns="name").json()["id"]
    assert session_factory().get(BackgroundJob, job_id).heartbeat_at is None  # no row, no batch
    _type(client, h, "Zz one")
    job_id = _ask(client, h, TYPES, columns="name").json()["id"]
    assert session_factory().get(BackgroundJob, job_id).heartbeat_at is not None

    def cut_off(self, job_id, **_k):
        raise SoftTimeLimitExceeded()

    monkeypatch.setattr(JobService, "heartbeat", cut_off)
    assert _ask(client, h, TYPES, columns="name").json()["status"] == "failed"


def test_a_job_that_finished_between_the_two_reads_is_not_called_failed(client, h, session_factory):
    job_id = _ask(client, h, TYPES, columns="name").json()["id"]
    db = session_factory()
    db.get(DownloadJob, job_id).status = "processing"  # as the list read it, just before the job ended
    db.commit()
    assert client.get("/documents/download-jobs", headers=h).json()[0]["status"] == "processing"


def test_a_queue_that_does_not_answer_leaves_no_waiting_row(client, h, monkeypatch):
    def down(self, job_id):
        raise ConnectionError("queue is down")

    monkeypatch.setattr(JobService, "enqueue", down)
    with pytest.raises(ConnectionError):
        _ask(client, h, TYPES, columns="name")
    assert client.get("/documents/download-jobs", headers=h).json()[0]["status"] == "failed"


def test_a_file_in_a_bucket_is_served_by_us_and_a_lost_file_is_a_404(client, h, monkeypatch):
    # The page fetches with its sign-in header, which a bucket refuses: never a redirect.
    class Bucket:
        def save(self, key, data, mime):
            self.data = data
            return key

        def resolve(self, key):
            return "presigned", "https://bucket.example.com/x"

        def fetch(self, key):
            if self.data is None:
                raise FileNotFoundError(key)
            return self.data, "text/csv"

    bucket = Bucket()
    monkeypatch.setattr(storage, "_storage", bucket)
    monkeypatch.setattr(list_export_service, "storage_for_tenant", lambda *_a: bucket)
    job_id = _ask(client, h, TYPES, columns="name").json()["id"]
    res = client.get(f"/documents/download-jobs/{job_id}/content", headers=h, follow_redirects=False)
    assert (res.status_code, res.text.strip()) == (200, "Name")
    assert "document-types.csv" in res.headers["content-disposition"]
    bucket.data = None
    assert client.get(f"/documents/download-jobs/{job_id}/content", headers=h).status_code == 404


def test_the_jobs_list_does_not_show_exports(client, h):
    _ask(client, h, TYPES, columns="name")
    assert "documents.list_export" not in client.get("/jobs", headers=h).text


def test_the_file_is_only_for_the_person_who_asked(client, h, session_factory):
    job_id = _ask(client, h, TYPES, columns="name").json()["id"]
    db = session_factory()
    db.get(DownloadJob, job_id).user_id = "somebody-else"
    db.commit()
    assert client.get(f"/documents/download-jobs/{job_id}/content", headers=h).status_code == 409
    assert client.get("/documents/download-jobs", headers=h).json() == []


def test_a_role_that_may_only_export_can_fetch_its_file(client, h, session_factory):
    names = {"documents.configure"}
    assert _file(client, _user(client, session_factory, names, "ex"), TYPES, columns="name")[0] == ["Name"]
    other = _user(client, session_factory, {"users.read"}, "no")
    for url in (TYPES, SHARES):
        assert _ask(client, other, url).status_code == 403
    assert client.get("/documents/download-jobs", headers=other).status_code == 403


def test_the_worker_process_knows_the_job_type():
    seen = subprocess.run(
        [sys.executable, "-c", "import app.workflow_engine.worker; from app.jobs.registry import handler_for;"
         " print(handler_for('documents.list_export').label)"],
        capture_output=True, text=True, timeout=120,
    )
    assert seen.stdout.strip().endswith("Document list export"), seen.stderr
