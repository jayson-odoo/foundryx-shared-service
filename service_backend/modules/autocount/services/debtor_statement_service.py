"""SS-RECEIVABLE-FEED - the live read behind ``POST /api/v1/autocount/debtor-statements/read``.

The CRM compares the statement it holds with what AutoCount says now. The reads are the feed's own
(``presets.receivable_lines_query``), for the codes asked and up to the statement date, in ONE bounded SELECT, so
nothing is ever cut short in silence. Nothing here logs or answers a code, a name, a number or an amount.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Sequence, Tuple

import sqlalchemy as sa
from cryptography.fernet import InvalidToken
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.db_errors import error_code_of
from app.secrets import decrypt_secret

from ..canonical.documents import (
    ENTITY_RECEIVABLE_ACCOUNTS,
    CanonicalReceivableLine,
    receivable_address_lines,
    receivable_documents_payload,
    receivable_matches_payload,
)
from ..mapping import TRANSFORMS, TransformError, t_string
from ..models import SOURCE_IMPL_SQL_DB, AcCompany
from ..presets import RECEIVABLE_ACCOUNTS_PRESET, RECEIVABLE_HEADER_COLUMNS, receivable_lines_query
from ..pull_auth import PullGatewayError
from ..repositories.autocount_repository import ConnectionRepository, EntityConfigRepository
from ..sinks_sorento import RECEIVABLE_ACCOUNTS_CONTRACT_VERSION
from ..sql_source.errors import SqlSourceError
from ..sql_source.guard import assert_select_only
from ..sql_provider import SQL_DATABASE_PROVIDER_KEY
from ..sql_source.runtime import RUNTIME, open_readonly, secrets_of

logger = logging.getLogger(__name__)

MAX_DEBTOR_CODES = 20
MAX_CODE_LENGTH = 20
ROW_LIMIT = 20_000
# The CRM stops waiting at 30 s.
READ_TIMEOUT_SECONDS = 20
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_TIMEOUT_CODES = frozenset({"20003", "57014", "2013", "3024", "1969"})


def statement_query(codes: int) -> str:
    """One SELECT for ``codes`` accounts, values bound as ``:c0``.. and ``:after``
    (the day after the statement date). Receipts have no upper day: the later
    ones are the post dated list. An account without a line is still one row."""
    asked = ", ".join(f":c{n}" for n in range(codes))
    header = ", ".join(f"c.{column} AS Account{name}" for name, column in RECEIVABLE_HEADER_COLUMNS)
    return (
        f"SELECT {header}, w.* FROM {{database}}.dbo.Debtor AS c "
        f"LEFT JOIN ({receivable_lines_query(f'p.DebtorCode IN ({asked})')}) AS w ON w.DebtorCode = c.AccNo "
        "AND (w.LineType <> 'document' OR w.DocType = 'RP' OR w.DocDate < :after) "
        f"WHERE c.AccNo IN ({asked}) ORDER BY c.AccNo, w.LineType, w.DocType, w.SortKey"
    )


def parse_request(raw: Any) -> Tuple[List[str], date]:
    codes = raw.get("debtorCodes") if isinstance(raw, dict) else None
    day = raw.get("statementDate") if isinstance(raw, dict) else None
    good = (
        isinstance(codes, list) and 1 <= len(codes) <= MAX_DEBTOR_CODES
        and all(isinstance(c, str) and c.strip() and len(c) <= MAX_CODE_LENGTH for c in codes)
        and isinstance(day, str) and _DAY.fullmatch(day)
    )
    try:
        if good:
            parsed = date.fromisoformat(day)
            parsed + timedelta(days=1)
            return codes, parsed
    except (ValueError, OverflowError):
        pass
    raise PullGatewayError(
        422, "VALIDATION",
        f"debtorCodes (1 to {MAX_DEBTOR_CODES} codes of 1 to {MAX_CODE_LENGTH} characters) and statementDate "
        "(YYYY-MM-DD) are required.",
    )


def _camel(value: Any) -> Any:
    """The feed's payload in the read door's spelling; dates and money unchanged."""
    if isinstance(value, list):
        return [_camel(item) for item in value]
    if isinstance(value, dict):
        return {re.sub(r"_(\w)", lambda m: m.group(1).upper(), key): _camel(item) for key, item in value.items()}
    return value


def _line(row: Dict[str, Any]) -> CanonicalReceivableLine:
    return CanonicalReceivableLine(**{
        spec.canonical_field: TRANSFORMS[spec.transform](row.get(spec.source_path))
        for spec in RECEIVABLE_ACCOUNTS_PRESET.line
    })


def _header(row: Dict[str, Any]) -> Dict[str, Any]:
    text = {name: t_string(row.get(f"Account{name}")) for name, _column in RECEIVABLE_HEADER_COLUMNS}
    return {
        "name": text["CompanyName"] or "",
        "addressLines": receivable_address_lines([text[f"Address{n}"] for n in range(1, 5)], text["PostCode"]),
        "terms": text["Terms"],
        "statementType": text["StatementType"] or "",
        "agingOn": text["AgingOn"] or "",
        "currencyCode": text["AccountCurrency"] or "",
    }


def _matches(lines: Sequence[CanonicalReceivableLine]) -> List[Dict[str, Any]]:
    """The door's match has no paid number or salesperson: those are the feed's."""
    feed_only = ("target_number", "target_salesperson_code")
    return [{k: v for k, v in match.items() if k not in feed_only} for match in receivable_matches_payload(lines)]


class DebtorStatementService:
    def __init__(self, db: Session):
        self.db = db

    def read(self, company: AcCompany, codes: List[str], statement_date: date) -> Dict[str, Any]:
        started = time.monotonic()
        read_at = datetime.now(timezone.utc)
        rows = self._rows(company, codes, statement_date)
        accounts: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            accounts.setdefault(str(row["AccountDebtorCode"]).strip().casefold(), []).append(row)
        try:
            debtors = [self._debtor(code, accounts.get(code.strip().casefold())) for code in codes]
        except (ValidationError, TransformError):
            raise PullGatewayError(
                422, "UNREADABLE_DOCUMENT", "A document of these accounts cannot be read.", company_id=company.id,
            ) from None
        logger.info(
            "autocount debtor statement read: company=%s codes=%d rows=%d ms=%d",
            company.id, len(codes), len(rows), int((time.monotonic() - started) * 1000),
        )
        return {
            "contractVersion": str(RECEIVABLE_ACCOUNTS_CONTRACT_VERSION),
            # Of the company whose book the SQL names, never the request's text.
            "companyCode": company.sorento_company_code,
            "statementDate": statement_date.isoformat(),
            "readAt": read_at.isoformat().replace("+00:00", "Z"),
            "debtors": debtors,
        }

    @staticmethod
    def _debtor(code: str, rows: Any) -> Dict[str, Any]:
        if not rows:
            return {"debtorCode": code, "found": False, "header": None, "documents": [], "matches": []}
        lines = [_line(row) for row in rows if row["LineType"] is not None]
        return {
            "debtorCode": code,
            "found": True,
            "header": _header(rows[0]),
            "documents": _camel(receivable_documents_payload(lines)),
            "matches": _camel(_matches(lines)),
        }

    def _rows(self, company: AcCompany, codes: List[str], statement_date: date) -> List[Dict[str, Any]]:
        engine, secrets = self._source(company)
        sql = assert_select_only(statement_query(len(codes)).replace("{database}", company.database_name))
        params: Dict[str, Any] = {f"c{n}": code.strip() for n, code in enumerate(codes)}
        params["after"] = datetime.combine(statement_date + timedelta(days=1), datetime.min.time())
        try:
            with open_readonly(engine, timeout_s=READ_TIMEOUT_SECONDS, secrets=secrets) as conn:
                result = conn.execute(sa.text(sql), params)
                rows = [dict(row._mapping) for row in result.fetchmany(ROW_LIMIT + len(codes) + 1)]
                result.close()
        except SqlSourceError:
            raise self._unreachable(company) from None
        except Exception as exc:  # noqa: BLE001 - every driver has its own class
            # The driver's own text can quote a value, so only its code is logged.
            code = error_code_of(exc)
            logger.warning(
                "autocount debtor statement read failed: company=%s codes=%d error=%s/%s",
                company.id, len(codes), type(exc).__name__, code,
            )
            if code in _TIMEOUT_CODES:
                raise PullGatewayError(
                    504, "SOURCE_TIMEOUT", "AutoCount took too long to answer.", company_id=company.id
                ) from None
            raise self._unreachable(company) from None
        if sum(1 for row in rows if row["LineType"] is not None) > ROW_LIMIT:
            raise PullGatewayError(
                413, "ROW_LIMIT", f"These accounts have more than {ROW_LIMIT:,} rows. Ask for fewer.",
                company_id=company.id,
            )
        return rows

    @staticmethod
    def _unreachable(company: AcCompany) -> PullGatewayError:
        return PullGatewayError(502, "SOURCE_UNREACHABLE", "AutoCount could not be read.", company_id=company.id)

    def _source(self, company: AcCompany) -> Tuple[Any, List[str]]:
        """The database the receivable accounts task of THIS company reads."""
        config = EntityConfigRepository(self.db).get(company.tenant_id, company.id, ENTITY_RECEIVABLE_ACCOUNTS)
        connection_id = str(((config.source_config if config else None) or {}).get("connectionId") or "").strip()
        conn = (
            ConnectionRepository(self.db).get_for_provider(
                company.tenant_id, connection_id, SQL_DATABASE_PROVIDER_KEY
            )
            if connection_id and config is not None and config.source_impl == SOURCE_IMPL_SQL_DB else None
        )
        if conn is None:
            raise PullGatewayError(
                409, "NOT_CONFIGURED", "This company has no receivable accounts database task.", company_id=company.id,
            )
        settings = conn.config_json or {}
        try:
            credentials = decrypt_secret(conn.credentials_json) if conn.credentials_json else {}
            engine = RUNTIME.engine_for(conn.id, settings, credentials, query_timeout=READ_TIMEOUT_SECONDS)
        except (InvalidToken, SqlSourceError):
            raise self._unreachable(company) from None
        return engine, secrets_of(settings, credentials)
