"""SELECT-only static guard (AC-22-03) - deny-first.

The ONLY statement shape that passes is exactly one ``SELECT`` (or
``WITH ... SELECT``). Everything else is rejected here, before a connection is
even opened. The rules, in order:

1. Comments are stripped (``--`` and ``/* */``) so nothing can hide behind them.
2. ONE trailing ``;`` is tolerated (people type it); any other ``;`` outside a
   string literal / quoted identifier means a second statement → rejected.
3. The first token must be ``SELECT`` or ``WITH``.
4. No token anywhere may be a DML/DDL/execution keyword (``INSERT``,
   ``UPDATE``, ``DELETE``, ``DROP``, ``EXEC``, ``INTO``, ...) or a function
   that reads the file system, sleeps, or reaches another session/process
   (``pg_read_file``, ``LOAD_FILE``, ``pg_sleep``, ``SLEEP``, ``dblink``,
   ``xp_*``, ...). Tokens are whole identifiers, matched case-insensitively;
   a schema prefix is a separate token so ``pg_catalog.pg_read_file`` is
   caught while ``into_qty`` is not. String literals and quoted identifiers
   are scrubbed first, so ``WHERE note = 'DROP TABLE'``, ``LIKE '%sleep%'``
   and ``SELECT [Update]`` are fine while ``SELECT ... INTO`` and ``FOR
   UPDATE`` are not.

Deny-first means a legitimate but unusual SELECT can be refused (a bare column
named ``copy``, ``do`` or ``sleep``, a ``;`` inside a literal). That is the
accepted trade: quote the identifier, and never store the literal. The guard is
NOT the only line of defence - the session is read-only where the dialect
supports it, every transaction is rolled back, and the login should be
read-only too.
"""
from __future__ import annotations

import re
import unicodedata
from typing import List, Tuple

import sqlalchemy as sa

from .errors import SqlGuardError

__all__ = [
    "USERS_TABLE_COLUMNS",
    "assert_select_only",
    "assert_typed_query",
    "escape_incidental_binds",
    "mask_quoted",
    "normalize_statement",
    "query_binds_param",
    "top_level_words",
    "SqlGuardError",
]

# ONE pass, left to right: a comment sign inside a string or a [name] is no
# comment, and a quote inside a comment or a [name] opens no string. Anything
# less hides text from the guard that the database still runs.
# A single-quoted literal with '' escapes; double-quoted / [bracketed] /
# `backticked` identifiers.
_LEXEME = re.compile(
    r"(?P<comment>/\*.*?(?:\*/|(?P<open1>\Z))|--[^\r\n]*)"
    r"|(?P<literal>'(?:[^']|'')*(?:'|(?P<open2>\Z)))"
    r'|(?P<quoted>"(?:[^"]|"")*(?:"|(?P<open3>\Z))|\[(?:[^\]]|\]\])*(?:\]|(?P<open4>\Z))'
    r"|`[^`]*(?:`|(?P<open5>\Z)))"
    r"|(?P<word>[^\W\d][\w$#@]*)",
    re.S,
)
_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_$#@]*")

_START_TOKENS = frozenset({"SELECT", "WITH"})

# Anything that writes, defines, executes, locks, or reaches outside the
# database. A token match ANYWHERE (outside literals/quoted identifiers)
# rejects the statement. Deliberately generous - deny-first.
_FORBIDDEN_TOKENS = frozenset(
    {
        # DML
        "INSERT",
        "UPDATE",
        "DELETE",
        "MERGE",
        "UPSERT",
        "TRUNCATE",
        "INTO",
        "LOAD",
        "COPY",
        "IMPORT",
        "BULK",
        # DDL
        "CREATE",
        "ALTER",
        "DROP",
        "RENAME",
        "REINDEX",
        "VACUUM",
        "ANALYZE",
        "CLUSTER",
        "REFRESH",
        # execution / procedures / dynamic SQL
        "EXEC",
        "EXECUTE",
        "CALL",
        "DO",
        "PREPARE",
        "DEALLOCATE",
        "DECLARE",
        "SP_EXECUTESQL",
        "XP_CMDSHELL",
        "OPENROWSET",
        "OPENQUERY",
        "OPENDATASOURCE",
        "DBCC",
        "BACKUP",
        "RESTORE",
        "SHUTDOWN",
        "KILL",
        "RECONFIGURE",
        "WAITFOR",
        "XP_REGREAD",
        "XP_DIRTREE",
        "XP_FILEEXIST",
        "SP_OACREATE",
        "SP_OAMETHOD",
        # file system / large objects / out-of-process reach (S1 review). A
        # plain SELECT can call these; the token match is on the bare
        # identifier so a schema-qualified ``pg_catalog.pg_read_file`` is
        # caught too (the tokeniser splits on ``.``).
        "PG_READ_FILE",
        "PG_READ_BINARY_FILE",
        "PG_LS_DIR",
        "PG_STAT_FILE",
        "LO_IMPORT",
        "LO_EXPORT",
        "LO_GET",
        "LOAD_FILE",
        "OUTFILE",
        "DUMPFILE",
        "DBLINK",
        "DBLINK_CONNECT",
        # sleep / DoS / other sessions
        "PG_SLEEP",
        "PG_SLEEP_FOR",
        "PG_SLEEP_UNTIL",
        "SLEEP",
        "BENCHMARK",
        "PG_TERMINATE_BACKEND",
        "PG_CANCEL_BACKEND",
        # grants / sessions / transactions / locks
        "GRANT",
        "REVOKE",
        "DENY",
        "BEGIN",
        "COMMIT",
        "ROLLBACK",
        "SAVEPOINT",
        "LOCK",
        "UNLOCK",
        "USE",
        "LISTEN",
        "NOTIFY",
        "DISCARD",
        "ATTACH",
        "DETACH",
        "PRAGMA",
        "HANDLER",
        "INSTALL",
        "UNINSTALL",
    }
)

_ONLY_ONE = "Only a single SELECT statement is allowed."
_EMPTY = "Enter a SELECT statement."
_OPEN = "A quote, a bracket or a comment is not closed."


def _is_closed(sql: str) -> bool:
    return not any(
        match[f"open{n}"] is not None for match in _LEXEME.finditer(sql) for n in range(1, 6)
    )


def _strip_comments(sql: str) -> str:
    return _LEXEME.sub(lambda m: " " if m["comment"] else m[0], sql)


_WORD_OR_PAREN = re.compile(r"[A-Za-z_][A-Za-z0-9_$#@]*|\(|\)")


def top_level_words(statement: str) -> List[Tuple[str, int, int]]:
    """``(UPPER_WORD, start, end)`` for every identifier at parenthesis depth
    0 of ``statement`` - literals and quoted identifiers masked first, so
    offsets apply to the ORIGINAL text. Depth-0 means "a clause of the
    OUTERMOST statement, never a CTE body or a subquery's own clause".

    Shared by the preview row-cap rewriter (``preview.wrap_preview``) and the
    DB-source incremental-fetch statement builder (``source.py`` - stripping
    a meaningless trailing ``ORDER BY`` before the derived-table wrap, S2
    review BLOCKER 2). One tokeniser, not two copies drifting apart.
    """
    words: List[Tuple[str, int, int]] = []
    depth = 0
    for match in _WORD_OR_PAREN.finditer(mask_quoted(statement)):
        token = match.group(0)
        if token == "(":
            depth += 1
        elif token == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            words.append((token.upper(), match.start(), match.end()))
    return words


def mask_quoted(text: str) -> str:
    """``text`` with every string literal and quoted identifier replaced by
    the SAME number of spaces - positions are preserved, so an offset found
    in the masked text can be applied to the original (the preview rewriter
    relies on that)."""
    return _LEXEME.sub(lambda m: " " * len(m[0]) if m["literal"] or m["quoted"] else m[0], text)


def normalize_statement(sql: str) -> str:
    """The statement as STORED: outer whitespace and ONE trailing ``;`` removed,
    comments kept (they are the operator's text). Does not validate."""
    text = (sql or "").strip()
    if text.endswith(";"):
        text = text[:-1].rstrip()
    return text


def assert_select_only(sql: str) -> str:
    """Validate + return the EXECUTABLE form of ``sql`` (comments stripped, one
    trailing ``;`` removed, outer whitespace trimmed). Run THIS text, never the
    one passed in: databases differ on comments (SQL Server and PostgreSQL nest
    them), so only a text without any is read the same way by both sides.

    Raises ``SqlGuardError`` (an operator-safe message) for anything that is
    not exactly one SELECT / WITH...SELECT statement.
    """
    if not _is_closed(sql or ""):
        raise SqlGuardError(_OPEN)
    text = _strip_comments(sql or "").strip()
    if text.endswith(";"):
        text = text[:-1].rstrip()
    if not text:
        raise SqlGuardError(_EMPTY)

    scrubbed = mask_quoted(text)
    if ";" in scrubbed:
        raise SqlGuardError(_ONLY_ONE)

    tokens = [t.upper() for t in _TOKEN.findall(scrubbed)]
    if not tokens or tokens[0] not in _START_TOKENS:
        raise SqlGuardError(_ONLY_ONE)
    if tokens[0] == "WITH" and "SELECT" not in tokens:
        raise SqlGuardError(_ONLY_ONE)

    forbidden = next((t for t in tokens if t in _FORBIDDEN_TOKENS), None)
    if forbidden is not None:
        raise SqlGuardError(
            f"Only a single SELECT statement is allowed - '{forbidden}' is not permitted."
        )
    return text


# AutoCount's ``Users`` table also holds passwords: a typed query may read these
# columns of it and nothing else (SHARED-SERVICE-3 F984).
USERS_TABLE_COLUMNS = ("UserID", "UserName", "Department", "EmailAddress", "IsActive", "Guid")
_USERS_REFUSAL = (
    "The Users table also holds passwords. Read it with a plain "
    f"SELECT {', '.join(USERS_TABLE_COLUMNS)} FROM Users, nothing else in the query."
)
_NAME = r"(?:\[[^\]]+\]|\w+)"
_PLAIN_USERS_QUERY = re.compile(
    rf"SELECT\s+(?P<columns>[\w\s.,\[\]]+?)\s+FROM\s+(?:{_NAME}\s*\.\s*){{0,2}}(?:\[Users\]|Users)"
    rf"(?:\s+(?:AS\s+)?(?P<alias>\w+))?",
    re.I | re.A,
)


def _without(text: str, *categories: str) -> str:
    return "".join(char for char in text if unicodedata.category(char) not in categories)


def _names_users(text: str) -> bool:
    """Whether the table is named anywhere, in any spelling a database may read
    as it (zero-width signs, accents, full-width letters). ``... AS Users`` is an
    alias, not the table."""
    text = _without(text, "Cf", "Mn")
    alias_at = -1
    for match in _LEXEME.finditer(text):
        name = match["quoted"] or match["word"]
        if not name:
            continue
        plain = _without(unicodedata.normalize("NFKD", name), "Cf", "Mn").strip('"[]`').strip().casefold()
        if plain == "users" and match.start() != alias_at:
            return True
        alias_at = -1
        if match["word"] and plain == "as":
            rest = text[match.end():]
            alias_at = match.end() + len(rest) - len(rest.lstrip())
    return False


def _reads_only_known_users_columns(text: str) -> bool:
    plain = _PLAIN_USERS_QUERY.fullmatch(text)
    if plain is None:
        return False
    known = {name.casefold() for name in USERS_TABLE_COLUMNS}
    owners = {"users", (plain["alias"] or "users").casefold()}
    for column in plain["columns"].split(","):
        *owner, name = [part.strip().removeprefix("[").removesuffix("]").casefold() for part in column.split(".")]
        if name not in known or len(owner) > 1 or not set(owner) <= owners:
            return False
    return True


def assert_typed_query(sql: str) -> str:
    """``assert_select_only`` for a query a person typed, plus the ``Users`` rule:
    a statement that names that table anywhere must be the plain list of known
    columns. Deny-first, so a join or a filter on it is refused too."""
    text = assert_select_only(sql)
    if _names_users(text) and not _reads_only_known_users_columns(text):
        raise SqlGuardError(_USERS_REFUSAL)
    return text


def query_binds_param(sql: str, name: str) -> bool:
    """Whether ``sql`` declares a SQLAlchemy bound parameter named ``name``
    (``:name``) - via the SAME parser ``sa.text()`` uses to translate the
    placeholder at real execution time (``source.py``/``preview.py``), never a
    substring search. A substring check would false-positive on a comment or
    a quoted literal that merely MENTIONS the name (S5 review BLOCKER 1) -
    and so, subtly, would ``sa.text()`` ITSELF: its own bind-param regex is
    not comment/literal aware either (it textually substitutes ``:name``
    wherever it appears, comment included, which still "executes" with no
    real filter). So comments are stripped and literals/quoted identifiers
    masked FIRST, the same scrub ``assert_select_only`` applies, before
    handing the text to the compiler.

    This is the "the query actually filters on it" half of the pairing - the
    other half is that SQLAlchemy silently ignores an EXTRA param passed to
    ``execute`` that the statement never references, so a ``lineQuery`` with
    no real ``WHERE ... = :doc_key`` previews and saves clean, then runs with
    the bind quietly dropped, attaching the WHOLE table to every header.
    """
    scrubbed = mask_quoted(_strip_comments(sql or ""))
    try:
        return name in sa.text(scrubbed).compile().params
    except Exception:  # noqa: BLE001 - a compile fault is not this check's job
        return False


_BIND_TOKEN = re.compile(r":([A-Za-z_][A-Za-z0-9_]*)")


def escape_incidental_binds(sql: str, keep: str) -> str:
    """``sql`` with every ``:name``-shaped colon escaped EXCEPT the genuine
    ``:keep`` bind reference (S5 review NIT - mirrors the header-query colon
    escape ``source.py``'s derived-table wrap already applies).

    SQLAlchemy's own ``text()`` bind-param scanner is comment/literal-BLIND
    (the same reason ``query_binds_param`` above has to scrub first) - a
    ``:word``-shaped colon sitting inside a comment or a string literal (a
    contact note, an email-style address) is otherwise misread as an
    ADDITIONAL required bound parameter, and the statement fails "a value is
    required for bind parameter ..." instead of running at all.
    """
    text = sql or ""
    scrubbed = mask_quoted(_strip_comments(text))
    out: List[str] = []
    last = 0
    for match in _BIND_TOKEN.finditer(text):
        start = match.start()
        genuine = match.group(1) == keep and scrubbed[start:match.end()] == match.group(0)
        out.append(text[last:start])
        out.append(match.group(0) if genuine else f"\\{match.group(0)}")
        last = match.end()
    out.append(text[last:])
    return "".join(out)
