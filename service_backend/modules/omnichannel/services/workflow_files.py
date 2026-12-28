"""Files a workflow step sends (ecohub-nextjs #1477).

An upload is stored once, in the organisation's own storage, and a step holds
only its id (``wff_...``). A step may instead hold a link, fetched at run time
with the outbound address rules of the HTTP request step.

A stored file is read only with the uploader's tenant, and only for the
workspace it was uploaded for. A file the dashboard uploaded belongs to the
whole organisation, and only to its dashboard workflows: a workflow a workspace
key owns reads its own workspace's files and nothing else. Files no automation or unfinished run names any more are
removed by ``sweep_unused_files``.
"""
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple
from urllib.parse import unquote, urlparse

import httpx
from sqlalchemy import String, cast, or_
from sqlalchemy.orm import Session

from app.api_errors import ApiError
from app.models.workflow import (
    RUN_PENDING,
    RUN_RUNNING,
    RUN_WAITING,
    Workflow,
    WorkflowRun,
    WorkflowVersion,
)
from app.services.url_guard import GuardedTransport, UrlGuardError, assert_deliverable, call_within

from ..models import WorkflowFile
from .media_pipeline import ACCEPTED_MIMES, detect_media_mime, mp4_audio_refusal
from .media_settings_service import MediaSettingsService

logger = logging.getLogger(__name__)

FILE_ID_PREFIX = "wff_"
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_FILES_PER_WORKSPACE = 500
FETCH_TIMEOUT_SECONDS = 30
# A new upload is not in any automation until the editor saves it.
UNUSED_GRACE = timedelta(days=7)
_RECHECK_AFTER = timedelta(days=1)
SWEEP_BATCH = 100
_KINDS = ("IMAGE", "VIDEO", "AUDIO", "DOCUMENT")


class WorkflowFileError(Exception):
    """A file cannot be stored, found or fetched; the message is safe to show."""


def kind_for(content: bytes, filename: Optional[str]) -> Tuple[str, str]:
    """``(kind, mime)`` decided from the file's bytes."""
    if not content:
        raise WorkflowFileError("The file is empty.")
    mime = detect_media_mime(content, filename)
    refusal = (
        mp4_audio_refusal(content, voice_possible=False) if mime == "audio/mp4" else None
    )
    if refusal:
        raise WorkflowFileError(refusal)
    for kind in _KINDS:
        if mime in ACCEPTED_MIMES[kind]:
            return kind, mime
    raise WorkflowFileError("This file type cannot be sent.")


def _clean_name(filename: Optional[str]) -> str:
    name = os.path.basename(str(filename or "").replace("\\", "/"))
    name = "".join(ch for ch in name if ch.isprintable()).strip().strip(".")
    return name[-150:] or "file"


def _checked(db: Session, tenant_id: str, workspace_id: Optional[str], content: bytes, filename: Optional[str]) -> Tuple[str, str]:
    kind, mime = kind_for(content, filename)
    limit = min(MAX_FILE_BYTES, MediaSettingsService(db).max_bytes_for(tenant_id, workspace_id, kind))
    if len(content) > limit:
        raise WorkflowFileError(
            f"The file is too large. The limit for this type is {limit // (1024 * 1024)} MB."
        )
    return kind, mime


def store_upload(
    db: Session,
    tenant_id: str,
    workspace_id: Optional[str],
    *,
    content: bytes,
    filename: Optional[str],
    created_by: Optional[str],
) -> WorkflowFile:
    kind, mime = _checked(db, tenant_id, workspace_id, content, filename)
    held = db.query(WorkflowFile).filter(
        WorkflowFile.tenant_id == tenant_id, WorkflowFile.workspace_id == workspace_id
    )
    if held.count() >= MAX_FILES_PER_WORKSPACE:
        raise WorkflowFileError("Too many stored files. Unused files are removed after 7 days.")

    from app.services.storage import storage_for_tenant

    key = storage_for_tenant(db, tenant_id).save(
        f"omnichannel/{tenant_id}/workflow-files", content, mime
    )
    row = WorkflowFile(
        id=FILE_ID_PREFIX + uuid.uuid4().hex,
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        storage_key=key,
        name=_clean_name(filename),
        mime_type=mime,
        size_bytes=len(content),
        kind=kind,
        created_by=created_by,
        created_at=datetime.now(timezone.utc),
    )
    db.add(row)
    db.commit()
    return row


def upload_response(row: WorkflowFile) -> dict:
    return {
        "fileId": row.id,
        "name": row.name,
        "mimeType": row.mime_type,
        "sizeBytes": row.size_bytes,
        "kind": row.kind,
    }


def upload_error(exc: WorkflowFileError) -> ApiError:
    return ApiError(422, "invalid_request", str(exc), {"field": "file"})


def find_file(
    db: Session, tenant_id: str, workspace_id: str, file_id: str, *, own_only: bool = False
) -> Optional[WorkflowFile]:
    """The stored file, only for its own tenant and workspace. ``own_only``
    (a key-owned workflow) leaves out the organisation's dashboard uploads."""
    scope = WorkflowFile.workspace_id == workspace_id
    if not own_only:
        scope = or_(scope, WorkflowFile.workspace_id.is_(None))
    return (
        db.query(WorkflowFile)
        .filter(WorkflowFile.id == file_id, WorkflowFile.tenant_id == tenant_id, scope)
        .first()
    )


def is_link(ref: str) -> bool:
    return ref.lower().startswith("https://")


def load(
    db: Session, tenant_id: str, workspace_id: str, ref: str, *, own_only: bool = False
) -> Tuple[str, bytes, str]:
    """``(kind, content, filename)`` for a step's file id or link."""
    if ref.startswith(FILE_ID_PREFIX):
        row = find_file(db, tenant_id, workspace_id, ref, own_only=own_only)
        if row is None:
            raise WorkflowFileError("The file was not found in this workspace.")
        from app.services.storage import storage_for_tenant

        name = row.name
        content, _stored = storage_for_tenant(db, tenant_id).fetch(row.storage_key)
        # The kind comes from the bytes: a row stored as VIDEO may hold only sound.
        kind, _mime = _checked(db, tenant_id, workspace_id, content, name)
        return kind, content, name
    if not is_link(ref):
        raise WorkflowFileError("A file link must start with https://.")
    content = fetch_link(ref)
    name = _clean_name(unquote(urlparse(ref).path))
    kind, _mime = _checked(db, tenant_id, workspace_id, content, name)
    return kind, content, name


def fetch_link(url: str, *, max_bytes: int = MAX_FILE_BYTES) -> bytes:
    """GET a file over https only, never to an internal address, no redirects,
    with a size cap and one deadline for the whole exchange."""
    started = time.monotonic()
    try:
        call_within(FETCH_TIMEOUT_SECONDS, assert_deliverable, url)
    except UrlGuardError as exc:
        raise WorkflowFileError(f"File link refused: {exc}") from exc
    except TimeoutError as exc:
        raise WorkflowFileError("The file link timed out.") from exc

    def left() -> float:
        return max(FETCH_TIMEOUT_SECONDS - (time.monotonic() - started), 0.05)

    transport = GuardedTransport(budget=left())
    expired = threading.Event()

    def _expire() -> None:
        expired.set()
        abort = getattr(transport, "abort_connections", None)
        if abort is not None:
            abort()

    watchdog = threading.Timer(left(), _expire)
    watchdog.daemon = True
    watchdog.start()
    chunks, total = [], 0
    try:
        with httpx.Client(
            transport=transport, timeout=FETCH_TIMEOUT_SECONDS, follow_redirects=False
        ) as client, client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as resp:
            if not 200 <= resp.status_code < 300:
                raise WorkflowFileError(f"The file link returned status {resp.status_code}.")
            encoding = (resp.headers.get("content-encoding") or "").strip().lower()
            if encoding and encoding != "identity":
                raise WorkflowFileError("The file link uses an unsupported content encoding.")
            for chunk in resp.iter_raw():
                total += len(chunk)
                if total > max_bytes:
                    raise WorkflowFileError("The file is too large.")
                if expired.is_set() or time.monotonic() - started > FETCH_TIMEOUT_SECONDS:
                    raise WorkflowFileError("The file link timed out.")
                chunks.append(chunk)
    except UrlGuardError as exc:
        raise WorkflowFileError(f"File link refused: {exc}") from exc
    except httpx.HTTPError as exc:
        # Fixed text: never the remote or network detail.
        raise WorkflowFileError(
            "The file link timed out." if expired.is_set() else "The file link could not be fetched."
        ) from exc
    finally:
        watchdog.cancel()
    if expired.is_set():
        raise WorkflowFileError("The file link timed out.")
    return b"".join(chunks)


def _in_use(db: Session, tenant_id: str, file_id: str) -> bool:
    """Whether a draft, any version or an unfinished run names the file."""
    needle = f"%{file_id}%"
    queries = (
        db.query(Workflow.id).filter(
            Workflow.tenant_id == tenant_id,
            cast(Workflow.draft_definition_json, String).like(needle),
        ),
        db.query(WorkflowVersion.id)
        .join(Workflow, Workflow.id == WorkflowVersion.workflow_id)
        .filter(
            Workflow.tenant_id == tenant_id,
            cast(WorkflowVersion.definition_json, String).like(needle),
        ),
        db.query(WorkflowRun.id).filter(
            WorkflowRun.tenant_id == tenant_id,
            WorkflowRun.status.in_((RUN_PENDING, RUN_RUNNING, RUN_WAITING)),
            cast(WorkflowRun.definition_snapshot_json, String).like(needle),
        ),
    )
    return any(query.first() is not None for query in queries)


def sweep_unused_files(db: Session, *, now: Optional[datetime] = None, limit: int = SWEEP_BATCH) -> int:
    """Remove files older than the grace period that nothing names. Each file is
    looked at once a day at most. Returns how many were removed."""
    current = now or datetime.now(timezone.utc)
    rows = (
        db.query(WorkflowFile.id, WorkflowFile.tenant_id, WorkflowFile.storage_key)
        .filter(
            WorkflowFile.created_at < current - UNUSED_GRACE,
            or_(WorkflowFile.checked_at.is_(None), WorkflowFile.checked_at < current - _RECHECK_AFTER),
        )
        .order_by(WorkflowFile.created_at)
        .limit(limit)
        .all()
    )
    removed = 0
    for file_id, tenant_id, key in rows:
        mine = db.query(WorkflowFile).filter(
            WorkflowFile.id == file_id, WorkflowFile.tenant_id == tenant_id
        )
        if _in_use(db, tenant_id, file_id):
            mine.update({WorkflowFile.checked_at: current}, synchronize_session=False)
            db.commit()
            continue
        mine.delete(synchronize_session=False)
        db.commit()
        removed += 1
        try:
            from app.services.storage import storage_for_tenant

            storage_for_tenant(db, tenant_id).delete(key)
        except Exception:  # noqa: BLE001 - an orphan blob never stops the sweep
            logger.exception("workflow file %s: stored object not removed", file_id)
    return removed
