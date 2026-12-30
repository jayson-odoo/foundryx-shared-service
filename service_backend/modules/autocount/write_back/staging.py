"""Stage a wrapper document and push it (plan 55 S4; shared by the write flow
and the day pull).

The raw document is upserted by ``source_ref`` first (a verified write or a
pulled document is never lost to a mapping or sink fault); then, unless the
entity is SQL-sourced, it is mapped through ``map_wrapper_document`` and
pushed once. Any fault after staging leaves the row STAGED.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

from sqlalchemy.orm import Session

from modules.autocount.models import (
    SOURCE_IMPL_SQL_DB,
    STAGED,
    STAGED_PUSHED,
    AcCompany,
    AcStagedRecord,
)
from modules.autocount.write_back.constants import STAGING_JOB_ID  # noqa: F401 (re-exported)
from modules.autocount.write_back.link_index import (
    refresh_links,
    refresh_po_links_from_doc,
    refresh_spo_links_from_doc,
)
from modules.autocount.write_back import payloads
from modules.autocount.write_back.doc_mapping import (
    ENTITY_BY_KIND,
    WrapperMappingError,
    map_wrapper_document,
)
from modules.autocount.write_back.repository import (
    EntitySourceRepository,
    StagedDocRepository,
)

logger = logging.getLogger("foundryx.autocount")

Doc = Dict[str, Any]
SinkFactory = Callable[..., Any]


@dataclass(frozen=True)
class StageOutcome:
    staged: bool
    pushed: bool


class DocStager:
    def __init__(self, db: Session, sink_factory: Optional[SinkFactory] = None) -> None:
        self.db = db
        self.staged = StagedDocRepository(db)
        self._sink_factory = sink_factory or self._default_sink

    def stage_and_push(
        self, company: AcCompany, doc: Doc, kind: str, *, skip_unchanged: bool = False,
        replaced: Optional[Dict[int, int]] = None,
    ) -> StageOutcome:
        """Never raises: the caller's own outcome (a verified write, a fetched
        day) must stand whatever happens here."""
        try:
            if self._left_alone(company, doc, kind):
                logger.info("autocount write-back left a document staged by another job alone (STAGED_BY_OTHER_JOB)")
                ref = f"{company.database_name}:{doc.get('DocKey')}"
                if kind == "PO":  # plan 62: the over-link index still follows the verified read-back
                    refresh_po_links_from_doc(self.db, company.tenant_id, company.id, ref, doc)
                    self.db.commit()
                elif kind == "SPO":  # plan 71: so does the SPO -> PO index (an SPO move or follow on a live book)
                    refresh_spo_links_from_doc(self.db, company.tenant_id, company.id, ref, doc)
                    self.db.commit()
                return StageOutcome(False, False)
            row, changed = self._stage_raw(company, doc, kind, skip_unchanged)
            self.db.commit()
            if not changed:
                return StageOutcome(False, False)
            return StageOutcome(True, self._push(company, doc, kind, row, replaced))
        except Exception:  # noqa: BLE001
            self.db.rollback()
            logger.exception("autocount write-back staging/push failed")
            return StageOutcome(False, False)

    def _left_alone(self, company: AcCompany, doc: Doc, kind: str) -> bool:
        """AC-57-22: the newest row of this document was staged by another job (a SQL
        sync): it is never touched and nothing is pushed; the write still answers."""
        newest = self.staged.newest(
            company.tenant_id, company.id, ENTITY_BY_KIND[kind], f"{company.database_name}:{doc.get('DocKey')}"
        )
        return newest is not None and newest.job_id != STAGING_JOB_ID

    def _stage_raw(
        self, company: AcCompany, doc: Doc, kind: str, skip_unchanged: bool
    ) -> "tuple[AcStagedRecord, bool]":
        from modules.autocount.sync import json_safe_row

        entity_type = ENTITY_BY_KIND[kind]
        raw = {k: v for k, v in payloads.public_doc(doc).items() if k != "Details"}
        raw["_lines"] = list(doc.get("Details") or [])
        raw = json_safe_row(raw)
        ref = f"{company.database_name}:{doc.get('DocKey')}"
        row = self.staged.newest(company.tenant_id, company.id, entity_type, ref)
        if row is None:
            row = AcStagedRecord(
                tenant_id=company.tenant_id,
                company_id=company.id,
                entity_type=entity_type,
                job_id=STAGING_JOB_ID,
                source_ref=ref,
                doc_no=str(doc.get("DocNo") or ""),
                status=STAGED,
            )
            self.db.add(row)
        elif skip_unchanged and row.status == STAGED_PUSHED and row.raw_json == raw:
            return row, False
        elif EntitySourceRepository(self.db).source_impl(
            company.tenant_id, company.id, entity_type
        ) == SOURCE_IMPL_SQL_DB:
            # SQL-sourced entity (AC-57-33): the sync owns the canonical (and its qty);
            # the write keeps only the raw read-back, never wipes it.
            row.raw_json = raw
            row.doc_no = str(doc.get("DocNo") or row.doc_no or "")
            self.db.flush()
            self._refresh_links(company, entity_type, ref)
            return row, False
        row.raw_json = raw
        row.doc_no = str(doc.get("DocNo") or row.doc_no or "")
        row.canonical_json = None
        row.diff_json = None
        row.errors_json = None
        row.error = None
        row.status = STAGED
        row.pushed_at = None
        self.db.flush()
        self._refresh_links(company, entity_type, ref)
        return row, True

    def _refresh_links(self, company: AcCompany, entity_type: str, ref: str) -> None:
        """Plan 62 D8 / C.d: a PO or SPO staging write rewrites its link index rows."""
        refresh_links(self.db, company.tenant_id, company.id, entity_type, ref)

    def _push(
        self, company: AcCompany, doc: Doc, kind: str, row: AcStagedRecord,
        replaced: Optional[Dict[int, int]] = None,
    ) -> bool:
        from modules.autocount.services.company_service import ContractVersionUnreadable
        from modules.autocount.sync import compute_diff

        entity_type = ENTITY_BY_KIND[kind]
        source = EntitySourceRepository(self.db).source_impl(
            company.tenant_id, company.id, entity_type
        )
        if source == SOURCE_IMPL_SQL_DB:
            return False  # SQL-sourced entity: refreshed through SQL, not here
        try:
            _entity, record = map_wrapper_document(
                self.db, tenant_id=company.tenant_id, company=company, doc=doc, kind=kind,
                replaced=replaced,
            )
        except WrapperMappingError as exc:
            row.error = str(exc)[:4000]
            self.db.commit()
            return False
        canonical = record.comparable()
        row.diff_json = compute_diff(None, canonical)
        row.canonical_json = canonical
        row_id, tenant_id, company_id = row.id, company.tenant_id, company.id
        self.db.commit()  # no transaction open while the sink is called
        try:
            sink = self._sink_factory(tenant_id, company, entity_type)
        except ContractVersionUnreadable:
            # Stays STAGED for the entity's next auto-push or a document pull; the
            # write still answers.
            logger.warning("autocount write-back push held: consumer contract version unreadable")
            return False
        request_id = f"write-back:{row_id}"
        self.db.commit()
        if not self._deliver(sink, record, request_id):
            return False
        row = self.staged.newest(tenant_id, company_id, entity_type, f"{company.database_name}:{doc.get('DocKey')}") or row
        row.status = STAGED_PUSHED
        row.pushed_at = datetime.now(timezone.utc)
        self.db.commit()
        return True

    @staticmethod
    def _deliver(sink: Any, record: Any, request_id: str) -> bool:
        """Push ONE record. A real ``SorentoSink`` has only ``write_batch``: its consumer's
        advertised contract comes from ``sink_for_company`` (which refuses when it cannot
        be read) and is probed here only for a sink built without it, then the record goes
        out as a batch of one. A sink with ``write`` (the logging sink, fakes) is called
        as before. A non-ok result or any exception is not pushed (the row stays STAGED,
        the caller's write still answers)."""
        try:
            if hasattr(sink, "write_batch"):
                # `sink_for_company` already read the version for these
                # entities; a second, failing read must not blank it.
                if getattr(sink, "advertised_contract_version", None) is None:
                    probe = getattr(sink, "fetch_contract_detail", None)
                    info = probe() if callable(probe) else None
                    sink.advertised_contract_version = getattr(info, "version", None)
                # One document at a time has always carried its notes; the
                # connection's `sendLineNotes` switch is for the bulk pushes.
                sink.omit_line_notes = False
                results = sink.write_batch([record], request_id=request_id)
                return bool(results) and all(getattr(r, "ok", True) is not False for r in results)
            result = sink.write(record, request_id=request_id)
            return getattr(result, "ok", True) is not False
        except Exception:  # noqa: BLE001 - a push fault never changes the write's outcome
            logger.warning("autocount write-back push failed (PUSH_FAILED)")
            return False

    def _default_sink(self, tenant_id: str, company: AcCompany, entity_type: str) -> Any:
        from modules.autocount.services.company_service import CompanyService

        return CompanyService(self.db).sink_for_company(tenant_id, company, entity_type)
