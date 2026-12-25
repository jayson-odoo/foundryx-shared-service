"""Hop 1 - AutoCount → canonical. **Field mapping is DATA, not code** (D5,
AC-13-08 / AC-13-09).

Why data: per-customer UDF arrays. Customer A's GRN lines carry
``UDF_DriverName``; customer B's carry nothing; customer C's carry three other
things. Encoding that in Python means a release per customer. So a mapping is a
ROW - source path, canonical field, transform - and adding or removing a row
changes behaviour with **no code change** (pinned by a test).

What this layer absorbs, so nothing downstream ever sees it:

* ``"T"`` / ``"F"`` string booleans (and real bools, which also occur)
* three date formats - ``2023/12/01``, ``2024/08/05 16:37:34``, ``2024-09-15``
* 8-dp numeric STRINGS (``"120.00000000"``) → ``Decimal``
* numerics inconsistently typed - ``2`` (int) and ``"10"`` (str) for one field
* the nested detail array key, which is **``GRDTL``** for GRN (not ``GRNDTL``)
* **inconsistent casing, which is inconsistent ON PURPOSE**: GRN uses ``DtlKey``,
  DO uses ``Dtlkey``. Paths are matched **LITERALLY** - no case-folding, no
  normalisation. Normalising would paper over a real vendor difference and make
  the mapping table lie about what the API returns.

**An unconvertible value produces a NAMED per-field error, never a silent null**
(AC-13-09). A silent null is the worst outcome available here: it looks like
"the customer left it blank" and lands in a financial document as zero.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field as dc_field
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Type

from .canonical.base import CanonicalLine, CanonicalRecord
from .formula import FormulaDate, FormulaError, evaluate_formula
from .canonical.grn import (
    ENTITY_GOODS_RECEIVED_NOTE,
    VENDOR_DETAIL_KEY,
    CanonicalGrn,
    CanonicalGrnLine,
)
from .canonical.masters import (
    ENTITY_BRAND,
    ENTITY_BRANCH,
    ENTITY_CUSTOMER,
    ENTITY_ITEM_CLASS,
    ENTITY_PAYMENT_TERM,
    ENTITY_PRODUCT,
    ENTITY_PRODUCT_CATEGORY,
    ENTITY_SALES_AGENT,
    ENTITY_USER,
    ENTITY_STOCK_BALANCE,
    ENTITY_SUPPLIER,
    ENTITY_UNIT_OF_MEASURE,
    ENTITY_WAREHOUSE,
    VENDOR_AUTOKEY_PATH,
    VENDOR_LAST_MODIFIED_PATH,
    CanonicalBrand,
    CanonicalBranch,
    CanonicalItemClass,
    CanonicalPaymentTerm,
    CanonicalCustomer,
    CanonicalProduct,
    CanonicalProductCategory,
    CanonicalSalesAgent,
    CanonicalUser,
    CanonicalStockBalance,
    CanonicalSupplier,
    CanonicalUnitOfMeasure,
    CanonicalWarehouse,
)
from .canonical.documents import (
    ENTITY_PURCHASE_ORDER,
    ENTITY_SALES_ORDER,
    ENTITY_SHIPPING_ORDER,
    SQL_DOC_LINES_KEY,
    CanonicalPurchaseOrder,
    CanonicalPurchaseOrderLine,
    CanonicalSalesOrder,
    CanonicalSalesOrderLine,
    CanonicalShippingOrder,
    CanonicalShippingOrderLine,
    LINKED_DOCUMENT_LINE_MODELS,
    LINKED_DOCUMENT_MODELS,
    LINKED_DOCUMENT_REF_CODES,
    linked_document_ref,
    is_document_entity,
    AR_OUTSTANDING_REF_MARKER,
    BILLING_DOCUMENT_MODELS,
    BILLING_DOCUMENT_REF_CODES,
    BILLING_LINK_DO,
    BILLING_LINK_IV,
    BILLING_LINK_SO,
    ENTITY_AR_OUTSTANDING,
    CanonicalArOutstanding,
    CanonicalArOutstandingDocument,
    AR_KNOCKOFF_REF_CODES,
    ENTITY_AR_DOCUMENTS,
    ENTITY_AR_KNOCKOFFS,
    CanonicalArDocument,
    CanonicalArDocumentLine,
    CanonicalArKnockoffLine,
    CanonicalArKnockoffs,
    ENTITY_GL_ACCOUNTS,
    ENTITY_GL_JOURNAL_LINES,
    GL_ACCOUNTS_REF_CODE,
    GL_JOURNAL_REF_CODE,
    CanonicalGlAccount,
    CanonicalGlAccounts,
    CanonicalGlJournalLine,
    CanonicalGlJournalLines,
    CanonicalBillingDocumentLine,
    ar_document_key,
    billing_document_ref,
)

SCOPE_HEADER = "header"
SCOPE_LINE = "line"
SCOPES = (SCOPE_HEADER, SCOPE_LINE)

logger = logging.getLogger(__name__)


class TransformError(ValueError):
    """A value could not be coerced by its configured transform. Always becomes
    a NAMED per-field error - never a silent null."""


# ── transforms (declarative coercion) ─────────────────────────────────────────
# Each returns the coerced value or raises TransformError. ``None``/blank always
# passes through as None: "absent" is not "unconvertible", and a required-but-
# absent field is caught by the mapping row's ``is_required`` flag instead.

_TRUE_TOKENS = {"t", "true", "y", "yes", "1"}
_FALSE_TOKENS = {"f", "false", "n", "no", "0"}

# The three formats observed live, most-specific first. Order matters: a
# date-only parse of "2024/08/05 16:37:34" would fail, but a datetime parse of
# "2024-09-15" must not silently invent a time before the date-only branch runs.
_DATETIME_FORMATS = (
    "%Y/%m/%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y/%m/%d",
    "%Y-%m-%d",
)


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def t_string(value: Any) -> Optional[str]:
    if _blank(value):
        return None
    return str(value).strip()


# SS-FURTHER-DESC-SEND - the byte-for-byte text transform. AutoCount's line
# `FurtherDescription` is RTF (embedded images included); `t_string`'s strip
# would change the bytes the CRM renders, so this one only maps an empty /
# whitespace-only cell to None and otherwise returns the stored text as-is.
def t_raw_text(value: Any) -> Optional[str]:
    if _blank(value):
        return None
    return value if isinstance(value, str) else str(value)


def t_bool(value: Any) -> Optional[bool]:
    """``"T"``/``"F"`` - and real bools, and 1/0, all of which occur."""
    if _blank(value):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    token = str(value).strip().lower()
    if token in _TRUE_TOKENS:
        return True
    if token in _FALSE_TOKENS:
        return False
    raise TransformError(f"expected a boolean like 'T' or 'F', got {value!r}")


def t_decimal(value: Any) -> Optional[Decimal]:
    """8-dp strings AND real numbers - the vendor mixes ``2`` and ``"10"`` for
    one field, so both are accepted. Via ``str()`` so a float never introduces
    binary-float noise into money."""
    if _blank(value):
        return None
    if isinstance(value, bool):
        raise TransformError(f"expected a number, got boolean {value!r}")
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise TransformError(f"expected a number, got {value!r}") from exc


def limit_amount(value: Any) -> Decimal:
    """A customer credit / overdue limit whose key IS in the source row
    (AR-CREDIT-LIMIT-SS): empty is ``0`` ("no limit" in the CRM), so a limit
    removed in AutoCount is removed there too. An absent key never gets here.
    One spelling per amount (``30000.00``, ``0``), so ``30000`` and
    ``30000.0`` never read as a change."""
    amount = t_decimal(value) or Decimal("0")
    if not amount.is_finite():
        raise TransformError(f"expected an amount, got {value!r}")
    if amount < 0:
        raise TransformError(f"a limit cannot be negative, got {value!r}")
    try:
        return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) or Decimal("0")
    except InvalidOperation as exc:
        raise TransformError(f"expected an amount, got {value!r}") from exc


def t_int(value: Any) -> Optional[int]:
    if _blank(value):
        return None
    if isinstance(value, bool):
        raise TransformError(f"expected an integer, got boolean {value!r}")
    try:
        as_decimal = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise TransformError(f"expected an integer, got {value!r}") from exc
    if as_decimal != as_decimal.to_integral_value():
        raise TransformError(f"expected a whole number, got {value!r}")
    return int(as_decimal)


def _parse_temporal(value: Any) -> datetime:
    raw = str(value).strip()
    for fmt in _DATETIME_FORMATS:
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    try:  # ISO-8601 fallback ("2024-09-15T16:37:34Z")
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise TransformError(
            f"expected a date like '2024/08/05' or '2024-09-15', got {value!r}"
        ) from exc


def t_date(value: Any) -> Optional[date]:
    if _blank(value):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return _parse_temporal(value).date()


def t_datetime(value: Any) -> Optional[datetime]:
    """Aware-**UTC** out, always (house datetime rule). The vendor sends no
    offset; its timestamps are read as UTC - the one assumption this layer makes,
    stated here rather than scattered."""
    if _blank(value):
        return None
    parsed = value if isinstance(value, datetime) else _parse_temporal(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def t_f_bool(value: Any) -> Optional[bool]:
    """The STRICT master active-flag: ``"T"`` → True, ``"F"`` → False.

    Deliberately narrower than ``t_bool`` (which also takes ``true``/``yes``/1/0)
    because this one governs ``is_active`` on a live supplier or customer in the
    consumer system. **An unrecognised value fails THAT RECORD ONLY, naming the
    field** (AC-14-05) - it is never coerced and never defaulted. A silent
    ``False`` here would deactivate a live supplier in Sorento, and nothing in
    either system would report a problem.

    Blank passes through as None, per the house rule that "absent" is not
    "unconvertible". That is only safe because the seeded ``is_active`` mapping
    rows are ``is_required=True``: a blank then fails the record by the row's own
    flag, with the same named error, instead of falling through to Sorento's
    ``is_active: bool = True`` default.
    """
    if _blank(value):
        return None
    if isinstance(value, bool):
        return value
    token = str(value).strip()
    if token == "T" or token == "t":
        return True
    if token == "F" or token == "f":
        return False
    raise TransformError(f"expected the active flag 'T' or 'F', got {value!r}")


# The master timestamp format, slash-separated and WITHOUT a timezone:
# "2026/03/18 16:03:21".
_SLASH_DATETIME_FORMATS = ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d")


def slash_datetime(value: Any) -> Optional[datetime]:
    """``"2026/03/18 16:03:21"`` → **aware UTC** (house datetime rule).

    The vendor sends no offset. Reading it as UTC is the one assumption this
    layer makes and it is stated here rather than scattered - the same assumption
    ``t_datetime`` already makes for documents.

    Strict about the FORMAT on purpose: this transform is named for the shape it
    accepts, so a value in some other shape is a mapping-row mistake worth a
    named error rather than a lenient parse that hides a wrong path.
    """
    if _blank(value):
        return None
    if isinstance(value, datetime):
        return (
            value.replace(tzinfo=timezone.utc)
            if value.tzinfo is None
            else value.astimezone(timezone.utc)
        )
    raw = str(value).strip()
    for fmt in _SLASH_DATETIME_FORMATS:
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise TransformError(
        f"expected a timestamp like '2026/03/18 16:03:21', got {value!r}"
    )


# sprint-5/06 (AC-06-01) - Sorento's own `max_length=50` on the linkage
# list fields; extra entries are dropped (never silently truncated with no
# trace) with a WARNING.
LINE_LIST_MAX_LEN = 50

# (codex round, finding 3) - the contract's per-entry cap: each entry feeds
# straight into a doc-number-shaped string, same cap as
# `from_so_external_doc_no`/`from_po_number` (`canonical/documents.py`,
# `max_length=100`). Checked AFTER strip. An over-cap entry is a NAMED,
# per-field `TransformError` - a Sorento 422 on the whole record is a worse
# failure mode than refusing the save here.
LINE_LIST_ENTRY_MAX_LEN = 100


def t_string_list(value: Any, source_path: Optional[str] = None) -> Optional[List[str]]:
    """``"SO1, SO2,,SO1 "`` → ``["SO1", "SO2"]`` - split on comma, strip,
    drop blanks, dedupe preserving first occurrence. Blank passes through as
    None (the same "absent is not unconvertible" house rule every other
    transform follows); a non-string value is a NAMED ``TransformError``
    (AC-13-09), never a silent coercion attempt. An entry longer than
    ``LINE_LIST_ENTRY_MAX_LEN`` chars (after strip) is also a NAMED
    ``TransformError`` (codex round finding 3) - a per-field error on our
    side beats a Sorento 422 on the whole record.

    ``source_path`` (sprint-5/06 review nit) names the mapping row's OWN
    source column in the cap warning below - ``MappingRow.coerce`` passes its
    own ``source_path`` through for this one transform. The raw cell VALUE is
    never logged: a capped list is, by definition, a long (and potentially
    sensitive) comma blob, and a warning worth reading needs to name WHICH
    line source produced it, not echo the blob back.
    """
    if _blank(value):
        return None
    if not isinstance(value, str):
        raise TransformError(f"expected a comma-separated string, got {value!r}")
    seen: List[str] = []
    for piece in value.split(","):
        item = piece.strip()
        if not item or item in seen:
            continue
        if len(item) > LINE_LIST_ENTRY_MAX_LEN:
            raise TransformError(
                f"entry {item!r} is {len(item)} chars, over the "
                f"{LINE_LIST_ENTRY_MAX_LEN}-char limit per entry"
            )
        seen.append(item)
    if len(seen) > LINE_LIST_MAX_LEN:
        logger.warning(
            "string_list transform capped at %d entries (dropped %d) for "
            "source %s",
            LINE_LIST_MAX_LEN, len(seen) - LINE_LIST_MAX_LEN,
            source_path or "<unknown source>",
        )
        seen = seen[:LINE_LIST_MAX_LEN]
    return seen


TRANSFORMS = {
    "string": t_string,
    "bool": t_bool,
    "decimal": t_decimal,
    "int": t_int,
    "date": t_date,
    "datetime": t_datetime,
    # Master coercions (AC-14-05).
    "t_f_bool": t_f_bool,
    "slash_datetime": slash_datetime,
    # sprint-5/06 (AC-06-01) - `FromSODocList`/comma-separated line targets.
    "string_list": t_string_list,
    # SS-FURTHER-DESC-SEND - text kept exactly as stored (no strip).
    "raw_text": t_raw_text,
}


# ── output-type coercion for FORMULA rows (slice 16, AC-16-04) ─────────────────
# A formula produces a language value (str/number/bool/None/FormulaDate). The
# target Sorento/canonical field has a declared type, and the formula's output
# is coerced/validated to it - a mismatch (a formula feeding a boolean field that
# yields a string) is a NAMED per-field error, never a wrong value sent onward.
# Named transforms are NOT run through this: they already return the right type.

# Simple type tokens the engine reasons about.
TYPE_STRING = "string"
TYPE_BOOLEAN = "boolean"
TYPE_DECIMAL = "decimal"
TYPE_INTEGER = "integer"
TYPE_DATETIME = "datetime"
TYPE_DATE = "date"


def _annotation_type_token(annotation: Any) -> Optional[str]:
    """Map a pydantic field annotation → a simple type token, unwrapping
    ``Optional[...]``. Returns None for a shape we don't coerce (list/dict/etc.)."""
    import typing

    origin = typing.get_origin(annotation)
    if origin is typing.Union:  # Optional[X] == Union[X, None]
        inner = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(inner) == 1:
            return _annotation_type_token(inner[0])
        return None
    if annotation is bool:
        return TYPE_BOOLEAN
    if annotation is int:
        return TYPE_INTEGER
    if annotation is Decimal:
        return TYPE_DECIMAL
    if annotation is datetime:
        return TYPE_DATETIME
    if annotation is date:
        return TYPE_DATE
    if annotation is str:
        return TYPE_STRING
    return None


def _field_type_tokens(model: Optional[Type[Any]]) -> Dict[str, Optional[str]]:
    """A canonical field name → type token map derived from a pydantic model,
    used to coerce a formula's output to its target field's type."""
    if model is None:
        return {}
    tokens: Dict[str, Optional[str]] = {}
    for name, info in model.model_fields.items():
        tokens[name] = _annotation_type_token(info.annotation)
    return tokens


def coerce_output(value: Any, type_token: Optional[str]) -> Any:
    """Coerce a FORMULA result to the target field's declared type (AC-16-04).

    A ``FormulaDate`` is materialised to an aware-UTC datetime/date. Numeric and
    datetime targets reuse the module's own transforms (``t_decimal``/``t_int``/
    ``t_datetime``/``t_date``), so a formula and a named transform land the SAME
    Python type in the canonical record. A boolean target demands a real boolean
    - anything else is a ``TransformError`` naming the mismatch.
    """
    if value is None:
        return None

    if isinstance(value, FormulaDate):
        aware = datetime(
            value.year, value.month, value.day,
            value.hour, value.minute, value.second, tzinfo=timezone.utc,
        )
        if type_token == TYPE_DATE:
            return aware.date()
        return aware

    if type_token == TYPE_BOOLEAN:
        if isinstance(value, bool):
            return value
        raise TransformError(
            f"this formula feeds a true/false field but produced {value!r}"
        )
    if type_token == TYPE_DECIMAL:
        return t_decimal(value)
    if type_token == TYPE_INTEGER:
        return t_int(value)
    if type_token == TYPE_DATETIME:
        return t_datetime(value)
    if type_token == TYPE_DATE:
        return t_date(value)
    # string / unknown target - stringify (a bool/number feeding a text field).
    if type_token == TYPE_STRING:
        return t_string(value)
    return value


# ── source paths ──────────────────────────────────────────────────────────────
# Grammar, deliberately tiny (a mapping row is edited by an operator, not a
# programmer):
#     DocNo                      a top-level key, matched LITERALLY
#     Supplier.Name              a nested dict
#     Data.0.AutoKey             a LIST INDEX (masters nest their DB row here)
#     UDF[UDFDetail].DriverName  a per-customer UDF array (see below)
#
# UDF arrays arrive as ``[{"FieldName": ..., "FieldName2": ..., "Value": ...}]``
# and vary per customer. The path names the ARRAY key and the FieldName to match;
# ``FieldName2`` is checked too because the vendor populates either.
#
# The list-index segment exists because a MASTER record nests its real DB row
# under ``Data[0]`` while keeping other fields at the top level - so a mapping
# row genuinely needs to address both (``EmailAddress`` and ``Data.0.AutoKey``).
# Flattening ``Data[0]`` into the parent instead would be simpler to implement
# and worse to operate: both levels carry unique fields AND overlapping ones
# (``AccNo``/``CompanyName``/``IsActive``/``CreditLimit``), so a flatten needs an
# invisible precedence rule for the overlaps. An explicit path keeps the source
# of every value visible to the operator editing the row, which is the whole
# point of mapping being data.

_UDF_PATH = re.compile(r"^UDF\[(?P<array>[^\]]+)\]\.(?P<name>.+)$")

_MISSING = object()


def resolve_path(source: Dict[str, Any], path: str) -> Any:
    """Read ``path`` out of a raw vendor record. Returns ``_MISSING`` when the
    path is absent - distinct from a present-but-null value, which is a real
    ``None`` the customer actually sent.

    **Never raises.** A wrong path is an operator's data-entry mistake in a
    mapping row, and it must surface as that row's named per-field error (or as
    a skipped optional field), never as an exception that kills the batch.
    """
    match = _UDF_PATH.match(path)
    if match:
        entries = source.get(match.group("array"))
        if not isinstance(entries, list):
            return _MISSING
        wanted = match.group("name")
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            # LITERAL match on either field-name column - no case folding.
            if entry.get("FieldName") == wanted or entry.get("FieldName2") == wanted:
                return entry.get("Value")
        return _MISSING

    current: Any = source
    for part in path.split("."):
        if isinstance(current, list):
            # A numeric segment indexes a list. Non-negative only: "-1" would be
            # Python's last-element sugar, which reads as a typo in a mapping row
            # and would silently point at a different record as the list grows.
            if not part.isdigit():
                return _MISSING
            index = int(part)
            if index >= len(current):
                return _MISSING
            current = current[index]
        elif isinstance(current, dict):
            if part not in current:
                return _MISSING
            current = current[part]
        else:
            # A scalar with path left to walk - the path does not fit this
            # record's shape.
            return _MISSING
    return current


def read_path(source: Dict[str, Any], path: str) -> Optional[Any]:
    """``resolve_path`` for callers outside the mapping loop, with the sentinel
    normalised to ``None`` (they have no per-field error to raise)."""
    value = resolve_path(source, path)
    return None if value is _MISSING else value


# ── mapping rows ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class MappingRow:
    """ONE mapping instruction. This is the unit that lives in
    ``ac_field_mapping`` and the unit an operator adds or removes.

    ``canonical_field`` may be either a declared canonical field (``doc_no``) or
    an arbitrary name, in which case the value lands in the record's ``extras``
    bag. That is what lets a customer surface ``UDF_DriverName`` with no schema
    change anywhere.
    """

    source_path: str
    canonical_field: str
    transform: str = "string"
    scope: str = SCOPE_HEADER
    is_required: bool = False
    is_enabled: bool = True
    # Optional safe transform formula (slice 16). NULL ⇒ the named ``transform``
    # runs (byte-identical to before this slice). Set ⇒ the formula is
    # authoritative and the named transform is ignored for value production.
    formula: Optional[str] = None

    def coerce(
        self,
        value: Any,
        transforms: Optional[Dict[str, Callable[[Any], Any]]] = None,
        facts: Optional[Dict[str, Any]] = None,
    ) -> Any:
        """``transforms`` overrides the module-level ``TRANSFORMS`` lookup -
        ``MappingEngine`` passes its own INSTANCE-bound table (plan 22 S5) so a
        ``ref_*`` transform can close over the engine's ``database_name``.
        ``None`` (every pre-S5 caller) falls back to the plain module table -
        byte-identical to before.

        ``facts`` (sprint-5/02, AC-02-07/09) - the NAMED-variable dict a
        document header formula may reference (its own raw record + the
        ``lines.*`` aggregates), passed straight through to
        ``evaluate_formula``. ``None`` for every non-document/non-header row -
        the formula then sees only the built-in ``value``, byte-identical to
        before this slice.
        """
        if self.formula:
            # A BLANK source value short-circuits to None WITHOUT evaluating -
            # exactly as every named transform treats blank (``_blank`` → None).
            # This keeps "absent is not unconvertible" and lets the row's
            # ``is_required`` flag catch a required-but-empty field, so a formula
            # preset (e.g. the Boolean ``if(value=="T",…)``) can never silently
            # turn a blank ``is_active`` into False.
            if _blank(value):
                return None
            try:
                return evaluate_formula(self.formula, value, facts)
            except FormulaError as exc:
                # A runtime formula fault becomes a NAMED per-field error via the
                # engine's existing ``except TransformError`` path (AC-16-03).
                raise TransformError(str(exc)) from exc
        table = transforms if transforms is not None else TRANSFORMS
        fn = table.get(self.transform)
        if fn is None:
            raise TransformError(f"unknown transform '{self.transform}'")
        # `string_list` is the one transform that names its OWN source in a
        # cap warning (review nit) - every other transform keeps the plain
        # single-arg call, byte-identical to before.
        if self.transform in LIST_TRANSFORMS:
            return fn(value, source_path=self.source_path)
        return fn(value)


@dataclass(frozen=True)
class FieldError:
    """A NAMED per-field failure (AC-13-09) - and the raw material for the
    per-document failure message required by AC-13-10, which must name the
    document, the line, and the field."""

    field: str
    source_path: str
    reason: str
    line_no: Optional[int] = None
    doc_no: Optional[str] = None
    doc_key: Optional[str] = None

    def message(self) -> str:
        where = f"line {self.line_no}" if self.line_no else "header"
        doc = self.doc_no or self.doc_key or "document"
        return f"{doc} {where}: field '{self.field}' ({self.source_path}) - {self.reason}"

    def as_dict(self) -> Dict[str, Any]:
        return {
            "field": self.field,
            "sourcePath": self.source_path,
            "reason": self.reason,
            "lineNo": self.line_no,
            "docNo": self.doc_no,
            "docKey": self.doc_key,
            "message": self.message(),
        }


@dataclass
class MappedDocument:
    """One document's hop-1 outcome. ``record`` is None whenever ``errors`` is
    non-empty - **a partially-mapped transaction is never produced** (D13): the
    caller cannot accidentally push half a GRN because half a GRN does not
    exist as a value."""

    record: Optional[CanonicalRecord]
    errors: List[FieldError] = dc_field(default_factory=list)
    raw: Dict[str, Any] = dc_field(default_factory=dict)
    # The human-facing number for this record (``DocNo`` on a document, ``AccNo``
    # on a master). Carried here rather than read off ``record`` because the
    # attribute NAME differs per entity, and a caller reaching for
    # ``record.doc_no`` on a master silently gets None.
    doc_no: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.record is not None and not self.errors


# ── identity (AC-14-10/11) ────────────────────────────────────────────────────


class IdentityError(ValueError):
    """A record carries no usable correlation handle. Becomes a named per-record
    error, exactly like a failed coercion."""


def doc_key_identity(raw: Dict[str, Any], database_name: str) -> str:
    """Documents: the vendor's ``DocKey``.

    Never ``DocNo`` - the vendor exposes ``NewDocNo``, so ``DocNo`` is MUTABLE
    and correlating on it forks a document in two the first time a customer
    renumbers one.
    """
    key = t_string(raw.get("DocKey")) or ""
    if not key:
        raise IdentityError(
            "the document carries no DocKey, so it cannot be correlated"
        )
    return key


def company_qualified_identity(raw: Dict[str, Any], database_name: str) -> str:
    """Masters: ``"{DatabaseName}:{AutoKey}"`` (AC-14-10).

        !!  THE COMPANY PREFIX IS LOAD-BEARING, NOT DECORATION.  !!

    ``AutoKey`` is a PER-COMPANY primary key - ``AutoKey=1`` exists in every
    AutoCount company - while the consumer's uniqueness is
    ``(source_system, entity_type, source_ref)`` with **no company dimension**.
    We support several companies per tenant, so an unqualified ref collides on
    the second company connected: two different suppliers would resolve to one
    consumer row and overwrite each other silently.

    Not ``Guid`` (Debtor rows carry one, Creditor rows do not) and not ``AccNo``
    (a business code an operator can renumber, which would orphan the link and
    duplicate the record - AC-14-11).
    """
    key = t_string(read_path(raw, VENDOR_AUTOKEY_PATH)) or ""
    if not key:
        raise IdentityError(
            f"the record carries no {VENDOR_AUTOKEY_PATH}, so it cannot be correlated"
        )
    company = (database_name or "").strip()
    if not company:
        raise IdentityError(
            "the company database name is unknown, so the record cannot be "
            "company-qualified and would collide with another company's records"
        )
    return f"{company}:{key}"


# ── flat (direct-DB) identity - plan 22 §2.5, AC-22-10 ───────────────────────
# A ``sql_db`` task's rows are FLAT: the source path is a result column name and
# there is no vendor envelope to reach into. Only IDENTITY differs from the API
# path, and it must land on the SAME string (see below).

# The one entity whose ``source_ref`` is deliberately NOT company-qualified.
UNQUALIFIED_REF_ENTITIES = {ENTITY_SALES_AGENT}
# sprint-5/14 section 11 (D25) - the segment the CRM puts between the book and
# the branch key (`db1:BR:300-A056:KUANTAN`).
BRANCH_REF_MARKER = "BR"
SALES_AGENT_REF_PREFIX = "agent"
# Separator between the parts of a COMPOSITE key. Not ``:`` - that already
# separates the company qualifier from the key, and reusing it would make
# ``("A:B", "C")`` and ``("A", "B:C")`` the same ref.
KEY_PART_SEPARATOR = "|"


def flat_source_ref(
    raw: Dict[str, Any],
    *,
    database_name: str,
    key_columns: Sequence[str],
    entity_type: str,
) -> str:
    """``"{DatabaseName}:{key1[|key2]}"`` from a flat DB row (AC-22-10).

        !!  THIS MUST EQUAL ``company_qualified_identity`` FOR THE SAME ROW.  !!

    A company that already synced customers over the API path and then switches
    to the DB path keeps its consumer records ONLY if the ref is byte-identical:
    Sorento's uniqueness is ``(source_system, entity_type, source_ref)``, so a
    different scheme is not a migration, it is a duplicate ``created`` wave on a
    live consumer. The API path mints ``{DatabaseName}:{AutoKey}``; pointing a
    DB task's key column at ``AutoKey`` therefore lands on the same string.

    ``sales_agent`` is the ONE exception (Appendix A6 §6): Sorento's agent rows
    are SHARED across companies (``company_id`` NULL), so a company-qualified
    ref would make the second company's push ``failed``. Its ref is
    ``agent:{CODE}``, upper-cased and trimmed, so every company resolves to the
    one shared row. ``CanonicalSalesAgent.code`` normalizes the SAME way on
    construction (S4 review NIT) - so the payload's ``code`` can never
    disagree with the ref it is filed under, regardless of which mapping
    transform an operator picked for the source column.
    """
    columns = [str(c) for c in key_columns if str(c).strip()]
    if not columns:
        raise IdentityError(
            "the task has no key columns, so its rows cannot be correlated"
        )
    parts: List[str] = []
    for column in columns:
        value = t_string(raw.get(column))
        if not value:
            raise IdentityError(
                f"the row carries no '{column}', so it cannot be correlated"
            )
        parts.append(value)

    if entity_type in UNQUALIFIED_REF_ENTITIES:
        key = KEY_PART_SEPARATOR.join(p.upper() for p in parts)
        return f"{SALES_AGENT_REF_PREFIX}:{key}"

    if entity_type == ENTITY_BRANCH:
        # sprint-5/14 section 11 (D25) - the CRM's OWN derivation for a branch
        # verdict: `{book}:BR:{AccNo}:{BranchCode}`, verbatim (never upper-
        # cased, never `|`-joined). Here `database_name` carries the BOOK (the
        # identity scope, see `http_source.book.identity_scope`), not the
        # AutoCount database name.
        book = (database_name or "").strip()
        if not book:
            raise IdentityError(
                "the connection's book is unknown (its base URL must end in a "
                "book such as /api/db1), so the branch cannot be correlated"
            )
        return f"{book}:{BRANCH_REF_MARKER}:{':'.join(parts)}"

    if entity_type in LINKED_DOCUMENT_REF_CODES:
        # AC-CANCEL-PULL - the CRM's OWN derivation for the doc-feed-shaped
        # linked documents: `{book}:{XS|XP|CSGN|CSGR}:{DocKey}`. `database_name`
        # carries the BOOK here (`http_source.book.identity_scope`).
        book = (database_name or "").strip()
        if not book:
            raise IdentityError(
                "this company has no doc-feed book (configure its Delivery "
                "Orders feed first), so the document cannot be correlated"
            )
        if len(parts) != 1:
            raise IdentityError("a linked document is keyed on DocKey alone")
        return linked_document_ref(entity_type, book, parts[0])

    company = (database_name or "").strip()
    if not company:
        raise IdentityError(
            "the company database name is unknown, so the row cannot be "
            "company-qualified and would collide with another company's records"
        )
    if entity_type in BILLING_DOCUMENT_REF_CODES:
        # Plan 32 - contract A2: `{database}:{IV|CS|CN|DN}:{DocKey}`.
        if len(parts) != 1:
            raise IdentityError("a billing document is keyed on DocKey alone")
        return billing_document_ref(entity_type, company, parts[0])
    if entity_type == ENTITY_AR_OUTSTANDING:
        # Plan 32 - contract 14.2: `{database}:debtor:{Debtor.AutoKey}`.
        if len(parts) != 1:
            raise IdentityError("an AR outstanding record is keyed on the debtor alone")
        return f"{company}:{AR_OUTSTANDING_REF_MARKER}:{parts[0]}"
    if entity_type == ENTITY_AR_KNOCKOFFS:
        # SS-AR-KNOCKOFFS - the key column carries `{IV|DN}:{DocKey}` of the
        # one billing document the AR row matches; the record IS that
        # document's 2.6 ref (CRM contract 2.17 section 2).
        if len(parts) != 1:
            raise IdentityError("an AR knock-off record is keyed on its document alone")
        code, _, key = parts[0].partition(":")
        code = code.strip().upper()
        key = key.strip()
        # ASCII digits only (security review: `isdigit` alone admits '²' and
        # other scripts' digits), normalised so `IV:007` and `IV:7` are one ref.
        if code not in AR_KNOCKOFF_REF_CODES or not (key.isascii() and key.isdigit()):
            raise IdentityError(
                f"'{parts[0]}' is not an invoice or debit note key "
                f"({' or '.join(AR_KNOCKOFF_REF_CODES)} followed by ':' and the DocKey)"
            )
        return f"{company}:{code}:{int(key)}"
    if entity_type == ENTITY_AR_DOCUMENTS:
        # AR-DOCS-FEED-SS - the key column carries `{code}:{DocKey}`; the
        # record is `{book}:{code}:{DocKey}` (CRM contract 2.26 section 3).
        if len(parts) != 1:
            raise IdentityError("a receivable document is keyed on its document alone")
        try:
            code, number = ar_document_key(parts[0])
        except ValueError as exc:
            raise IdentityError(str(exc)) from exc
        return f"{company}:{code}:{number}"
    if entity_type == ENTITY_GL_JOURNAL_LINES:
        # SS-GL-JOURNALS - the key column is the month read, `YYYY-MM`; the
        # record is `{db}:JE:{YYYY-MM}` (CRM contract 2.19 section 2).
        if len(parts) != 1:
            raise IdentityError("a GL journal record is keyed on its month alone")
        period = parts[0].strip()
        if not _GL_PERIOD_RE.fullmatch(period):
            raise IdentityError(f"'{parts[0]}' is not a month (YYYY-MM)")
        return f"{company}:{GL_JOURNAL_REF_CODE}:{period}"
    if entity_type == ENTITY_GL_ACCOUNTS:
        # GL-ACCOUNTS-SS - one record per book, its key the constant `GL`;
        # the record is `{db}:GL` (CRM contract 2.20).
        if len(parts) != 1 or parts[0].strip() != GL_ACCOUNTS_REF_CODE:
            raise IdentityError(
                f"a chart of accounts record is keyed on '{GL_ACCOUNTS_REF_CODE}' alone"
            )
        return f"{company}:{GL_ACCOUNTS_REF_CODE}"
    return f"{company}:{KEY_PART_SEPARATOR.join(parts)}"


# ASCII digits only (`\d` would admit other scripts' digits).
_GL_PERIOD_RE = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")


# ── master reference minting (plan 22 S5, Appendix A6 item 3) ────────────────
# A document field like ``customer_ref``/``product_ref`` must carry the EXACT
# ``source_ref`` the referenced master was pushed under - never invented here.
# ``mint_master_ref`` reuses ``flat_source_ref`` itself (the SAME function a
# master task uses for its own identity, single-column) so the two schemes can
# never drift apart. Named "ref_<entity>" TRANSFORMS below let an operator pick
# one in the mapping editor for a HEADER ref field (``customer_ref``,
# ``sales_agent_ref``, ``supplier_ref``); a document's LINE ref fields
# (``product_ref``/``warehouse_ref``) are minted the SAME way but via
# ``document_line_rows`` (below), never operator-mapped (plan §Scope item 3 -
# "FIXED column-name convention").

_REF_COLUMN = "_ref"


def mint_master_ref(value: Any, *, database_name: str, entity_type: str) -> Optional[str]:
    """``value`` (a master's own code column, raw) -> that master's
    ``source_ref`` scheme. Blank passes through as None (absent is not
    unconvertible, the house rule every named transform follows)."""
    if _blank(value):
        return None
    try:
        return flat_source_ref(
            {_REF_COLUMN: value},
            database_name=database_name,
            key_columns=[_REF_COLUMN],
            entity_type=entity_type,
        )
    except IdentityError as exc:
        raise TransformError(str(exc)) from exc


# transform name -> the master entity_type it mints a ref for. Registered as
# INSTANCE-bound transforms on ``MappingEngine`` (they need ``database_name``,
# which a module-level pure function cannot close over) - see
# ``MappingEngine._transforms``.
REF_TRANSFORM_ENTITIES: Dict[str, str] = {
    "ref_customer": ENTITY_CUSTOMER,
    "ref_supplier": ENTITY_SUPPLIER,
    "ref_product": ENTITY_PRODUCT,
    "ref_warehouse": ENTITY_WAREHOUSE,
    "ref_sales_agent": ENTITY_SALES_AGENT,
}


def _unbound_ref_transform(entity_type: str) -> Callable[[Any], Any]:
    """The ``TRANSFORMS``-dict entry for a ``ref_*`` name - present ONLY so
    ``company_service.replace_mapping``'s "is this a known transform?" save
    guard accepts the name. A real coercion always goes through
    ``MappingEngine._transforms`` (bound to a ``database_name`` at
    construction) - reaching this unbound version is a wiring bug, so it fails
    loudly rather than minting an un-company-qualified ref."""

    def _unbound(value: Any) -> Any:
        raise TransformError(
            f"'{entity_type}' reference minting needs a company context and "
            "cannot run outside a MappingEngine."
        )

    return _unbound


# Registered into the module-level TRANSFORMS dict below (import order: this
# runs after TRANSFORMS is defined) purely for the save-time "is this a known
# transform name" check - never invoked for real coercion (see the docstring
# above).
TRANSFORMS.update(
    {name: _unbound_ref_transform(entity) for name, entity in REF_TRANSFORM_ENTITIES.items()}
)


# ── field <-> ref-transform pairing (S5 review BLOCKER 2) ────────────────────
# Which canonical field REQUIRES which ``ref_*`` transform - the save-time
# guard (``company_service.replace_mapping``) enforces BOTH directions: a
# ``ref_*`` transform may only be used on ITS matching field (never smuggled
# onto an unrelated one - the field-level equivalent of the accepted-target
# guard), and a ``*_ref`` field may ONLY be saved with its own ref transform
# (a plain/string transform would ship the bare AutoCount code as the "ref" -
# Sorento cannot resolve it as a reference, and the row is stuck retrying
# forever with no error naming why). ``product_ref``/``warehouse_ref`` are
# deliberately absent HERE (never absent from the engine): they are
# LINE-scope fields, paired in ``LINE_FIELD_REF_TRANSFORMS`` below against the
# LINE catalog instead - this dict is the HEADER-scope pairing only.
FIELD_REF_TRANSFORMS: Dict[str, str] = {
    "customer_ref": "ref_customer",
    "supplier_ref": "ref_supplier",
    "sales_agent_ref": "ref_sales_agent",
}

# The LINE-scope equivalent (sprint-5/02, AC-02-03) - now that a document's
# line fields are operator-editable persisted rows (never code-generated),
# ``product_ref``/``warehouse_ref`` need the SAME locked-pair guard header
# ref fields already have.
LINE_FIELD_REF_TRANSFORMS: Dict[str, str] = {
    "product_ref": "ref_product",
    "warehouse_ref": "ref_warehouse",
}

# sprint-5/06 (AC-06-11) - the line-linkage fields each accept a NARROW
# transform set, foolproof server-side: an input KEY field is only ever an
# AutoCount int key (Pydantic coerces a numeric string into the int field,
# so "string" is accepted too for a source column typed as text); the two
# same-book db/doc-no fields are plain text; `from_so_numbers` is the ONE
# field the `string_list` transform may target (a plain "string" would ship
# the raw comma-separated cell straight through, which Sorento's
# `max_length=50` list field would reject whole).
LINE_FIELD_ALLOWED_TRANSFORMS: Dict[str, frozenset] = {
    "from_so_doc_key": frozenset({"int", "string"}),
    "from_so_line_key": frozenset({"int", "string"}),
    "from_so_external_doc_key": frozenset({"int", "string"}),
    "from_so_external_line_key": frozenset({"int", "string"}),
    "from_po_doc_key": frozenset({"int", "string"}),
    "from_po_line_key": frozenset({"int", "string"}),
    "from_so_external_db": frozenset({"string"}),
    "from_so_external_doc_no": frozenset({"string"}),
    "from_so_numbers": frozenset({"string_list"}),
    # (codex round, finding 4) - `from_po_number` was missing from this map
    # entirely, so `allowed is None` skipped the narrow-set check below and
    # `int`/`decimal`/`ref_*` all saved onto a plain string field
    # (`canonical/documents.py`).
    "from_po_number": frozenset({"string"}),
    # SS-FURTHER-DESC-SEND - the raw line Further Description: only the
    # byte-for-byte transform (a stripped `string` would change the RTF).
    "further_description_rtf": frozenset({"raw_text"}),
}

# A canonical LINE field whose declared shape is a LIST (only
# `from_so_numbers` today) - a formula row may never target it (AC-06-11):
# the formula language produces a scalar, never a list.
LINE_LIST_FIELDS: frozenset = frozenset({"from_so_numbers"})

# (sprint-5/06 review S3) - the transform(s) that PRODUCE a list value (only
# `string_list` today). A list transform saved onto a target outside
# ``LINE_LIST_FIELDS`` - any other line field, or ANY header field (a header
# has no list-shaped target at all) - is the same both-directions mistake
# ``FIELD_REF_TRANSFORMS``/``LINE_FIELD_REF_TRANSFORMS`` already lock: the
# transform and its one legitimate target are a pair, enforced at save time
# by ``company_service._replace_header_mapping``/``_replace_line_mapping``.
LIST_TRANSFORMS: frozenset = frozenset({"string_list"})

# The documented default `status` formula a document preset seeds (sprint-5/02,
# AC-02-08, amended by the review round - a header with ZERO lines yet (a
# fresh SO/PO before its detail rows have synced) must read "open", not
# "closed" - `lines.open_count == 0` alone cannot distinguish "no lines" from
# "every line closed"). Defined ONCE here (mapping.py, not presets.py) so the
# ENGINE-level tests (which build ``MappingRow`` by hand, never through a
# preset) and the seeding code share the exact same string.
DEFAULT_STATUS_FORMULA = (
    'if(Cancelled == "T", "cancelled", '
    'if(lines.count == 0, "open", '
    'if(lines.open_count == 0, "closed", "open")))'
)

# canonical line field -> (transform name, is required) per document entity
# (review-round B1 - reintroduced). This is the FIXED set of line fields
# every document header carries alongside its picker-derived ref rows
# (source_ref/product_ref/warehouse_ref) - the shape the now-deleted
# `document_line_rows` code-generated before line rows became operator-
# editable persisted `AcFieldMapping` rows (sprint-5/02 AC-02-03). It is NOT
# an engine input any more; it exists solely as the reference the migration
# backfill (`backfill.backfill_document_line_mapping_pickers`) seeds against,
# using the FIXED column-name convention the old code-gen path relied on
# (`source_path == canonical_field` - the lineQuery must return a column
# named exactly like the canonical field it feeds).
_SO_LINE_FIXED_FIELDS: Tuple[Tuple[str, str, bool], ...] = (
    ("qty_ordered", "decimal", True),
    ("qty_delivered", "decimal", False),
    ("unit_price", "decimal", False),
    ("discount", "decimal", False),
    ("line_total", "decimal", False),
    ("uom", "string", False),
    ("required_date", "date", False),
)
_PO_LINE_FIXED_FIELDS: Tuple[Tuple[str, str, bool], ...] = (
    ("qty_ordered", "decimal", True),
    ("qty_received", "decimal", False),
    ("unit_cost", "decimal", False),
    ("discount", "decimal", False),
    ("line_total", "decimal", False),
    ("uom", "string", False),
    ("currency", "string", False),
    ("expected_date", "date", False),
)
DOCUMENT_LINE_FIXED_FIELDS: Dict[str, Tuple[Tuple[str, str, bool], ...]] = {
    ENTITY_SALES_ORDER: _SO_LINE_FIXED_FIELDS,
    ENTITY_PURCHASE_ORDER: _PO_LINE_FIXED_FIELDS,
    # SPO shares the PO shape end-to-end (presets.py reuses the PO header/
    # line SQL verbatim) - same fixed-field set.
    ENTITY_SHIPPING_ORDER: _PO_LINE_FIXED_FIELDS,
}


# ── entity profiles ───────────────────────────────────────────────────────────
# What differs BETWEEN entities, in one place. Adding an entity is a profile plus
# mapping rows; the engine below is entity-agnostic.


@dataclass(frozen=True)
class EntityProfile:
    """The per-entity shape the mapping engine works against."""

    entity_type: str
    record_model: Type[CanonicalRecord]
    # How ``source_ref`` is minted. Identity is part of the CANONICAL SHAPE, not
    # of transport: staging, the diff and the eventual push must all key on the
    # same string, and minting it at push time would let a staged record and its
    # pushed counterpart disagree.
    identity: Callable[[Dict[str, Any], str], str] = doc_key_identity
    # The source path of the human-facing number, for display + error messages.
    display_path: str = "DocNo"
    # Nested detail lines. None = this entity has none (masters are flat).
    line_model: Optional[Type[CanonicalLine]] = None
    detail_key: Optional[str] = None
    # The path the identity function reads, named so a failure can point at it.
    identity_path: str = "DocKey"
    # Documents only (plan 22 S5): a mapped line's ``source_ref`` (the raw
    # DtlKey-equivalent a mapping row produced) is composed into
    # ``{header_source_ref}:{line_source_ref}`` AFTER mapping, never before -
    # the header's OWN ref is not known until identity resolves. False for
    # every non-document profile (a GRN line's ``source_ref`` stays the bare
    # DtlKey it always was - unchanged behaviour, S1 regression pin).
    line_ref_prefix: bool = False
    # SS-GL-JOURNALS - the line-ref sibling of `line_ref_prefix` for a record
    # whose lines carry their OWN company-scoped ref: the mapped line key
    # becomes `{database}:{marker}:{line key}`. None = untouched.
    line_ref_marker: Optional[str] = None
    # sprint-5/02 (AC-02-07) - which mapped LINE canonical field carries the
    # "fulfilled" quantity for this document's aggregates (`qty_delivered`
    # for a sales order, `qty_received` for a purchase/shipping order). None
    # for every non-document profile - `MappingEngine` skips aggregate
    # computation entirely rather than guess a field name.
    line_fulfilled_field: Optional[str] = None
    # AC-CANCEL-PULL - which mapped LINE field carries the line's quantity for
    # the `lines.*` aggregates (`qty_ordered` for SO/PO/SPO, `qty` for the
    # linked documents). A document with no `line_fulfilled_field` still gets
    # every aggregate, with a fulfilled quantity of zero - the mapping save
    # gate offers `lines.*` to every document's header formulas, so the run
    # must always define them.
    line_ordered_field: str = "qty_ordered"
    # sprint-5/10 S5b (AC-10-81, R11) - ONE declarative map from the combine
    # engine's generic ``{excludedRows, excludedCount, dropped, roundedCount}``
    # metadata shape onto this entity's own agreed wire names (stock:
    # ``zeroPairs``/``negativePairs``/``negativePairList``/``fractionalPairs``/
    # ``excludedNonzeroCount``), read by ``sync._run_pull_snapshot`` through
    # ``http_source.combine.apply_pull_metadata_map``. ``None`` (every other
    # entity today) means a pull snapshot's ``metadata_json`` carries none of
    # those keys - a renamed drop rule 422s at save time instead of silently
    # changing what the consumer reads.
    pull_metadata_map: Optional[Dict[str, Any]] = None
    # sprint-5/14 section 11 (D24) - the canonical field that carries the RAW
    # vendor row (branch: `source_record`), set by the engine after mapping.
    # `None` (every other entity) copies nothing.
    raw_record_field: Optional[str] = None
    # Plan 32 (D6) - mint a billing line's `from_line_ref` from its link
    # inputs (`CanonicalBillingDocumentLine.LINK_INPUT_FIELDS`).
    billing_line_links: bool = False
    # Plan 32 (D8) - mint an AR item's `source_ref` (the billing document's
    # own 2.6 ref) from `ar_doc_type` + `ar_doc_key`.
    ar_document_refs: bool = False

    def record_fields(self) -> set:
        hidden = {"lines", "extras"}
        if self.raw_record_field:
            hidden.add(self.raw_record_field)
        return set(self.record_model.model_fields) - hidden

    def line_fields(self) -> set:
        if self.line_model is None:
            return set()
        return set(self.line_model.model_fields) - {"extras"}


GRN_PROFILE = EntityProfile(
    entity_type=ENTITY_GOODS_RECEIVED_NOTE,
    record_model=CanonicalGrn,
    identity=doc_key_identity,
    display_path="DocNo",
    line_model=CanonicalGrnLine,
    detail_key=VENDOR_DETAIL_KEY,
    identity_path="DocKey",
)

SUPPLIER_PROFILE = EntityProfile(
    entity_type=ENTITY_SUPPLIER,
    record_model=CanonicalSupplier,
    identity=company_qualified_identity,
    display_path="AccNo",
    identity_path=VENDOR_AUTOKEY_PATH,
)

CUSTOMER_PROFILE = EntityProfile(
    entity_type=ENTITY_CUSTOMER,
    record_model=CanonicalCustomer,
    identity=company_qualified_identity,
    display_path="AccNo",
    identity_path=VENDOR_AUTOKEY_PATH,
)

# ── plan 22 S4 masters fan-out (AC-22-23) ─────────────────────────────────────
# These five are DB-source ONLY - there is no confirmed AutoCount API payload
# behind them (``services/company_service.py``'s ``SEEDED_ENTITIES`` guard), so
# their ``identity``/``display_path``/``identity_path`` below are the profile's
# API-path defaults ONLY in shape; every real task runs through
# ``flat_profile()``, which re-points identity at ``flat_source_ref`` (masters:
# company-qualified; sales_agent: the shared ``agent:{CODE}`` ref via
# ``UNQUALIFIED_REF_ENTITIES`` below) regardless of what is registered here.
PRODUCT_CATEGORY_PROFILE = EntityProfile(
    entity_type=ENTITY_PRODUCT_CATEGORY,
    record_model=CanonicalProductCategory,
    identity=company_qualified_identity,
    display_path="Code",
    identity_path="Code",
)

UNIT_OF_MEASURE_PROFILE = EntityProfile(
    entity_type=ENTITY_UNIT_OF_MEASURE,
    record_model=CanonicalUnitOfMeasure,
    identity=company_qualified_identity,
    display_path="Code",
    identity_path="Code",
)

WAREHOUSE_PROFILE = EntityProfile(
    entity_type=ENTITY_WAREHOUSE,
    record_model=CanonicalWarehouse,
    identity=company_qualified_identity,
    display_path="Code",
    identity_path="Code",
)

PRODUCT_PROFILE = EntityProfile(
    entity_type=ENTITY_PRODUCT,
    record_model=CanonicalProduct,
    identity=company_qualified_identity,
    display_path="Code",
    identity_path="Code",
)

SALES_AGENT_PROFILE = EntityProfile(
    entity_type=ENTITY_SALES_AGENT,
    record_model=CanonicalSalesAgent,
    identity=company_qualified_identity,
    display_path="Code",
    identity_path="Code",
)

# AUTOCOUNT-USERS-SS - AutoCount's ``Users`` table, flat like brand; the ref is
# company-qualified, so one UserID in two books stays two records.
USER_PROFILE = EntityProfile(
    entity_type=ENTITY_USER,
    record_model=CanonicalUser,
    identity=company_qualified_identity,
    display_path="UserID",
    identity_path="UserID",
)

# sprint-5/08 (AC-08-31) - the open REST API's ``ItemBrand`` lookup. Every
# real task runs FLAT (``flat_profile``, exactly like its five DB-fan-out
# siblings above) whether fed by an ``autocount_http`` task or a ``sql_db``
# one (AC-08-31: "a DB task can feed it too").
BRAND_PROFILE = EntityProfile(
    entity_type=ENTITY_BRAND,
    record_model=CanonicalBrand,
    identity=company_qualified_identity,
    display_path="Code",
    identity_path="Code",
)

# Plan 37 - the open REST API's ``ItemClass`` list, flat like brand.
ITEM_CLASS_PROFILE = EntityProfile(
    entity_type=ENTITY_ITEM_CLASS,
    record_model=CanonicalItemClass,
    identity=company_qualified_identity,
    display_path="Code",
    identity_path="Code",
)

# Plan 60 - the open REST API's Terms list, flat like item class; the ref is
# minted from the preset key ``DisplayTerm`` (company-qualified).
PAYMENT_TERM_PROFILE = EntityProfile(
    entity_type=ENTITY_PAYMENT_TERM,
    record_model=CanonicalPaymentTerm,
    identity=company_qualified_identity,
    display_path="DisplayTerm",
    identity_path="DisplayTerm",
)

# sprint-5/14 section 11 (D23-D25) - the open REST API's `branchbypage` rows.
# Runs FLAT like brand; `flat_source_ref` mints the CRM's own
# `{book}:BR:{AccNo}:{BranchCode}` (the engine's `database_name` is the BOOK for
# this entity). The raw vendor row rides in `source_record` (D24).
BRANCH_PROFILE = EntityProfile(
    entity_type=ENTITY_BRANCH,
    record_model=CanonicalBranch,
    identity=lambda raw, scope: flat_source_ref(
        raw, database_name=scope, key_columns=("AccNo", "BranchCode"),
        entity_type=ENTITY_BRANCH,
    ),
    display_path="BranchCode",
    identity_path="AccNo, BranchCode",
    raw_record_field="source_record",
)

# sprint-5/10 S5b (AC-10-39/80/81) - a combine-carrying task runs through
# ``flat_profile`` exactly like the masters fan-out above: identity and the
# display path below are placeholders whose real values (the combine step's
# own ``groupBy`` columns) ``flat_profile`` re-derives at task-save time -
# every real stock task runs flat regardless of what is registered here.
STOCK_BALANCE_PULL_METADATA_MAP: Dict[str, Any] = {
    "dropCounts": {"zero": "zeroPairs", "negative": "negativePairs"},
    "dropRows": {"negative": "negativePairList"},
    "roundedCountAs": "fractionalPairs",
    "excludedNonzeroCountAs": "excludedNonzeroCount",
}

STOCK_BALANCE_PROFILE = EntityProfile(
    entity_type=ENTITY_STOCK_BALANCE,
    record_model=CanonicalStockBalance,
    identity=company_qualified_identity,
    display_path="item_code",
    identity_path="item_code",
    pull_metadata_map=STOCK_BALANCE_PULL_METADATA_MAP,
)

# ── plan 22 S5 documents (AC-22-24) - DB-source ONLY, same reasoning as the S4
# masters fan-out above: no confirmed AutoCount API payload backs a document
# task, so `identity`/`display_path`/`identity_path` below are API-path-shape
# defaults ONLY; every real task runs through `flat_profile`, which re-points
# identity at `flat_source_ref` regardless of what is registered here. What
# DOES carry through `flat_profile` unchanged is `line_model`/`detail_key`/
# `line_ref_prefix` - a document's lines are real, fetched by a second query
# (`sql_source.source.SqlDbSource`), nested under `SQL_DOC_LINES_KEY`.
SALES_ORDER_PROFILE = EntityProfile(
    entity_type=ENTITY_SALES_ORDER,
    record_model=CanonicalSalesOrder,
    identity=doc_key_identity,
    display_path="DocNo",
    line_model=CanonicalSalesOrderLine,
    detail_key=SQL_DOC_LINES_KEY,
    identity_path="DocKey",
    line_ref_prefix=True,
    line_fulfilled_field="qty_delivered",
)

PURCHASE_ORDER_PROFILE = EntityProfile(
    entity_type=ENTITY_PURCHASE_ORDER,
    record_model=CanonicalPurchaseOrder,
    identity=doc_key_identity,
    display_path="DocNo",
    line_model=CanonicalPurchaseOrderLine,
    detail_key=SQL_DOC_LINES_KEY,
    identity_path="DocKey",
    line_ref_prefix=True,
    line_fulfilled_field="qty_received",
)

# sprint-5/02 S3 (addendum section 3) - a LINE-SET entity on Sorento's side,
# but an ordinary document on the ESB's own fetch/mapping side: same shape as
# the PO family (a receiving document), zero engine changes needed here.
SHIPPING_ORDER_PROFILE = EntityProfile(
    entity_type=ENTITY_SHIPPING_ORDER,
    record_model=CanonicalShippingOrder,
    identity=doc_key_identity,
    display_path="DocNo",
    line_model=CanonicalShippingOrderLine,
    detail_key=SQL_DOC_LINES_KEY,
    identity_path="DocKey",
    line_ref_prefix=True,
    line_fulfilled_field="qty_received",
)

# AC-CANCEL-PULL - Cancel SO / Cancel PO / Consignment / Consignment Return.
# Same document shape as SO/PO/SPO (lines nested under `SQL_DOC_LINES_KEY`,
# line refs prefixed with the header ref). No `line_fulfilled_field`: these
# lines carry no "delivered/received" quantity: the `lines.*` aggregates
# count every line as fully open (fulfilled = 0) over `qty`, and their
# presets use a `Cancelled`-only status formula.
LINKED_DOCUMENT_PROFILES: Dict[str, EntityProfile] = {
    entity_type: EntityProfile(
        entity_type=entity_type,
        record_model=model,
        identity=doc_key_identity,
        display_path="DocNo",
        line_model=LINKED_DOCUMENT_LINE_MODELS[entity_type],
        detail_key=SQL_DOC_LINES_KEY,
        identity_path="DocKey",
        line_ref_prefix=True,
        line_ordered_field="qty",
        # The wire is the raw vendor-shaped row (CRM #1623, doc-feed shape).
        raw_record_field="source_record",
    )
    for entity_type, model in LINKED_DOCUMENT_MODELS.items()
}

# Plan 32 - billing documents (contract 2.6): the order-family shape (lines
# nested, line refs prefixed with the header ref) plus the link minting.
BILLING_DOCUMENT_PROFILES: Dict[str, EntityProfile] = {
    entity_type: EntityProfile(
        entity_type=entity_type,
        record_model=model,
        identity=doc_key_identity,
        display_path="DocNo",
        line_model=CanonicalBillingDocumentLine,
        detail_key=SQL_DOC_LINES_KEY,
        identity_path="DocKey",
        line_ref_prefix=True,
        line_ordered_field="quantity",
        billing_line_links=True,
    )
    for entity_type, model in BILLING_DOCUMENT_MODELS.items()
}

# Plan 32 (D8) - one debtor per record, its open AR items as the lines; an
# item's ref is the billing document's own ref, never prefixed.
AR_OUTSTANDING_PROFILE = EntityProfile(
    entity_type=ENTITY_AR_OUTSTANDING,
    record_model=CanonicalArOutstanding,
    identity=doc_key_identity,
    display_path="DebtorCode",
    line_model=CanonicalArOutstandingDocument,
    detail_key=SQL_DOC_LINES_KEY,
    identity_path="DebtorKey",
    line_ref_prefix=False,
    ar_document_refs=True,
)

# SS-AR-KNOCKOFFS - one knocked-off invoice / debit note per record, its
# paying documents as the lines (`{record ref}:{PAY|CN}:{DocKey}`, identity
# only - never on the wire).
AR_KNOCKOFFS_PROFILE = EntityProfile(
    entity_type=ENTITY_AR_KNOCKOFFS,
    record_model=CanonicalArKnockoffs,
    identity=doc_key_identity,
    display_path="DocNo",
    line_model=CanonicalArKnockoffLine,
    detail_key=SQL_DOC_LINES_KEY,
    identity_path="DocRef",
    line_ref_prefix=True,
    line_ordered_field="amount",
)

# AR-DOCS-FEED-SS - one receivable document per record; its payment lines and its
# matches are the lines (`{record ref}:{P|M}:{key}`, identity only).
AR_DOCUMENTS_PROFILE = EntityProfile(
    entity_type=ENTITY_AR_DOCUMENTS,
    record_model=CanonicalArDocument,
    identity=doc_key_identity,
    display_path="DocNo",
    line_model=CanonicalArDocumentLine,
    detail_key=SQL_DOC_LINES_KEY,
    identity_path="DocRef",
    line_ref_prefix=True,
    line_ordered_field="amount",
)

# SS-GL-JOURNALS - one company-month per record, its GL lines as the lines.
# A line's ref is `{db}:JE:{SourceKey}:{GLDtlKey}` (contract 2.19), so it is
# scoped by the database + `JE` marker, NOT prefixed by the month's own ref.
GL_JOURNAL_LINES_PROFILE = EntityProfile(
    entity_type=ENTITY_GL_JOURNAL_LINES,
    record_model=CanonicalGlJournalLines,
    identity=doc_key_identity,
    display_path="Period",
    line_model=CanonicalGlJournalLine,
    detail_key=SQL_DOC_LINES_KEY,
    identity_path="Period",
    line_ref_prefix=False,
    line_ref_marker=GL_JOURNAL_REF_CODE,
    line_ordered_field="amount",
)

# GL-ACCOUNTS-SS - one book per record, its accounts as the lines. An
# account's internal ref is `{db}:GL:{AccNo}` (never on the wire), scoped by
# the database + `GL` marker like the journal lines.
GL_ACCOUNTS_PROFILE = EntityProfile(
    entity_type=ENTITY_GL_ACCOUNTS,
    record_model=CanonicalGlAccounts,
    identity=doc_key_identity,
    display_path="Book",
    line_model=CanonicalGlAccount,
    detail_key=SQL_DOC_LINES_KEY,
    identity_path="Book",
    line_ref_prefix=False,
    line_ref_marker=GL_ACCOUNTS_REF_CODE,
    # No quantity on an account: the default (an unset field) counts zero.
)

ENTITY_PROFILES: Dict[str, EntityProfile] = {
    GRN_PROFILE.entity_type: GRN_PROFILE,
    SUPPLIER_PROFILE.entity_type: SUPPLIER_PROFILE,
    CUSTOMER_PROFILE.entity_type: CUSTOMER_PROFILE,
    PRODUCT_CATEGORY_PROFILE.entity_type: PRODUCT_CATEGORY_PROFILE,
    UNIT_OF_MEASURE_PROFILE.entity_type: UNIT_OF_MEASURE_PROFILE,
    WAREHOUSE_PROFILE.entity_type: WAREHOUSE_PROFILE,
    PRODUCT_PROFILE.entity_type: PRODUCT_PROFILE,
    SALES_AGENT_PROFILE.entity_type: SALES_AGENT_PROFILE,
    USER_PROFILE.entity_type: USER_PROFILE,
    BRAND_PROFILE.entity_type: BRAND_PROFILE,
    ITEM_CLASS_PROFILE.entity_type: ITEM_CLASS_PROFILE,
    PAYMENT_TERM_PROFILE.entity_type: PAYMENT_TERM_PROFILE,
    BRANCH_PROFILE.entity_type: BRANCH_PROFILE,
    STOCK_BALANCE_PROFILE.entity_type: STOCK_BALANCE_PROFILE,
    SALES_ORDER_PROFILE.entity_type: SALES_ORDER_PROFILE,
    PURCHASE_ORDER_PROFILE.entity_type: PURCHASE_ORDER_PROFILE,
    SHIPPING_ORDER_PROFILE.entity_type: SHIPPING_ORDER_PROFILE,
    **LINKED_DOCUMENT_PROFILES,
    **BILLING_DOCUMENT_PROFILES,
    AR_OUTSTANDING_PROFILE.entity_type: AR_OUTSTANDING_PROFILE,
    AR_KNOCKOFFS_PROFILE.entity_type: AR_KNOCKOFFS_PROFILE,
    AR_DOCUMENTS_PROFILE.entity_type: AR_DOCUMENTS_PROFILE,
    GL_JOURNAL_LINES_PROFILE.entity_type: GL_JOURNAL_LINES_PROFILE,
    GL_ACCOUNTS_PROFILE.entity_type: GL_ACCOUNTS_PROFILE,
}


def flat_profile(entity_type: str, key_columns: Sequence[str]) -> EntityProfile:
    """The entity's profile re-pointed at FLAT rows (plan 22 §2.5).

    Identity is minted from the task's key columns and the display path is the
    first key column. ``line_model``/``detail_key``/``line_ref_prefix`` carry
    through UNCHANGED from the base profile (S5) - a master's are all
    None/False (masters are flat, no change from before S5); a document's
    point at ``SQL_DOC_LINES_KEY`` so `SqlDbSource`'s per-header line fetch
    (nested there) maps through the SAME engine a nested API envelope would.
    The CANONICAL MODEL is untouched either way, so the sink still receives
    exactly the shape it would over an API path.
    """
    base = profile_for(entity_type)
    columns = [str(c) for c in key_columns if str(c).strip()]

    def identity(raw: Dict[str, Any], database_name: str) -> str:
        return flat_source_ref(
            raw,
            database_name=database_name,
            key_columns=columns,
            entity_type=entity_type,
        )

    return EntityProfile(
        entity_type=base.entity_type,
        record_model=base.record_model,
        identity=identity,
        display_path=columns[0] if columns else base.display_path,
        line_model=base.line_model,
        detail_key=base.detail_key,
        identity_path=", ".join(columns) or base.identity_path,
        line_ref_prefix=base.line_ref_prefix,
        line_ref_marker=base.line_ref_marker,
        line_fulfilled_field=base.line_fulfilled_field,
        line_ordered_field=base.line_ordered_field,
        raw_record_field=base.raw_record_field,
        billing_line_links=base.billing_line_links,
        ar_document_refs=base.ar_document_refs,
    )


def profile_for_task(
    entity_type: str, source_impl: str, source_config: Optional[Dict[str, Any]]
) -> Optional[EntityProfile]:
    """The profile for the shape of the rows a task's source gives. ``None`` =
    the entity's own (the vendor envelope). A database or open REST task gives
    FLAT rows, whose identity is the task's own key columns."""
    from .models import SOURCE_IMPL_AUTOCOUNT_HTTP, SOURCE_IMPL_SQL_DB  # models imports this module's readers

    if source_impl not in (SOURCE_IMPL_SQL_DB, SOURCE_IMPL_AUTOCOUNT_HTTP):
        return None
    name = "keyColumns" if source_impl == SOURCE_IMPL_SQL_DB else "keyFields"
    return flat_profile(entity_type, (source_config or {}).get(name) or [])


class UnknownEntityProfile(Exception):
    """A configured entity has no profile. LOUD - mapping it as a GRN would
    produce a canonical record of the wrong shape and no error at all."""


def profile_for(entity_type: str) -> EntityProfile:
    profile = ENTITY_PROFILES.get(entity_type)
    if profile is None:
        raise UnknownEntityProfile(
            f"No AutoCount entity profile registered for '{entity_type}'."
        )
    return profile


class MappingEngine:
    """Applies mapping ROWS to raw vendor records. Holds no per-customer
    knowledge itself - everything customer-specific arrives as rows.

    One engine per (company, entity); build it from ``ac_field_mapping`` via
    ``MappingEngine.from_rows``.
    """

    def __init__(
        self,
        rows: Sequence[MappingRow],
        *,
        detail_key: Optional[str] = None,
        entity_type: str = ENTITY_GOODS_RECEIVED_NOTE,
        profile: Optional[EntityProfile] = None,
        database_name: str = "",
        # Plan 32 (D6) - the company's doc-feed book, which a billing line
        # sourced from a delivery order is linked under (`{book}:DO:...`).
        # `''` = none: a DO-sourced line is then a named error, never pushed
        # unlinked (`http_source.book.billing_link_book`).
        link_book: str = "",
    ):
        enabled = [row for row in rows if row.is_enabled]
        self.header_rows = [r for r in enabled if r.scope == SCOPE_HEADER]
        self.line_rows = [r for r in enabled if r.scope == SCOPE_LINE]
        self.profile = profile or profile_for(entity_type)
        self.entity_type = self.profile.entity_type
        # Per-entity, from config - GRN is GRDTL, DO is DODTL. Never guessed.
        # ``None`` means "use the profile's", NOT "no lines": an explicit
        # override still wins, so a customer whose wrapper renames the array can
        # be fixed from config.
        self.detail_key = detail_key if detail_key is not None else self.profile.detail_key
        # The company this engine maps FOR. Masters mint a company-qualified
        # ``source_ref`` from it (AC-14-10); a document's ``ref_*`` transforms
        # (plan 22 S5) use it the SAME way to mint the master refs a line/
        # header points AT.
        self.database_name = database_name
        self.link_book = (link_book or "").strip()
        # INSTANCE-bound transform table (plan 22 S5): the module-level
        # ``TRANSFORMS`` entries plus this engine's own ``ref_*`` closures -
        # everything else about ``MappingRow.coerce`` is unchanged.
        self._transforms: Dict[str, Callable[[Any], Any]] = dict(TRANSFORMS)
        for transform_name, ref_entity_type in REF_TRANSFORM_ENTITIES.items():
            self._transforms[transform_name] = self._ref_transform(ref_entity_type)
        self._record_fields = self.profile.record_fields()
        self._line_fields = self.profile.line_fields()
        # Customer only: the two limits, where an empty value is sent as 0.
        self._limit_fields = getattr(self.profile.record_model, "LIMIT_FIELDS", ())
        # Declared field types, for coercing a FORMULA row's output (AC-16-04).
        self._record_field_types = _field_type_tokens(self.profile.record_model)
        self._line_field_types = _field_type_tokens(self.profile.line_model)

    def _ref_transform(self, ref_entity_type: str) -> Callable[[Any], Any]:
        """Bind ``mint_master_ref`` to THIS engine's ``database_name`` - the
        thing a module-level pure transform cannot do (plan 22 S5).

        NOTE (plan 14 section 11, N4): for a ``branch`` task ``database_name``
        is the BOOK (the identity scope), not a database name. That is safe
        because no ``ref_*`` transform can ever be saved on a branch row (the
        mapping save refuses a ref transform on any non-ref target, and branch
        has none); a hand-written row would only fail the save gate."""

        def transform(value: Any) -> Optional[str]:
            return mint_master_ref(
                value, database_name=self.database_name, entity_type=ref_entity_type
            )

        return transform

    def _mint_plan32_line_refs(self, values: Dict[str, Any]) -> Optional[Tuple[str, str]]:
        """Plan 32 - mint the refs a billing line / AR item points at, in
        place on ``values``. Returns ``(field, reason)`` for a line that must
        fail its document, else ``None``.

        Billing (D6, contract 14.3; owner rule: exact links only): ``SO`` ->
        ``{database}:{SO DocKey}:{DtlKey}`` (the SO line's own ref), ``DO`` ->
        ``{book}:DO:{DO DocKey}:{DtlKey}``, ``IV`` -> ``{database}:IV:{IV
        DocKey}:{DtlKey}``. A missing source key, an unresolved source line or
        any other type sends no ref (type + number only). A DO-sourced line
        with a resolved DO line but no doc-feed book FAILS: it would otherwise
        reach the CRM silently unlinked.

        The DO DocKey is the preset's ``DODTL`` join (plan 35, crew ruling 27
        Oct, the grant exists). A 2025-26 DO line carries only ``FromDocNo``
        (``FromDocDtlKey`` NULL): it sends type + number, the DO header link,
        and no line ref - never a line guessed from the DO number."""
        if self.profile.billing_line_links:
            values["from_line_ref"] = None
            kind = (t_string(values.get("from_doc_type")) or "").upper()
            line_key = values.get("from_doc_line_key")
            if line_key is not None:
                if kind == BILLING_LINK_SO and values.get("link_so_doc_key") is not None:
                    values["from_line_ref"] = (
                        f"{self.database_name}:{values['link_so_doc_key']}:{line_key}"
                    )
                elif kind == BILLING_LINK_IV and values.get("link_iv_doc_key") is not None:
                    values["from_line_ref"] = (
                        f"{self.database_name}:{BILLING_LINK_IV}:"
                        f"{values['link_iv_doc_key']}:{line_key}"
                    )
                elif kind == BILLING_LINK_DO and values.get("link_do_doc_key") is not None:
                    if not self.link_book:
                        return (
                            "from_line_ref",
                            "this line comes from a delivery order but the company has "
                            "no doc-feed book (configure its Delivery Orders feed first), "
                            "so it cannot be linked to its DO line",
                        )
                    values["from_line_ref"] = (
                        f"{self.link_book}:{BILLING_LINK_DO}:"
                        f"{values['link_do_doc_key']}:{line_key}"
                    )
        if self.profile.ar_document_refs:
            code = (t_string(values.get("ar_doc_type")) or "").upper()
            key = values.get("ar_doc_key")
            if code not in BILLING_DOCUMENT_REF_CODES.values():
                return (
                    "ar_doc_type",
                    f"'{values.get('ar_doc_type')}' is not a billing document type "
                    f"(one of {', '.join(BILLING_DOCUMENT_REF_CODES.values())})",
                )
            if key is None:
                return ("ar_doc_key", "the AR item names no billing document key")
            values["source_ref"] = f"{self.database_name}:{code}:{key}"
        return None

    def _billing_do_refs(self, lines: Sequence[Any]) -> List[str]:
        """DELIVERY-BRANCH-S5-SS (contract 2.20) - the distinct DO header refs
        (``{book}:DO:{DocKey}``, the DO feed's own ``source_ref``) a billing
        document's lines came from, in first-seen line order. Read off the
        SAME exact ``DODTL`` key link ``_mint_plan32_line_refs`` mints the
        line's ``from_line_ref`` from: a line with only a DO number (no line
        key) names no DO here either. ``[]`` when none (or no book: such a
        line already failed its document there)."""
        refs: List[str] = []
        if not self.link_book:
            return refs
        for line in lines:
            kind = (t_string(getattr(line, "from_doc_type", None)) or "").upper()
            doc_key = getattr(line, "link_do_doc_key", None)
            if kind != BILLING_LINK_DO or doc_key is None:
                continue
            ref = f"{self.link_book}:{BILLING_LINK_DO}:{doc_key}"
            if ref not in refs:
                refs.append(ref)
        return refs

    def _einvoice_keys(self, raw: Dict[str, Any]) -> List[str]:
        """EINVOICE-LINK-SS - the e-invoice fields this document really holds,
        in ``EINVOICE_FIELDS`` order: an ENABLED header row targets it AND its
        source column is in the row AND the book's header table has that
        column. The preset query reads a missing column as NULL (so the book
        keeps syncing) and lists the real ones in ``EInvoiceColumns``; a
        query without that list (hand-written) is trusted for what it selects.
        Only these keys reach the wire: absent keeps the CRM copy, null clears."""
        from .canonical.documents import CanonicalBillingDocument
        from .presets import EINVOICE_PRESENCE_COLUMN

        listed = resolve_path(raw, EINVOICE_PRESENCE_COLUMN)
        have = None if listed is _MISSING else {
            part.strip() for part in str(listed or "").split(",") if part.strip()
        }
        keys: List[str] = []
        for field in CanonicalBillingDocument.EINVOICE_FIELDS:
            for row in self.header_rows:
                if row.canonical_field != field:
                    continue
                if resolve_path(raw, row.source_path) is _MISSING:
                    continue
                if have is not None and row.source_path not in have:
                    continue
                keys.append(field)
                break
        return keys

    def _header_facts(self, raw: Dict[str, Any], lines: Sequence[Any]) -> Dict[str, Any]:
        """The NAMED-variable fact dict a header formula may reference
        (sprint-5/02, AC-02-07/09): the header's own raw record verbatim
        (so ``Cancelled`` resolves straight off the source row) PLUS, for
        every document entity, the ``lines.*`` aggregates over the
        ALREADY-MAPPED line objects (AC-CANCEL-PULL: a profile with no
        ``line_fulfilled_field`` counts nothing as fulfilled).

        ``outstanding`` per line is ``max(0, ordered - fulfilled)`` - a line
        somehow over-delivered/over-received never goes NEGATIVE and cancel
        out another line's genuine shortfall in the sum.
        """
        facts: Dict[str, Any] = dict(raw)
        if not is_document_entity(self.entity_type):
            return facts
        ordered_field = self.profile.line_ordered_field
        # AC-CANCEL-PULL - None (the linked documents) = nothing fulfilled.
        fulfilled_field = self.profile.line_fulfilled_field
        zero = Decimal("0")
        ordered_sum = zero
        fulfilled_sum = zero
        outstanding_sum = zero
        open_count = 0
        for line in lines:
            ordered = getattr(line, ordered_field, None) or zero
            fulfilled = (getattr(line, fulfilled_field, None) if fulfilled_field else None) or zero
            outstanding = ordered - fulfilled
            if outstanding < zero:
                outstanding = zero
            ordered_sum += ordered
            fulfilled_sum += fulfilled
            outstanding_sum += outstanding
            if outstanding > zero:
                open_count += 1
        facts.update({
            "lines.count": len(lines),
            "lines.open_count": open_count,
            "lines.ordered_sum": ordered_sum,
            "lines.fulfilled_sum": fulfilled_sum,
            "lines.outstanding_sum": outstanding_sum,
        })
        return facts

    # ── one document ──────────────────────────────────────────────────────

    def map_document(self, raw: Dict[str, Any]) -> MappedDocument:
        """Map ONE raw vendor record. Collects EVERY field error rather than
        stopping at the first - an operator fixing a mapping wants the whole
        list, not one error per sync cycle."""
        errors: List[FieldError] = []
        doc_no = t_string(read_path(raw, self.profile.display_path))

        # Identity FIRST, so every error below can name the record. A failure
        # here is recorded and mapping continues: the operator gets the whole
        # error list in one pass rather than one error per sync cycle.
        source_ref = ""
        try:
            source_ref = self.profile.identity(raw, self.database_name)
        except IdentityError as exc:
            errors.append(
                FieldError(
                    field="source_ref",
                    source_path=self.profile.identity_path,
                    reason=str(exc),
                    doc_no=doc_no,
                )
            )
        doc_key = source_ref

        #     !!  LINES MAP BEFORE THE HEADER (sprint-5/02, AC-02-07).  !!
        # A document's `status` (and any other header formula) may reference
        # the mapped LINES' own aggregate facts (`lines.open_count`, …) - so
        # the line pass must complete FIRST and its aggregates be computed
        # BEFORE the header row is evaluated. Reordered from the original
        # header-then-lines pass (a pure internals change - the header ref
        # composition below is unaffected, since `doc_key`/`source_ref`
        # already resolved above from identity, never from header mapping).
        lines: List[CanonicalLine] = []
        details: List[Any] = []
        if self.detail_key is not None:
            details = raw.get(self.detail_key)
            if details is None:
                details = []
            if not isinstance(details, list):
                errors.append(
                    FieldError(
                        field="lines",
                        source_path=self.detail_key,
                        reason=f"expected a list of detail lines, got {type(details).__name__}",
                        doc_key=doc_key,
                        doc_no=doc_no,
                    )
                )
                details = []

        for index, detail in enumerate(details, start=1):
            if not isinstance(detail, dict):
                errors.append(
                    FieldError(
                        field="lines",
                        source_path=f"{self.detail_key}[{index}]",
                        reason="detail line was not an object",
                        line_no=index,
                        doc_key=doc_key,
                        doc_no=doc_no,
                    )
                )
                continue
            values, extras = self._apply(
                self.line_rows,
                detail,
                fields=self._line_fields,
                errors=errors,
                doc_key=doc_key,
                doc_no=doc_no,
                line_no=index,
                field_types=self._line_field_types,
            )
            values.setdefault("line_no", index)
            values["extras"] = extras
            #     !!  LINE REF COMPOSITION - DOCUMENTS ONLY (plan 22 S5).  !!
            # The mapped ``source_ref`` above is the bare line key (DtlKey);
            # here it becomes ``{header_source_ref}:{line_key}`` (Appendix A6)
            # - composed AFTER mapping (the header's own ref is not known
            # until identity resolves above) and ONLY when the profile opts in
            # (``line_ref_prefix`` - a GRN line's ref stays untouched, S1
            # regression pin). A blank/missing line key is left alone; the
            # canonical line model's own validation names it if required.
            if self.profile.line_ref_prefix and doc_key and values.get("source_ref"):
                values["source_ref"] = f"{doc_key}:{values['source_ref']}"
            elif self.profile.line_ref_marker and values.get("source_ref"):
                company = (self.database_name or "").strip()
                if company:
                    values["source_ref"] = (
                        f"{company}:{self.profile.line_ref_marker}:{values['source_ref']}"
                    )
                else:
                    values["source_ref"] = ""
            # SS-PACKAGE-LINES - a billing CHILD line names its parent by the
            # parent line's own composed ref. `parent_dtl_key` is only in
            # `values` when the line model declares it (billing lines); 0 or
            # NULL is a top-level / parent line and mints nothing. Normalised
            # first (review): an operator-remapped `string` transform hands
            # "0" here, which must not mint a ref on every parent line. A
            # non-integer stays as mapped, for the line model to name.
            parent_key = values.get("parent_dtl_key")
            try:
                parent_key = t_int(parent_key)
            except TransformError:
                parent_key = None
            if self.profile.line_ref_prefix and doc_key and parent_key not in (None, 0):
                values["parent_line_ref"] = f"{doc_key}:{parent_key}"
            #     !!  LINE LINKAGE MINTING (sprint-5/06, AC-06-05..09).  !!
            # Same spot as the ref composition above: AFTER `_apply`
            # (mapped input values are ready), BEFORE the canonical line
            # model is constructed. `values` only ever carries a
            # `from_*_doc_key`/`from_*_line_key`/`from_so_external_*` entry
            # when the profile's OWN line model declares that field
            # (`_apply` only writes a canonical target that is `in fields`)
            # - so this is a correct no-op for `sales_order`, whose line
            # model declares none of them, with no entity-type branch
            # needed here. The ref format is the SAME `{database}:{DocKey}
            # :{DtlKey}` scheme the line's own `source_ref` just got above.
            so_doc_key = values.get("from_so_doc_key")
            so_line_key = values.get("from_so_line_key")
            # SS-PO-LINK-NULL: AutoCount reports "no SO link" on a row as
            # `FromSODtlKey 0`, not NULL - a 0 (or "0" via a `string`
            # transform) must never mint a dangling `{db}:{DocKey}:0` ref.
            # Same normalise-then-guard as `parent_key` above.
            try:
                so_line_key_norm = t_int(so_line_key)
            except TransformError:
                so_line_key_norm = so_line_key
            if so_doc_key is not None and so_line_key_norm not in (None, 0):
                values["from_so_line_ref"] = f"{self.database_name}:{so_doc_key}:{so_line_key}"
            po_doc_key = values.get("from_po_doc_key")
            po_line_key = values.get("from_po_line_key")
            if po_doc_key is not None and po_line_key is not None:
                values["from_po_line_ref"] = f"{self.database_name}:{po_doc_key}:{po_line_key}"
            ext_db = values.get("from_so_external_db")
            if ext_db is not None:
                # A key that does not resolve in THIS book never sits in a
                # same-book ref field (D6) - the object is minted ONLY when
                # `db` itself is set, even if the other three are.
                values["from_so_external"] = {
                    "db": ext_db,
                    "doc_key": values.get("from_so_external_doc_key"),
                    "doc_no": values.get("from_so_external_doc_no"),
                    "dtl_key": values.get("from_so_external_line_key"),
                }
            link_error = self._mint_plan32_line_refs(values)
            if link_error is not None:
                errors.append(
                    FieldError(
                        field=link_error[0],
                        source_path=f"{self.detail_key}[{index}]",
                        reason=link_error[1],
                        line_no=index,
                        doc_key=doc_key,
                        doc_no=doc_no,
                    )
                )
                continue
            try:
                lines.append(self.profile.line_model(**values))
            except Exception as exc:  # noqa: BLE001 - a model reject is a field error
                # Same guard as the header below, and for the same reason: a
                # mapping row is OPERATOR-EDITABLE DATA, so a row can hand the
                # model a value pydantic rejects (``qty`` mapped ``string``, a
                # UOM landing in a Decimal field). Unguarded, that ValidationError
                # escapes map_document → _stage_documents → run_autocount_sync
                # and kills the WHOLE batch, losing every sibling GRN - exactly
                # what AC-13-10 forbids. Named, line-scoped, document-local.
                errors.append(
                    FieldError(
                        field="line",
                        source_path=f"{self.detail_key}[{index}]",
                        reason=f"canonical line rejected the mapped values: {exc}",
                        line_no=index,
                        doc_key=doc_key,
                        doc_no=doc_no,
                    )
                )
                continue

        header, header_extras = self._apply(
            self.header_rows,
            raw,
            fields=self._record_fields,
            errors=errors,
            doc_key=doc_key,
            doc_no=doc_no,
            line_no=None,
            field_types=self._record_field_types,
            facts=self._header_facts(raw, lines),
        )

        if errors:
            # All-or-nothing per document (D13/AC-13-10): no partial record.
            return MappedDocument(record=None, errors=errors, raw=raw, doc_no=doc_no)

        # Identity is minted into the CANONICAL SHAPE (D2/AC-14-10) - never at
        # push time - so the staged record, its diff and the pushed record all
        # key on one string.
        header["source_ref"] = source_ref
        header["entity_type"] = self.entity_type
        header["extras"] = header_extras
        if self.profile.raw_record_field:
            header[self.profile.raw_record_field] = dict(raw)
        if self.profile.line_model is not None:
            header["lines"] = lines
        if self.profile.billing_line_links:
            header["do_refs"] = self._billing_do_refs(lines)
            header["einvoice_keys"] = self._einvoice_keys(raw)
        try:
            record = self.profile.record_model(**header)
        except Exception as exc:  # noqa: BLE001 - a model reject is a field error
            return MappedDocument(
                record=None,
                errors=[
                    FieldError(
                        field="document",
                        source_path="-",
                        reason=f"canonical record rejected the mapped values: {exc}",
                        doc_key=doc_key,
                        doc_no=doc_no,
                    )
                ],
                raw=raw,
                doc_no=doc_no,
            )
        return MappedDocument(record=record, errors=[], raw=raw, doc_no=doc_no)

    def map_batch(self, records: Sequence[Dict[str, Any]]) -> List[MappedDocument]:
        """Map many. Each document stands alone - one failure never contaminates
        a sibling (AC-13-10)."""
        return [self.map_document(raw) for raw in records]

    # ── whole-mapping SIMULATION (slice 16, AC-16-30) ─────────────────────────

    def project_document(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        """Run the REAL mapping over a mock record and return a LEGIBLE
        per-field projection PLUS the authoritative all-or-nothing verdict.

        Unlike ``map_document`` (which discards partial values when any field
        fails), this evaluates each row INDEPENDENTLY so the operator sees every
        field's value or its error side-by-side (record-in → record-out,
        AC-16-30/31). It WRITES NOTHING - pure preview.
        """
        doc_no = t_string(read_path(raw, self.profile.display_path))
        try:
            source_ref: Optional[str] = self.profile.identity(raw, self.database_name)
        except IdentityError:
            source_ref = None

        line_projections: List[List[Dict[str, Any]]] = []
        if self.detail_key is not None:
            details = raw.get(self.detail_key)
            if isinstance(details, list):
                for detail in details:
                    if isinstance(detail, dict):
                        line_projections.append(
                            self._project_rows(
                                self.line_rows, detail, self._line_fields,
                                self._line_field_types, SCOPE_LINE,
                            )
                        )

        # The authoritative verdict (the exact record a real sync would push,
        # or None + the per-field errors it would reject on) - computed BEFORE
        # the header projection (sprint-5/02) so a header formula referencing
        # `lines.*` (AC-02-07) sees the SAME aggregate facts the real sync
        # would compute. When the document as a whole fails (any line error),
        # `mapped.record` is None and the header projection falls back to no
        # facts - a broken record's preview degrading gracefully, never a 500.
        mapped = self.map_document(raw)
        mapped_lines = (
            mapped.record.lines
            if mapped.record is not None and self.profile.line_model is not None
            else []
        )
        header_facts = self._header_facts(raw, mapped_lines)
        header_fields = self._project_rows(
            self.header_rows, raw, self._record_fields, self._record_field_types,
            SCOPE_HEADER, facts=header_facts,
        )
        record_payload: Optional[Dict[str, Any]] = None
        if mapped.record is not None:
            sink_payload = getattr(mapped.record, "sink_payload", None)
            record_payload = sink_payload() if callable(sink_payload) else mapped.record.comparable()

        return {
            "ok": mapped.ok,
            "sourceRef": source_ref or "",
            "docNo": doc_no,
            "record": record_payload,
            "headerFields": header_fields,
            "lineFields": line_projections,
            "errors": [e.as_dict() for e in mapped.errors],
        }

    def _project_rows(
        self,
        rows: Sequence[MappingRow],
        source: Dict[str, Any],
        fields: set,
        field_types: Dict[str, Optional[str]],
        scope: str,
        facts: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        types = field_types or {}
        for row in rows:
            raw_value = resolve_path(source, row.source_path)
            present = raw_value is not _MISSING
            entry: Dict[str, Any] = {
                "scope": scope,
                "sourcePath": row.source_path,
                "canonicalField": row.canonical_field,
                "present": present,
                "ok": True,
                "value": None,
                "error": None,
            }
            if not present:
                if row.is_required:
                    entry["ok"] = False
                    entry["error"] = "required by its mapping row but absent"
                out.append(entry)
                continue
            try:
                coerced = row.coerce(raw_value, self._transforms, facts)
                if row.formula and row.canonical_field in fields:
                    coerced = coerce_output(coerced, types.get(row.canonical_field))
                if row.canonical_field in self._limit_fields:
                    coerced = limit_amount(coerced)
            except TransformError as exc:
                entry["ok"] = False
                entry["error"] = str(exc)
                out.append(entry)
                continue
            if coerced is None and row.is_required:
                entry["ok"] = False
                entry["error"] = "required by its mapping row but the value was empty"
                out.append(entry)
                continue
            entry["value"] = _json_safe(coerced)
            out.append(entry)
        return out

    # ── internals ─────────────────────────────────────────────────────────

    def _apply(
        self,
        rows: Sequence[MappingRow],
        source: Dict[str, Any],
        *,
        fields: set,
        errors: List[FieldError],
        doc_key: str,
        doc_no: Optional[str],
        line_no: Optional[int],
        field_types: Optional[Dict[str, Optional[str]]] = None,
        facts: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        values: Dict[str, Any] = {}
        extras: Dict[str, Any] = {}
        types = field_types or {}
        for row in rows:
            raw_value = resolve_path(source, row.source_path)
            missing = raw_value is _MISSING

            if missing and row.is_required:
                errors.append(
                    FieldError(
                        field=row.canonical_field,
                        source_path=row.source_path,
                        reason="required by its mapping row but absent from the response",
                        line_no=line_no,
                        doc_key=doc_key,
                        doc_no=doc_no,
                    )
                )
                continue
            if missing:
                continue

            try:
                coerced = row.coerce(raw_value, self._transforms, facts)
                # A FORMULA row's output is coerced/validated to the target
                # field's declared type (AC-16-04). Named-transform rows already
                # return the right type, so they skip this. Extras (undeclared
                # target) have no declared type - the raw value is kept.
                if row.formula and row.canonical_field in fields:
                    coerced = coerce_output(coerced, types.get(row.canonical_field))
                if row.canonical_field in self._limit_fields:
                    coerced = limit_amount(coerced)
            except TransformError as exc:
                # NAMED per-field error - never a silent null (AC-13-09/16-03).
                errors.append(
                    FieldError(
                        field=row.canonical_field,
                        source_path=row.source_path,
                        reason=str(exc),
                        line_no=line_no,
                        doc_key=doc_key,
                        doc_no=doc_no,
                    )
                )
                continue

            if coerced is None and row.is_required:
                errors.append(
                    FieldError(
                        field=row.canonical_field,
                        source_path=row.source_path,
                        reason="required by its mapping row but the value was empty",
                        line_no=line_no,
                        doc_key=doc_key,
                        doc_no=doc_no,
                    )
                )
                continue

            if row.canonical_field in fields:
                values[row.canonical_field] = coerced
            else:
                # Undeclared target → the extras bag. This is what makes a
                # per-customer UDF a pure config change (AC-13-08).
                extras[row.canonical_field] = _json_safe(coerced)
        return values, extras


def _json_safe(value: Any) -> Any:
    """Extras land in a JSON column; Decimal/date are not JSON-serialisable."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    return value


# ── default GRN mapping (SEED DATA, not behaviour) ────────────────────────────
# Seeded into ``ac_field_mapping`` when a company is created. From that moment
# the DATABASE is the source of truth: this list is never consulted again, so an
# operator's edits are never silently reverted by a deploy. It is a starting
# point, deliberately not a fallback.
#
# Casing here is LITERAL vendor casing (GRN's ``DtlKey`` - DO's is ``Dtlkey``).

DEFAULT_GRN_MAPPING: Tuple[MappingRow, ...] = (
    # header
    MappingRow("DocNo", "doc_no", "string", SCOPE_HEADER),
    MappingRow("CreditorCode", "supplier_code", "string", SCOPE_HEADER),
    MappingRow("CompanyName", "supplier_name", "string", SCOPE_HEADER),
    MappingRow("DocDate", "doc_date", "date", SCOPE_HEADER),
    MappingRow("CurrencyCode", "currency_code", "string", SCOPE_HEADER),
    MappingRow("CurrencyRate", "currency_rate", "decimal", SCOPE_HEADER),
    MappingRow("Description", "description", "string", SCOPE_HEADER),
    MappingRow("NetTotal", "net_total", "decimal", SCOPE_HEADER),
    MappingRow("TaxTotal", "tax_total", "decimal", SCOPE_HEADER),
    MappingRow("FinalTotal", "total", "decimal", SCOPE_HEADER),
    MappingRow("Cancelled", "cancelled", "bool", SCOPE_HEADER),
    MappingRow("LastModified", "last_modified", "datetime", SCOPE_HEADER),
    MappingRow("LastModifiedUserID", "last_modified_user_id", "string", SCOPE_HEADER),
    MappingRow("CreatedTimeStamp", "created_at_source", "datetime", SCOPE_HEADER),
    MappingRow("CreatedUserID", "created_user_id", "string", SCOPE_HEADER),
    # lines - GRN detail casing is ``DtlKey`` (DO's is ``Dtlkey``; map literally)
    MappingRow("DtlKey", "source_ref", "string", SCOPE_LINE),
    MappingRow("ItemCode", "item_code", "string", SCOPE_LINE),
    MappingRow("Description", "description", "string", SCOPE_LINE),
    MappingRow("Qty", "qty", "decimal", SCOPE_LINE),
    MappingRow("UOM", "uom", "string", SCOPE_LINE),
    MappingRow("UnitPrice", "unit_price", "decimal", SCOPE_LINE),
    MappingRow("SubTotal", "sub_total", "decimal", SCOPE_LINE),
    MappingRow("Tax", "tax", "decimal", SCOPE_LINE),
    MappingRow("TaxRate", "tax_rate", "string", SCOPE_LINE),
    MappingRow("Location", "location", "string", SCOPE_LINE),
    MappingRow("DeliveryDate", "delivery_date", "date", SCOPE_LINE),
)

# ── default MASTER mappings (SEED DATA, AC-14-05) ─────────────────────────────
#
# Masters are FLAT - one scope, no detail array - but they nest their real DB row
# under ``Data[0]``, so paths address BOTH levels explicitly (see ``resolve_path``
# for why this is not flattened).
#
# ``source_ref`` is NOT a mapping row: it is minted by the profile's identity
# function (``company_qualified_identity``), exactly as GRN's DocKey is. An
# operator can remap a field; they must not be able to remap identity.
#
#     !!  NO SUPPLIER PAYMENT-TERMS ROW EXISTS HERE, AND ADDING ONE WOULD BE A BUG.  !!
# (Plan 60: customers carry ``payment_terms_code`` again from CRM contract
# 2.14, gated on the push; ``suppliers.payment_terms_code`` stays removed.)
# ``payment_terms_code`` WAS an UNCONDITIONAL permanent-``retryable`` in the
# consumer (it performs no lookup until their Phase D), so any value would build
# a queue that can never drain. AutoCount's ``DisplayTerm`` is a code
# (``"C.O.D."``), not a number of days, so ``payment_terms_days`` cannot be
# derived either. Absent by decision, not by oversight (AC-14-12).

_MASTER_COMMON: Tuple[MappingRow, ...] = (
    MappingRow("AccNo", "code", "string", SCOPE_HEADER, is_required=True),
    MappingRow("CompanyName", "name", "string", SCOPE_HEADER, is_required=True),
    MappingRow("EmailAddress", "email", "string", SCOPE_HEADER),
    # STRICT "T"/"F" + REQUIRED, together. The transform refuses to guess and the
    # required flag refuses a blank - so an unreadable active flag fails THAT
    # record with the field named, and never falls through to the consumer's
    # ``is_active: bool = True`` default. A silently-activated blacklisted
    # supplier, or a silently-deactivated live one, is the failure this pair
    # exists to make impossible (AC-14-05).
    MappingRow("IsActive", "is_active", "t_f_bool", SCOPE_HEADER, is_required=True),
    # Human-facing account number. DISPLAY only - mutable at source, which is
    # precisely why identity is AutoKey and not this (AC-14-11).
    MappingRow("AccNo", "source_doc_no", "string", SCOPE_HEADER),
    # Lives in the NESTED row, not at the top level (AC-14-02). Drives the
    # watermark, so a wrong path here silently disables delta forever.
    MappingRow(
        VENDOR_LAST_MODIFIED_PATH, "last_modified", "slash_datetime", SCOPE_HEADER
    ),
)

# Creditor → Sorento suppliers. Code, name, email, active flag ONLY - Creditor
# has no phone field, and the seven address fields Sorento accepts are ones it
# never persists, so sending them would let us report a sync that did not happen
# (AC-14-13).
DEFAULT_SUPPLIER_MAPPING: Tuple[MappingRow, ...] = _MASTER_COMMON

# Debtor → Sorento customers. Same core plus the two fields Debtor actually
# carries and Sorento actually writes. The two limits (contract 2.25) are mapped by
# the `/debtorbypage` preset only (`presets.CUSTOMER_HTTP_PRESET`), not here.
DEFAULT_CUSTOMER_MAPPING: Tuple[MappingRow, ...] = _MASTER_COMMON + (
    MappingRow("Mobile", "phone_number", "string", SCOPE_HEADER),
    MappingRow("TIN", "tax_id", "string", SCOPE_HEADER),
    # SS-DEBTOR-AGENT - the vendor Debtor payload carries ``SalesAgent`` on
    # every row; existing tasks get this row from
    # ``backfill_customer_sales_agent`` (module Alembic 0029).
    MappingRow("SalesAgent", "sales_agent_code", "string", SCOPE_HEADER),
    # SS-DEBTOR-TYPE - the vendor Debtor payload carries ``DebtorType`` on
    # every row; existing tasks get this row from
    # ``backfill_customer_debtor_type`` (module Alembic 0035).
    MappingRow("DebtorType", "market_segment_code", "string", SCOPE_HEADER),
    # SS-PAYMENT-TERMS - the vendor Debtor payload carries ``DisplayTerm``
    # (the debtor's Terms code); existing tasks get this row from
    # ``backfill_customer_display_term`` (module Alembic 0043). Contract 2.14
    # accepts ``payment_terms_code`` on customers again, so the warning block
    # above now applies to suppliers only; the push still strips it for an
    # older consumer (``CanonicalCustomer.sink_payload``).
    MappingRow("DisplayTerm", "payment_terms_code", "string", SCOPE_HEADER),
    # SS-DEBTOR-AREA-REGION - Debtor ``AreaCode`` -> ``region``, verbatim;
    # existing tasks get this row from ``backfill_customer_area_region``
    # (module Alembic 0054). A source without the column just omits the key.
    MappingRow("AreaCode", "region", "string", SCOPE_HEADER),
)

DEFAULT_MAPPINGS: Dict[str, Tuple[MappingRow, ...]] = {
    ENTITY_GOODS_RECEIVED_NOTE: DEFAULT_GRN_MAPPING,
    ENTITY_SUPPLIER: DEFAULT_SUPPLIER_MAPPING,
    ENTITY_CUSTOMER: DEFAULT_CUSTOMER_MAPPING,
}


# ── document LINE mapping is now FIRST-CLASS, operator-editable, PERSISTED
# data (sprint-5/02, AC-02-01..05) ───────────────────────────────────────────
#
# The FIXED column-name convention this section used to hold
# (`document_line_rows`, `DOCUMENT_LINE_FIXED_FIELDS`, `DOCUMENT_LINE_REF_
# COLUMNS`) is GONE: a document's line fields are `ac_field_mapping` rows
# exactly like its header fields, `scope='line'` (`mapping_catalog.
# SORENTO_LINE_FIELDS` is the accepted-target catalog; `LINE_FIELD_REF_
# TRANSFORMS` above is the ref-pairing guard). The migration that converts a
# pre-existing task's `lineKeyColumn`/`lineProductColumn`/`lineWarehouseColumn`
# pickers into three persisted rows lives in `backfill.py`
# (`backfill_document_line_mapping_pickers`, AC-02-05).


def build_mapping_rows_for_run(
    entity_type: str,
    rows: Sequence[MappingRow],
    *,
    is_sql_db_source: bool,
    source_config: Optional[Dict[str, Any]],
) -> List[MappingRow]:
    """The FULL engine row set for one extract/preview/push.

    Pre-sprint-5/02 this ALSO code-generated a document's line rows from three
    `source_config` picker columns (`document_line_rows`) - line rows are now
    operator-persisted data, already included in ``rows`` (whatever
    ``CompanyService.mapping_rows`` returns, header AND line scope alike), so
    this is now a thin pass-through. Kept as ONE function (not inlined at each
    call site) so ``sync.py``'s real run and ``etl_service.py``'s activation-
    gate preview stay wired through the SAME seam - the anti-drift reason this
    function existed in the first place, and the reason a future addition
    (e.g. a filter-formula gate) belongs here too, once needed.

    ``entity_type``/``is_sql_db_source``/``source_config`` are UNUSED now
    (review nit) - the code-generation era's own inputs, left on the
    signature deliberately rather than removed: both call sites AND the
    engine-composition tests (``test_autocount_document_mapping.py``) already
    pass them, and this seam is exactly the kind of place a FUTURE
    per-run gate (a filter-formula check, say) would need them again - a
    churn-for-churn's-sake signature change here buys nothing.
    """
    return list(rows)
