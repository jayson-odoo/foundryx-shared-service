"""Plan 73 B2: the release guard behind ``admin check-line-notes``.

Every active company with a write connection (all tenants) must have a line notes source that answers a one row
read-only probe, resolved exactly as a write resolves it. A line per company: its id and a code that says why. Never a
host, database name, value or credential: a release log is public.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Tuple

from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from modules.autocount.models import AcCompany
from modules.autocount.sql_source.errors import SqlConnectError, SqlHostNotFound, SqlHostRefused, SqlQueryError
from modules.autocount.sql_source.host_guard import name_not_found
from modules.autocount.write_back.frame import WriteFrame

logger = logging.getLogger("foundryx.autocount")

OK = "OK"
NO_CONNECTION = "NO_CONNECTION"
HOST_REFUSED = "HOST_REFUSED"  # not on the list of servers inside our network
HOST_NOT_FOUND = "HOST_NOT_FOUND"  # the server name does not resolve
CONNECT = "CONNECT"  # no answer, or the login or database was refused
QUERY = "QUERY"  # connected, but the two tables did not answer
READ_FAILED = "READ_FAILED"  # anything else, e.g. a stored password that cannot be read
PASSED = (OK, NO_CONNECTION)  # every other code fails the release


def _why(exc: Exception, config: Dict[str, Any]) -> str:
    if isinstance(exc, SqlHostRefused):
        return HOST_REFUSED
    if isinstance(exc, SqlHostNotFound):
        return HOST_NOT_FOUND
    if isinstance(exc, SqlConnectError):
        return HOST_NOT_FOUND if name_not_found(config) else CONNECT
    if isinstance(exc, (SqlQueryError, DBAPIError)):
        return QUERY
    return READ_FAILED


def check_line_notes(db: Session) -> List[Tuple[str, str]]:
    """``[(company id, code)]`` for every write-enabled company."""
    frame = WriteFrame(db)
    out: List[Tuple[str, str]] = []
    companies = (
        db.query(AcCompany)
        .filter(AcCompany.is_active.is_(True), AcCompany.write_connection_id.isnot(None))
        .order_by(AcCompany.id)
        .all()
    )
    for company in companies:
        source = frame._line_notes_source(company)
        if source is None:
            out.append((company.id, NO_CONNECTION))
            continue
        try:
            code = OK if source.probe() else READ_FAILED
        except Exception as exc:  # noqa: BLE001 - never the driver text: it can hold a host or a value
            code = _why(exc, source.config)
            logger.warning("autocount line notes check failed (%s) company=%s", code, company.id)
        out.append((company.id, code))
    return out
