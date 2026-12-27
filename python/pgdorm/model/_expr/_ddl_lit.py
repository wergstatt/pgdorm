"""DDL/policy literal formatting helpers for `LitNode` values."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from uuid import UUID

from pgdorm.model._expr._ast import LitNode
from pgdorm.model._expr._geom import Box, Point
from pgdorm.model._expr._idents import quote_literal
from pgdorm.model._expr._pg_markers import Interval, Range, dump_json
from pgdorm.model._expr._pg_type import PgType


def format_temporal_for_ddl(val: object) -> str | None:
    if isinstance(val, datetime):
        s = val.isoformat(sep=" ")
        return s[:-6] + "+00" if s.endswith("+00:00") else s
    if isinstance(val, date):
        return val.isoformat()
    if isinstance(val, time):
        return val.isoformat()
    if isinstance(val, timedelta):
        return f"{val.total_seconds()} seconds"
    return None


def _emit_str_lit_ddl(val: str, pg_type: str | None) -> str:
    q = quote_literal(val)
    if pg_type and pg_type not in ("text", "varchar") and not pg_type.startswith("varchar("):
        return f"{q}::{pg_type.removeprefix('custom:')}"
    return q


def _emit_temporal_lit_ddl(val: datetime | date | time | timedelta, pg_type: str | None) -> str:
    formatted = format_temporal_for_ddl(val)
    if formatted is None:
        return quote_literal(str(val))
    if pg_type in ("timestamp", "timestamptz", "date", "time", "interval"):
        cast_ty = pg_type
    elif isinstance(val, datetime):
        cast_ty = "timestamptz" if val.tzinfo is not None else "timestamp"
    elif isinstance(val, date):
        cast_ty = "date"
    elif isinstance(val, time):
        cast_ty = "time"
    else:
        cast_ty = "interval"
    return f"{quote_literal(formatted)}::{cast_ty}"


def _emit_range_lit_ddl(val: Range[object], pg_type: str | None) -> str:
    cast_ty = pg_type or "daterange"
    if val.empty:
        return f"'empty'::{cast_ty}"
    lo = "[" if val.lower_inc else "("
    hi = "]" if val.upper_inc else ")"
    lo_s = "" if val.lower is None else str(val.lower)
    hi_s = "" if val.upper is None else str(val.upper)
    return f"{quote_literal(f'{lo}{lo_s},{hi_s}{hi}')}::{cast_ty}"


def _emit_array_lit_ddl(val: list[object] | tuple[object, ...], pg_type: str | None) -> str:
    elem_ty = pg_type[:-2] if pg_type and pg_type.endswith("[]") else None
    items = ", ".join(emit_lit_ddl(LitNode(value=x, pg_type=elem_ty)) for x in val)
    cast_sql = PgType.parse(pg_type).sql if pg_type else "TEXT[]"
    return f"ARRAY[{items}]::{cast_sql}"


def _emit_scalar_lit_ddl(val: object, pg_type: str | None) -> str | None:
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        return repr(val)
    if isinstance(val, Decimal):
        return str(val)
    if isinstance(val, str):
        return _emit_str_lit_ddl(val, pg_type)
    return None


def _emit_geom_or_interval_ddl(val: object) -> str | None:
    if isinstance(val, UUID):
        return f"{quote_literal(str(val))}::uuid"
    if isinstance(val, Interval):
        txt = f"{val.months} months {val.days} days {val.microseconds} us"
        return f"{quote_literal(txt)}::interval"
    if isinstance(val, (Point, Box)):
        cast_t = "point" if isinstance(val, Point) else "box"
        return f"{quote_literal(str(val))}::{cast_t}"
    return None


def _emit_rich_lit_ddl(val: object, pg_type: str | None) -> str:
    if (simple := _emit_geom_or_interval_ddl(val)) is not None:
        return simple
    if isinstance(val, (datetime, date, time, timedelta)):
        return _emit_temporal_lit_ddl(val, pg_type)
    if isinstance(val, Range):
        return _emit_range_lit_ddl(val, pg_type)
    if isinstance(val, (list, tuple)):
        return _emit_array_lit_ddl(val, pg_type)
    if isinstance(val, dict):
        return f"{quote_literal(dump_json(val))}::jsonb"
    return quote_literal(str(val))


def emit_lit_ddl(node: LitNode) -> str:
    val = node.value
    if val is None or node.is_null_lit:
        return "NULL"
    if isinstance(val, Enum):
        val = val.value
    scalar = _emit_scalar_lit_ddl(val, node.pg_type)
    if scalar is not None:
        return scalar
    return _emit_rich_lit_ddl(val, node.pg_type)


__all__ = ["emit_lit_ddl", "format_temporal_for_ddl"]
