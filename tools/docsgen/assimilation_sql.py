"""PostgreSQL DDL statement splitter and schema parser for assimilation comparisons."""

import re
from dataclasses import dataclass

_DOLLAR_TAG_RE = re.compile(r"\$[A-Za-z_0-9]*\$")
_CREATE_TABLE_RE = re.compile(
    r"^\s*CREATE\s+(?:UNLOGGED\s+|TEMP(?:ORARY)?\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r'(?:(?:"?[\w]+"?)\.)?"?([\w]+)"?',
    re.IGNORECASE,
)
_CREATE_INDEX_RE = re.compile(
    r"^\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:CONCURRENTLY\s+)?(?:IF\s+NOT\s+EXISTS\s+)?"
    r'[^\n]*?\bON\s+(?:ONLY\s+)?(?:(?:"?[\w]+"?)\.)?"?([\w]+)"?',
    re.IGNORECASE,
)
_ALTER_TABLE_RE = re.compile(
    r'^\s*ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?(?:(?:"?[\w]+"?)\.)?"?([\w]+)"?',
    re.IGNORECASE,
)
_CREATE_TYPE_RE = re.compile(
    r'^\s*CREATE\s+TYPE\s+(?:(?:"?[\w]+"?)\.)?"?([\w]+)"?',
    re.IGNORECASE,
)
_UNMANAGED_STMT_RE = re.compile(
    r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?"
    r"(?:MATERIALIZED\s+VIEW|VIEW|FUNCTION|PROCEDURE|TRIGGER)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class ParsedSqlSchema:
    tables: dict[str, str]
    unmanaged: str


def _scan_line_comment(sql: str, i: int) -> int:
    nl = sql.find("\n", i + 2)
    return len(sql) if nl == -1 else nl + 1


def _scan_single_quote(sql: str, i: int) -> int:
    n = len(sql)
    i += 1
    while i < n:
        if sql[i] == "'":
            if i + 1 < n and sql[i + 1] == "'":
                i += 2
                continue
            return i + 1
        i += 1
    return n


def _scan_dollar_quote(sql: str, i: int, tag: str) -> int:
    end = sql.find(tag, i + len(tag))
    return len(sql) if end == -1 else end + len(tag)


def split_sql_statements(sql: str) -> list[str]:
    """Split top-level PostgreSQL DDL statements respecting single quotes, comments, and `$$`."""
    stmts: list[str] = []
    start, i, n = 0, 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            i = _scan_line_comment(sql, i)
        elif ch == "'":
            i = _scan_single_quote(sql, i)
        elif ch == "$" and (m := _DOLLAR_TAG_RE.match(sql, i)):
            i = _scan_dollar_quote(sql, i, m.group(0))
        elif ch == ";":
            if stmt := sql[start : i + 1].strip():
                stmts.append(stmt)
            start = i = i + 1
        else:
            i += 1
    if tail := sql[start:].strip():
        stmts.append(tail)
    return stmts


def _attach_enum_types(
    table_stmts: dict[str, list[str]],
    type_stmts: dict[str, str],
    unmanaged: list[str],
) -> None:
    for tname, tstmt in type_stmts.items():
        pat = re.compile(rf"\b{re.escape(tname)}\b")
        target = next(
            (tbl for tbl, parts in table_stmts.items() if any(pat.search(p) for p in parts)),
            None,
        )
        if target is not None:
            table_stmts[target].insert(0, tstmt)
        else:
            unmanaged.insert(0, tstmt)


def parse_sql_schema(sql: str) -> ParsedSqlSchema:
    table_stmts: dict[str, list[str]] = {}
    type_stmts: dict[str, str] = {}
    unmanaged: list[str] = []

    for stmt in split_sql_statements(sql):
        if (
            (m := _CREATE_TABLE_RE.match(stmt))
            or (m := _CREATE_INDEX_RE.match(stmt))
            or (m := _ALTER_TABLE_RE.match(stmt))
        ):
            table_stmts.setdefault(m.group(1), []).append(stmt)
        elif m := _CREATE_TYPE_RE.match(stmt):
            type_stmts[m.group(1)] = stmt
        elif _UNMANAGED_STMT_RE.match(stmt):
            unmanaged.append(stmt)

    _attach_enum_types(table_stmts, type_stmts, unmanaged)
    return ParsedSqlSchema(
        tables={k: "\n\n".join(v) for k, v in table_stmts.items()},
        unmanaged="\n\n".join(unmanaged),
    )
