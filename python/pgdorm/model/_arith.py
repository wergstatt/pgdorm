from datetime import date, datetime, timedelta
from decimal import Decimal

_TS_TYPES = frozenset(
    {"timestamp", "timestamptz", "timestamp without time zone", "timestamp with time zone"}
)
_INT_TYPES = frozenset({"int2", "int4", "int8", "smallint", "integer", "bigint"})
_FLOAT_TYPES = frozenset({"float4", "float8", "real", "double precision"})
_INT32_MAX = 2_147_483_647


def _is_numeric(pg: str | None) -> bool:
    return pg is not None and (pg == "numeric" or pg.startswith("numeric("))


def _int_param_pg(val: int) -> str:
    return "int4" if -_INT32_MAX - 1 <= val <= _INT32_MAX else "int8"


_SCALAR_RHS_PG_TYPES: tuple[tuple[type[object], str], ...] = (
    (float, "float8"),
    (Decimal, "numeric"),
    (timedelta, "interval"),
    (datetime, "timestamptz"),
    (date, "date"),
)


def _rhs_pg_type(rhs: object) -> str | None:
    pg_type = getattr(rhs, "pg_type", None)
    if isinstance(pg_type, str):
        return pg_type
    expr_pg_type = getattr(rhs, "_pg_type", None)
    if isinstance(expr_pg_type, str):
        return expr_pg_type
    if isinstance(rhs, bool):
        return None
    if isinstance(rhs, int):
        return _int_param_pg(rhs)
    for py_ty, pg_name in _SCALAR_RHS_PG_TYPES:
        if isinstance(rhs, py_ty):
            return pg_name
    return None


def _resolve_date_arith(
    left_pg: str | None, right_pg: str | None, op: str, *, rev: bool
) -> tuple[str | None, str | None] | None:
    if left_pg == "date" and op == "-" and right_pg == "date":
        return "int4", "date"
    if left_pg == "date" and op in ("+", "-") and right_pg in _INT_TYPES:
        return "date", ("date" if rev else "int4")
    return None


def _resolve_ts_arith(
    left_pg: str | None, right_pg: str | None, op: str, *, rev: bool
) -> tuple[str | None, str | None] | None:
    if left_pg in _TS_TYPES and op == "-" and right_pg in _TS_TYPES:
        return "interval", left_pg
    if left_pg in _TS_TYPES and op in ("+", "-") and right_pg == "interval":
        return left_pg, (left_pg if rev else "interval")
    return None


def _resolve_interval_arith(
    left_pg: str | None, right_pg: str | None, op: str, *, rev: bool
) -> tuple[str | None, str | None] | None:
    scalars = _INT_TYPES | _FLOAT_TYPES
    if left_pg == "interval" and op in ("*", "/") and right_pg in scalars:
        return "interval", ("interval" if rev else right_pg)
    if right_pg == "interval" and op == "*" and left_pg in scalars:
        return "interval", (left_pg if rev else "interval")
    return None


def _resolve_temporal(
    left_pg: str | None, right_pg: str | None, op: str, *, rev: bool
) -> tuple[str | None, str | None] | None:
    return (
        _resolve_date_arith(left_pg, right_pg, op, rev=rev)
        or _resolve_ts_arith(left_pg, right_pg, op, rev=rev)
        or _resolve_interval_arith(left_pg, right_pg, op, rev=rev)
    )


def _resolve_numeric(
    left_pg: str | None, right_pg: str | None, rhs_pg: str | None
) -> tuple[str | None, str | None] | None:
    if _is_numeric(left_pg) or _is_numeric(right_pg):
        return "numeric", rhs_pg
    if left_pg in _FLOAT_TYPES or right_pg in _FLOAT_TYPES:
        return "float8", rhs_pg
    return None


def resolve_arith_pg_types(
    lhs_pg: str | None, op: str, rhs: object, *, rev: bool = False
) -> tuple[str | None, str | None]:
    """Return `(result_pg_type, other_param_pg_type)` for temporal/numeric promotion."""
    rhs_pg = _rhs_pg_type(rhs)
    left_pg, right_pg = (rhs_pg, lhs_pg) if rev else (lhs_pg, rhs_pg)
    if (temp := _resolve_temporal(left_pg, right_pg, op, rev=rev)) is not None:
        return temp
    if (num := _resolve_numeric(left_pg, right_pg, rhs_pg)) is not None:
        return num
    return lhs_pg, None


def resolve_cmp_param_pg_type(lhs_pg: str | None, rhs: object) -> str | None:
    """Return an override PG type for mixed numeric comparisons (e.g. `Col[int] < Decimal`)."""
    if lhs_pg is None or isinstance(rhs, bool):
        return None
    if isinstance(rhs, Decimal) and not _is_numeric(lhs_pg):
        return "numeric"
    if isinstance(rhs, float) and lhs_pg in _INT_TYPES:
        return "float8"
    return None
