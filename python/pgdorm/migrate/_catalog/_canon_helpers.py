"""Deterministic `search_path` pinning and policy rewrite helpers for canonicalization."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace

from pgdorm.migrate._catalog._norm_types import PG_KEYWORDS, next_quoted_end
from pgdorm.migrate._catalog._snap_index import PolicySnapshot
from pgdorm.model import func
from pgdorm.query import Select, select_expr

_SIMPLE_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_IDENT_CHAR_RE = re.compile(r"[A-Za-z0-9_$]")
_PG_TEMP_RE = re.compile(r"pg_temp(?:_\d+)?\.")
_SQL_CLAUSE_AFTER_TABLE: frozenset[str] = frozenset(
    {
        "where",
        "join",
        "inner",
        "left",
        "right",
        "full",
        "cross",
        "natural",
        "on",
        "using",
        "group",
        "having",
        "order",
        "limit",
        "offset",
        "fetch",
        "union",
        "intersect",
        "except",
        "for",
        "window",
        "values",
        "set",
        "returning",
    }
)


def pg_quote_ident(ident: str) -> str:
    """Format an identifier the way PostgreSQL `quote_identifier` deparses it."""
    if _SIMPLE_IDENT_RE.fullmatch(ident) and ident not in PG_KEYWORDS:
        return ident
    return '"' + ident.replace('"', '""') + '"'


def build_pin_pg_catalog_stmt() -> Select[tuple[object, ...]]:
    """Save current `search_path` and pin it to `pg_catalog` transaction-locally."""
    return select_expr(
        func("set_config", "_pgdorm.saved_sp", func("current_setting", "search_path"), True),
        func("set_config", "search_path", "pg_catalog", True),
    ).allow_unprobeable(reason="pin search_path to pg_catalog for deterministic catalog deparsing")


def build_restore_search_path_stmt() -> Select[tuple[object, ...]]:
    """Restore the transaction-local `search_path` saved by `build_pin_pg_catalog_stmt`."""
    return select_expr(
        func("set_config", "search_path", func("current_setting", "_pgdorm.saved_sp"), True),
    ).allow_unprobeable(reason="restore search_path after catalog deparsing")


def build_prepend_search_path_stmt(schemas: Sequence[str]) -> Select[tuple[object, ...]]:
    """Save current `search_path` and prepend ephemeral schemas transaction-locally."""
    prefix = ", ".join(pg_quote_ident(s) for s in schemas)
    return select_expr(
        func("set_config", "_pgdorm.pol_sp", func("current_setting", "search_path"), True),
        func(
            "set_config",
            "search_path",
            func("concat_ws", ", ", prefix, func("current_setting", "search_path")),
            True,
        ),
    ).allow_unprobeable(reason="prepend ephemeral canonicalization schemas to search_path")


def build_restore_policy_search_path_stmt() -> Select[tuple[object, ...]]:
    """Restore `search_path` saved by `build_prepend_search_path_stmt`."""
    return select_expr(
        func("set_config", "search_path", func("current_setting", "_pgdorm.pol_sp"), True),
    ).allow_unprobeable(reason="restore search_path after ephemeral policy canonicalization")


def _read_quoted_ident(sql: str, pos: int) -> tuple[str, int] | None:
    end = pos + 1
    n = len(sql)
    chars: list[str] = []
    while end < n:
        if sql[end] == '"':
            if end + 1 < n and sql[end + 1] == '"':
                chars.append('"')
                end += 2
                continue
            return "".join(chars), end + 1
        chars.append(sql[end])
        end += 1
    return None


def _read_ident(sql: str, pos: int) -> tuple[str, int] | None:
    n = len(sql)
    if pos >= n:
        return None
    if sql[pos] == '"':
        return _read_quoted_ident(sql, pos)
    if sql[pos].isalpha() or sql[pos] == "_":
        end = pos + 1
        while end < n and _IDENT_CHAR_RE.fullmatch(sql[end]):
            end += 1
        return sql[pos:end], end
    return None


def _skip_ws(sql: str, pos: int) -> int:
    n = len(sql)
    while pos < n and sql[pos].isspace():
        pos += 1
    return pos


def _prev_non_ws_ends_with(sql: str, pos: int, suffix: str) -> bool:
    j = pos
    while j > 0 and sql[j - 1].isspace():
        j -= 1
    return j >= len(suffix) and sql[j - len(suffix) : j] == suffix


def _prev_is_ident_or_dot(sql: str, pos: int) -> bool:
    if pos <= 0:
        return False
    ch = sql[pos - 1]
    return ch in (".", '"') or bool(_IDENT_CHAR_RE.fullmatch(ch))


def _skip_literal_or_comment(sql: str, pos: int) -> int | None:
    q_end = next_quoted_end(sql, pos)
    if q_end is not None:
        return q_end
    if sql.startswith("--", pos):
        nl = sql.find("\n", pos + 2)
        return len(sql) if nl == -1 else nl + 1
    if sql.startswith("/*", pos):
        end = sql.find("*/", pos + 2)
        return len(sql) if end == -1 else end + 2
    return None


def _next_token_is_call(sql: str, pos: int) -> bool:
    nxt = _skip_ws(sql, pos)
    return nxt < len(sql) and sql[nxt] == "("


def _match_qual_table(sql: str, pos: int) -> tuple[str, int, str, int] | None:
    if _prev_is_ident_or_dot(sql, pos) or _prev_non_ws_ends_with(sql, pos, "::"):
        return None
    p1 = _read_ident(sql, pos)
    if p1 is None:
        return None
    sch, end1 = p1
    dot_pos = _skip_ws(sql, end1)
    if dot_pos >= len(sql) or sql[dot_pos] != ".":
        return None
    p2 = _read_ident(sql, _skip_ws(sql, dot_pos + 1))
    if p2 is None or _next_token_is_call(sql, p2[1]):
        return None
    return sch, end1, p2[0], p2[1]


def rewrite_schema_table_refs(
    sql: str,
    schema_map: Mapping[str, str],
    schema_tables: Mapping[str, frozenset[str]],
) -> str:
    """Rewrite `<schema>.<table>` references for known helper tables outside literals/comments."""
    if not schema_map:
        return sql
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        skip = _skip_literal_or_comment(sql, i)
        if skip is not None:
            out.append(sql[i:skip])
            i = skip
            continue
        m = _match_qual_table(sql, i)
        if m is not None and m[0] in schema_map and m[2] in schema_tables.get(m[0], frozenset()):
            out.append(pg_quote_ident(schema_map[m[0]]))
            out.append(sql[m[1] : m[3]])
            i = m[3]
            continue
        parsed = _read_ident(sql, i)
        if parsed is not None:
            out.append(sql[i : parsed[1]])
            i = parsed[1]
            continue
        out.append(sql[i])
        i += 1
    return "".join(out)


def restore_ephemeral_schemas(sql: str, reverse_map: Mapping[str, str]) -> str:
    """Rewrite ephemeral schema qualifiers (`_pgdm_cs_N.`) back to original schema names."""
    if not reverse_map:
        return sql
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        skip = _skip_literal_or_comment(sql, i)
        if skip is not None:
            out.append(sql[i:skip])
            i = skip
            continue
        parsed = _read_ident(sql, i)
        if parsed is not None:
            ident, end1 = parsed
            dot_pos = _skip_ws(sql, end1)
            if (
                not _prev_is_ident_or_dot(sql, i)
                and dot_pos < n
                and sql[dot_pos] == "."
                and ident in reverse_map
            ):
                out.append(pg_quote_ident(reverse_map[ident]))
                i = end1
                continue
            out.append(sql[i:end1])
            i = end1
            continue
        out.append(sql[i])
        i += 1
    return "".join(out)


def _needs_implicit_alias(sql: str, after_pos: int) -> bool:
    nxt = _skip_ws(sql, after_pos)
    if nxt >= len(sql) or sql[nxt] in (")", ",", ";", "."):
        return True
    tok = _read_ident(sql, nxt)
    if tok is None:
        return True
    word = tok[0].lower()
    return word != "as" and word in _SQL_CLAUSE_AFTER_TABLE


def _format_pg_temp_ref(sql: str, tbl: str, end2: int, helper: str) -> str:
    if end2 < len(sql) and sql[end2] == ".":
        return pg_quote_ident(tbl)
    if _needs_implicit_alias(sql, end2):
        return f"pg_temp.{helper} {pg_quote_ident(tbl)}"
    return f"pg_temp.{helper}"


def rewrite_to_pg_temp_helpers(
    sql: str,
    temp_map: Mapping[tuple[str, str], str],
) -> str:
    """Rewrite `<schema>.<table>` to `pg_temp.<helper>` when `CREATE SCHEMA` is denied."""
    if not temp_map:
        return sql
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        skip = _skip_literal_or_comment(sql, i)
        if skip is not None:
            out.append(sql[i:skip])
            i = skip
            continue
        m = _match_qual_table(sql, i)
        if m is not None and (m[0], m[2]) in temp_map:
            out.append(_format_pg_temp_ref(sql, m[2], m[3], temp_map[(m[0], m[2])]))
            i = m[3]
            continue
        parsed = _read_ident(sql, i)
        if parsed is not None:
            out.append(sql[i : parsed[1]])
            i = parsed[1]
            continue
        out.append(sql[i])
        i += 1
    return "".join(out)


def restore_pg_temp_helpers(
    sql: str,
    reverse_temp_map: Mapping[str, tuple[str, str]],
) -> str:
    """Rewrite `pg_temp_N.<helper> [<table>]` back to `<schema>.<table>` in deparsed SQL."""
    if not reverse_temp_map:
        return sql
    res = sql
    for helper, (orig_sch, orig_tbl) in reverse_temp_map.items():
        q_sch = pg_quote_ident(orig_sch)
        q_tbl = pg_quote_ident(orig_tbl)
        pat = re.compile(
            rf"{_PG_TEMP_RE.pattern}{re.escape(helper)}(?:\s+{re.escape(q_tbl)})?(?=\W|$)"
        )
        res = pat.sub(f"{q_sch}.{q_tbl}", res)
    return res


def rewrite_policy_for_schemas(
    pol: PolicySnapshot,
    schema_map: Mapping[str, str],
    schema_tables: Mapping[str, frozenset[str]],
) -> PolicySnapshot:
    """Return a copy of `pol` with `<schema>.<table>` rewritten to ephemeral helper schemas."""
    return replace(
        pol,
        using_sql=(
            rewrite_schema_table_refs(pol.using_sql, schema_map, schema_tables)
            if pol.using_sql is not None
            else None
        ),
        with_check_sql=(
            rewrite_schema_table_refs(pol.with_check_sql, schema_map, schema_tables)
            if pol.with_check_sql is not None
            else None
        ),
    )


def rewrite_policy_for_temp_helpers(
    pol: PolicySnapshot,
    temp_map: Mapping[tuple[str, str], str],
) -> PolicySnapshot:
    """Return a copy of `pol` with `<schema>.<table>` rewritten to `pg_temp.<helper>`."""
    return replace(
        pol,
        using_sql=(
            rewrite_to_pg_temp_helpers(pol.using_sql, temp_map)
            if pol.using_sql is not None
            else None
        ),
        with_check_sql=(
            rewrite_to_pg_temp_helpers(pol.with_check_sql, temp_map)
            if pol.with_check_sql is not None
            else None
        ),
    )


def restore_policy_sql(
    sql: str | None,
    *,
    reverse_schema_map: Mapping[str, str],
    reverse_temp_map: Mapping[str, tuple[str, str]],
) -> str | None:
    """Restore ephemeral schema or `pg_temp` helper table qualifiers in deparsed policy SQL."""
    if sql is None:
        return None
    out = restore_ephemeral_schemas(sql, reverse_schema_map) if reverse_schema_map else sql
    return restore_pg_temp_helpers(out, reverse_temp_map) if reverse_temp_map else out
