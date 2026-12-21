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
from typing import Any, Iterable, List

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
