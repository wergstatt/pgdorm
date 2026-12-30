"""Canonical PostgreSQL server-side JSON value formatters aligned with Pydantic schemas."""

from pgdorm.model import ColBase, PgType
from pgdorm.query._compile._sql_fmt import Sql, render_sql_template

_REDACTED_SQL_LIT = "'<redacted>'"

_RANGE_ELEM_CANON: dict[str, str] = {
    "tstzrange": "timestamptz",
    "tsrange": "timestamp",
    "daterange": "date",
    "int4range": "integer",
    "int8range": "bigint",
    "numrange": "numeric",
}


def _base_canon(pg_canon: str) -> str:
    low = pg_canon.lower()
    if low == "numeric" or low.startswith("numeric("):
        return "numeric"
    if low in ("timestamptz", "timestamp with time zone"):
        return "timestamptz"
    if low == "interval":
        return "interval"
    return low


def _scalar_needs_fmt(canon: str) -> bool:
    base = _base_canon(canon)
    return base in ("numeric", "timestamptz", "interval") or base in _RANGE_ELEM_CANON


def pg_type_needs_server_json_fmt(pg_type: str | None) -> bool:
    """Return True when PG's native `to_json` for `pg_type` differs from Pydantic JSON schema."""
    if not pg_type:
        return False
    info = PgType.parse(pg_type)
    if info.is_array:
        return _scalar_needs_fmt(info.elem_type or "")
    return _scalar_needs_fmt(info.canonical)


def col_needs_server_json_fmt(col: ColBase | None) -> bool:
    """Return True when PG's native `to_json` differs from the canonical Pydantic JSON schema."""
    return False if col is None else pg_type_needs_server_json_fmt(col.pg_type)


def _fmt_timestamptz_utc_sql(expr: str) -> str:
    return (
        f"CASE WHEN {expr} IS NULL THEN NULL "
        f"WHEN NOT isfinite({expr}) THEN ({expr})::text "
        f"WHEN date_trunc('second', {expr}) = {expr} "
        f"THEN to_char({expr} AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') "
        f"ELSE to_char({expr} AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') END"
    )


def _fmt_interval_iso8601_sql(expr: str) -> str:
    ex = Sql(expr)
    return render_sql_template(
        t"CASE WHEN {ex} IS NULL THEN NULL "
        t"WHEN NOT isfinite({ex}) THEN ({ex})::text "
        t"WHEN {ex} = interval '0' THEN 'PT0S' "
        t"ELSE (SELECT (CASE WHEN {ex} < interval '0' THEN '-P' ELSE 'P' END) "
        t"|| (CASE WHEN _d > 0 THEN _d::text || 'D' ELSE '' END) "
        t"|| (CASE WHEN _rem > 0 THEN 'T' "
        t"|| (CASE WHEN _h > 0 THEN _h::text || 'H' ELSE '' END) "
        t"|| (CASE WHEN _m > 0 THEN _m::text || 'M' ELSE '' END) "
        t"|| (CASE WHEN _s > 0 THEN trim_scale(_s)::text || 'S' ELSE '' END) "
        t"ELSE '' END) "
        t"FROM (SELECT trunc(_a / 86400)::bigint AS _d, "
        t"_a - trunc(_a / 86400) * 86400 AS _rem, "
        t"trunc((_a - trunc(_a / 86400) * 86400) / 3600)::int AS _h, "
        t"trunc((_a - trunc(_a / 3600) * 3600) / 60)::int AS _m, "
        t"_a - trunc(_a / 60) * 60 AS _s "
        t"FROM (SELECT abs(extract(epoch FROM {ex})) AS _a) AS _iv0) AS _iv1) END"
    )


def _fmt_scalar_json_sql(expr: str, canon: str) -> str:
    base = _base_canon(canon)
    if base == "numeric":
        return f"({expr})::text"
    if base == "timestamptz":
        return _fmt_timestamptz_utc_sql(expr)
    if base == "interval":
        return _fmt_interval_iso8601_sql(expr)
    elem_canon = _RANGE_ELEM_CANON.get(base)
    if elem_canon is not None:
        lo_expr = _fmt_scalar_json_sql(f"lower({expr})", elem_canon)
        hi_expr = _fmt_scalar_json_sql(f"upper({expr})", elem_canon)
        return (
            f"CASE WHEN {expr} IS NULL THEN NULL ELSE "
            f"json_build_object('lower', {lo_expr}, 'upper', {hi_expr}, "
            f"'lower_inc', lower_inc({expr}), 'upper_inc', upper_inc({expr}), "
            f"'empty', isempty({expr})) END"
        )
    return expr


def _fmt_array_json_sql(ref_sql: str, elem_canon: str) -> str:
    base = _base_canon(elem_canon)
    ref = Sql(ref_sql)
    if base == "numeric":
        return f"({ref_sql})::text[]"
    if base in ("timestamptz", "interval"):
        inner = Sql(_fmt_scalar_json_sql("_e", base))
        return render_sql_template(
            t"CASE WHEN {ref} IS NULL THEN NULL ELSE "
            t"COALESCE((SELECT array_agg({inner}) FROM unnest({ref}) AS _e), "
            t"ARRAY[]::text[]) END"
        )
    if base in _RANGE_ELEM_CANON:
        inner = Sql(_fmt_scalar_json_sql("_e", base))
        return render_sql_template(
            t"CASE WHEN {ref} IS NULL THEN NULL ELSE "
            t"COALESCE((SELECT json_agg({inner}) FROM unnest({ref}) AS _e), "
            t"'[]'::json) END"
        )
    return ref_sql


def format_server_json_pg_type(ref_sql: str, pg_type: str | None) -> str:
    """Format a SQL value expression of `pg_type` into canonical Pydantic-compatible JSON."""
    if not pg_type:
        return ref_sql
    info = PgType.parse(pg_type)
    if info.is_array:
        return _fmt_array_json_sql(ref_sql, info.elem_type or "")
    return _fmt_scalar_json_sql(ref_sql, info.canonical)


def format_server_json_col(ref_sql: str, col: ColBase | None, *, include_secrets: bool) -> str:
    """Apply secret redaction and canonical Pydantic-compatible JSON formatting in SQL."""
    if not include_secrets and col is not None and col.secret:
        return f"CASE WHEN {ref_sql} IS NOT NULL THEN {_REDACTED_SQL_LIT} ELSE NULL END"
    if col is None:
        return ref_sql
    return format_server_json_pg_type(ref_sql, col.pg_type)
