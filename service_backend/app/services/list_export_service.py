"""The Shared links and Document types exports: a background job writes the file
in batches and My downloads hands it over, so the request only starts it.

The ``DownloadJob`` (what My downloads lists) carries the id of its
``BackgroundJob``, so a job whose worker died reads as failed, never as queued.
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, Iterator, List, Optional

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy.orm import Query, Session

from app.csv_export import csv_text, dmy, first_zone
from app.jobs.registry import JobHandlerDef, register_job_handler
from app.jobs.service import JobService
from app.models.background_job import JOB_DONE, JOB_FAILED, BackgroundJob
from app.models.document import (
    DOWNLOAD_FAILED,
    DOWNLOAD_KIND_CSV,
    DOWNLOAD_PROCESSING,
    DOWNLOAD_READY,
    SHARE_TARGET_FILE,
    DownloadJob,
    File,
    Folder,
)
from app.models.user import User
from app.repositories.document_repository import DocumentRepository
from app.repositories.share_repository import ShareRepository
from app.schemas.document import DownloadJobOut, ListExportRequest
from app.services.document_service import EXPORT_FAILED_TEXT, DocumentService
from app.services.storage import storage_for_tenant

logger = logging.getLogger("foundryx.exports")

EXPORT_JOB_TYPE = "documents.list_export"
BATCH_ROWS = 500
MAX_ROWS = 50_000

LIST_TYPES, LIST_SHARES = "types", "shares"
Row = Dict[str, object]

LABELS: Dict[str, Dict[str, str]] = {
    LIST_TYPES: {
        "name": "Name",
        "description": "Description",
        "allowedExts": "Allowed types",
        "maxMb": "Max size",
        "fileCount": "Files",
    },
    LIST_SHARES: {
        "target": "Target",
        "access": "General access",
        "capability": "Access",
        "creator": "Created by",
        "expiry": "Expiry",
        "createdAt": "Created",
    },
}


class TooManyRows(Exception):
    def __init__(self, count: int):
        super().__init__(
            f"Too many rows for one file ({count:,}). Search first, then export up to {MAX_ROWS:,}."
        )


def _listed(db: Session, tenant_id: str, which: str, asked: ListExportRequest) -> Query:
    """The ids of the rows asked for, in list order."""
    scope = {"ids": asked.ids, "search": asked.search, "sort_by": asked.sortBy, "sort_dir": asked.sortDir}
    if which == LIST_TYPES:
        return DocumentRepository(db).listed_type_ids(tenant_id, **scope)
    return ShareRepository(db).listed_ids(tenant_id, disabled=asked.segment == "revoked", **scope)


def _type_rows(db: Session, tenant_id: str, ids: List[str]) -> Dict[str, Row]:
    repo = DocumentRepository(db)
    counts = repo.type_file_counts(tenant_id, ids)
    return {
        t.id: {
            "name": t.name,
            "description": t.description,
            "allowedExts": ", ".join(t.allowed_exts_json or []) or "Any",
            "maxMb": "Tenant default" if t.max_mb is None else f"{t.max_mb} MB",
            "fileCount": counts.get(t.id, 0),
        }
        for t in repo.types_by_ids(tenant_id, ids)
    }


def _share_rows(db: Session, tenant_id: str, ids: List[str], zone) -> Dict[str, Row]:
    docs, repo = DocumentRepository(db), ShareRepository(db)
    shares = repo.by_ids(tenant_id, ids)
    creators = repo.user_names(tenant_id, [s.created_by for s in shares])
    files = [s.target_id for s in shares if s.target_kind == SHARE_TARGET_FILE]
    folders = [s.target_id for s in shares if s.target_kind != SHARE_TARGET_FILE]
    names = {
        **docs.names(Folder, tenant_id, folders),
        **docs.names(File, tenant_id, files),
    }
    now = datetime.now(timezone.utc)

    def expiry(at: Optional[datetime]) -> str:
        if at is None:
            return "Never"
        # The link stops AT this instant, so its last day is the one just before.
        day = dmy(at - timedelta(milliseconds=1), zone)
        return f"{day} (expired)" if at <= now else day

    return {
        s.id: {
            "target": names.get(s.target_id, "(deleted)"),
            "access": s.general_access.capitalize(),
            "capability": s.general_capability.capitalize(),
            "creator": creators.get(s.created_by),
            "expiry": expiry(s.expires_at),
            "createdAt": dmy(s.created_at, zone),
        }
        for s in shares
    }


def start_export(db: Session, user: User, which: str, asked: ListExportRequest) -> DownloadJobOut:
    count = _listed(db, user.tenant_id, which, asked).count()
    if count > MAX_ROWS:
        raise TooManyRows(count)
    register_list_export_handler()
    jobs = JobService(db)
    payload = {"list": which, "asked": asked.model_dump(), "zones": [asked.timezone, user.timezone]}
    job = jobs.create(
        type=EXPORT_JOB_TYPE, tenant_id=user.tenant_id, actor_user_id=user.id, payload=payload
    )
    download = DownloadJob(
        id=job.id,
        tenant_id=user.tenant_id,
        user_id=user.id,
        kind=DOWNLOAD_KIND_CSV,
        filename=f"document-{which}.csv",
        file_count=1,
    )
    DocumentRepository(db).add_job(download)
    db.commit()
    try:
        jobs.enqueue(job.id)
    except Exception:
        # The queue does not answer: no row may wait for a job nobody will run.
        db.rollback()
        _fail(db, download)
        jobs.finish(job, status=JOB_FAILED, error=EXPORT_FAILED_TEXT)
        raise
    db.refresh(download)
    return DocumentService(db).job_out(download)


def _fail(db: Session, download: DownloadJob) -> None:
    download.status, download.error = DOWNLOAD_FAILED, EXPORT_FAILED_TEXT
    db.commit()


def _beat(jobs: JobService, job_id: str) -> None:
    try:
        jobs.heartbeat(job_id)
    except SoftTimeLimitExceeded:
        raise
    except Exception:  # noqa: BLE001 - best effort, never fails the export
        logger.warning("export %s: heartbeat failed", job_id, exc_info=True)


def run_list_export(db: Session, job: BackgroundJob) -> None:
    """The ``documents.list_export`` handler."""
    jobs, job_id, tenant_id = JobService(db), job.id, job.tenant_id
    payload = job.payload_json or {}
    download = DocumentRepository(db).get_job(tenant_id, job.actor_user_id, job_id)
    if download is None:
        raise LookupError("The download of this export is gone.")
    try:
        download.status = DOWNLOAD_PROCESSING
        db.commit()
        which, asked = payload["list"], ListExportRequest(**payload["asked"])
        zone = first_zone(*payload["zones"])
        read: Callable[[List[str]], Dict[str, Row]] = (
            (lambda ids: _type_rows(db, tenant_id, ids))
            if which == LIST_TYPES
            else (lambda ids: _share_rows(db, tenant_id, ids, zone))
        )
        # The ids are read once, so a row added meanwhile never shifts a batch.
        ids = [row.id for row in _listed(db, tenant_id, which, asked).limit(MAX_ROWS)]

        def rows() -> Iterator[Row]:
            for at in range(0, len(ids), BATCH_ROWS):
                batch = ids[at : at + BATCH_ROWS]
                found = read(batch)
                yield from (found[i] for i in batch if i in found)
                _beat(jobs, job_id)

        content = csv_text(LABELS[which], asked.columns, rows(), lambda row: row).encode("utf-8")
        download.zip_storage_key = storage_for_tenant(db, tenant_id).save(
            f"downloads/{job_id}.csv", content, "text/csv"
        )
        download.status = DOWNLOAD_READY
        download.ready_at = datetime.now(timezone.utc)
        jobs.finish(job, status=JOB_DONE, result={"rowCount": len(ids), "bytes": len(content)})
    except Exception:
        # Also Celery's time limit. ``run_job`` logs it and closes the job itself.
        db.rollback()
        download = DocumentRepository(db).get_job(tenant_id, job.actor_user_id, job_id)
        if download is not None:
            _fail(db, download)
        raise


# ``module_read``: the owner reads it in My downloads, not in the Jobs list too.
_HANDLER_DEF = JobHandlerDef(
    EXPORT_JOB_TYPE, run_list_export, "Document list export", heartbeats=True, module_read=True
)


def register_list_export_handler() -> None:
    """Idempotent. At import (API and worker) and before each start."""
    register_job_handler(_HANDLER_DEF)


register_list_export_handler()
