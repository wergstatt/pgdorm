from datetime import date, datetime, timedelta

_TS_TYPES = frozenset(
    {"timestamp", "timestamptz", "timestamp without time zone", "timestamp with time zone"}
)
_INT_TYPES = frozenset({"int2", "int4", "int8", "smallint", "integer", "bigint"})


def _rhs_pg_type(rhs: object) -> str | None:
    pg_type = getattr(rhs, "pg_type", None)
    if isinstance(pg_type, str):
        return pg_type
    expr_pg_type = getattr(rhs, "_pg_type", None)
    if isinstance(expr_pg_type, str):
        return expr_pg_type
    if isinstance(rhs, int) and not isinstance(rhs, bool):
        return "int4"
    if isinstance(rhs, timedelta):
        return "interval"
    if isinstance(rhs, datetime):
        return "timestamptz"
    if isinstance(rhs, date):
        return "date"
    return None


def resolve_arith_pg_types(
    lhs_pg: str | None, op: str, rhs: object
) -> tuple[str | None, str | None]:
    """Return `(result_pg_type, rhs_param_pg_type)` for temporal/arithmetic promotion."""
    if lhs_pg is None:
        return None, None
    rhs_pg = _rhs_pg_type(rhs)
    if lhs_pg == "date":
        if op == "-" and rhs_pg == "date":
            return "int4", "date"
        if op in ("+", "-") and rhs_pg in _INT_TYPES:
            return "date", "int4"
    if lhs_pg in _TS_TYPES:
        if op == "-" and rhs_pg in _TS_TYPES:
            return "interval", lhs_pg
        if op in ("+", "-") and rhs_pg == "interval":
            return lhs_pg, "interval"
    return lhs_pg, None
