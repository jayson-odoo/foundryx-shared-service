"""Formula-injection sanitization (sprint-3/09 D14, FOSS-26).

Every cell we WRITE to a generated file (template, annotated error file, every
CSV export) is sanitized: a value leading with ``= + - @`` / tab / CR could be
executed as a formula when the file is opened in Excel/Sheets. Prefix such
values with ``'`` so they render as literal text.

One exception keeps numbers readable: a plain negative number (``-5``,
``-12.50``) is a constant, not a formula, so it is written as is. Anything
else after the ``-`` (``-2+3``, ``-5\\n=1``) is still guarded, and so
are forms Excel would also read as numbers (``-.5``, ``-1e3``), on the
safe side.
"""
import re
from typing import Any, Iterable, List, Optional

_DANGEROUS_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

_PLAIN_NEGATIVE_NUMBER = re.compile(r"-[0-9]+(?:\.[0-9]+)?")


def sanitize_cell(value: Any) -> str:
    """Return a spreadsheet-safe string for any cell we emit."""
    if value is None:
        return ""
    s = str(value)
    if s and s[0] in _DANGEROUS_PREFIXES and not _PLAIN_NEGATIVE_NUMBER.fullmatch(s):
        return "'" + s
    return s


def sanitize_row(values: Iterable[Any]) -> List[str]:
    """`sanitize_cell` over one CSV row (header or data)."""
    return [sanitize_cell(v) for v in values]


# Excel caps an inline list (data-validation dropdown) at 255 characters.
EXCEL_LIST_MAX_CHARS = 255
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def excel_list_formula(values: Iterable[Any]) -> Optional[str]:
    """``formula1`` for an in-cell dropdown from tenant-typed options, or
    None when they cannot be listed safely (FOSS-26). Control characters are
    stripped, a ``"`` is doubled per Excel's string rule, and the list is
    skipped when an option holds a comma (Excel would split it into two) or
    the escaped list passes 255 characters."""
    items = []
    for v in values:
        text = _CONTROL_CHARS.sub("", "" if v is None else str(v))
        if "," in text:
            return None
        items.append(text.replace('"', '""'))
    inner = ",".join(items)
    if not inner or len(inner) > EXCEL_LIST_MAX_CHARS:
        return None
    return f'"{inner}"'
