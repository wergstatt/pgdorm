"""Deterministic schema-driven scalar value synthesis for `pgdorm.testing.Factory`."""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import IntEnum
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network
from uuid import UUID

from pgdorm.testing._root import pgd


def _max_len_of(col: object) -> int | None:
    max_len = getattr(col, "max_len", None)
    if isinstance(max_len, int) and max_len > 0:
        return max_len
    pg_type = str(getattr(col, "pg_type", "")).lower()
    if pg_type.startswith(("varchar(", "character varying(", "char(", "character(")):
        inside = pg_type.split("(", 1)[1].rstrip(")")
        if inside.isdigit():
            return int(inside)
    return None


def _synth_str(col_name: str, seq: int, max_len: int | None) -> str:
    if "email" in col_name:
        full = f"u{seq}@example.test"
        if max_len is None or len(full) <= max_len:
            return full
        if len(short := f"e{seq}@e.t") <= max_len:
            return short
    if max_len is None:
        return f"{col_name}_{seq}"
    if max_len <= 2:
        return str(seq)[-1] if max_len == 1 else f"s{seq}"[-2:]
    base = f"{col_name}_{seq}"
    if len(base) <= max_len:
        return base
    suffix = str(seq)
    prefix_len = max(1, max_len - len(suffix))
    return (col_name[:prefix_len] + suffix)[:max_len]


def _synth_decimal(pg_type: str, seq: int) -> Decimal:
    lower = pg_type.lower()
    if "(" in lower and "," in lower:
        parts = lower.split("(", 1)[1].rstrip(")").split(",")
        if len(parts) == 2 and parts[1].strip().isdigit():
            scale = int(parts[1].strip())
            quant = Decimal(10) ** -scale
            return Decimal(seq).quantize(quant)
    return Decimal(seq)


def _synth_range(pg_type: str, seq: int) -> object:
    lower = pg_type.lower()
    if "daterange" in lower:
        start = date(2026, 1, 1) + timedelta(days=(seq - 1) * 10)
        return pgd.Range(lower=start, upper=start + timedelta(days=5))
    if "tstzrange" in lower:
        start_dt = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC) + timedelta(hours=(seq - 1) * 2)
        return pgd.Range(lower=start_dt, upper=start_dt + timedelta(hours=1))
    if "tsrange" in lower:
        start_n = datetime(2026, 1, 1, 12, 0, 0) + timedelta(hours=(seq - 1) * 2)  # noqa: DTZ001
        return pgd.Range(lower=start_n, upper=start_n + timedelta(hours=1))
    if "numrange" in lower:
        lo = Decimal((seq - 1) * 10)
        return pgd.Range(lower=lo, upper=lo + Decimal(5))
    lo_int = (seq - 1) * 10
    return pgd.Range(lower=lo_int, upper=lo_int + 5)


def _synth_temporal(pg_type: str, seq: int) -> object:
    if pg_type == "date":
        return date(2026, 1, 1) + timedelta(days=seq - 1)
    if pg_type.startswith("time ") or pg_type in ("time", "timetz"):
        return time(12, 0, 0)
    if "timestamptz" in pg_type or "with time zone" in pg_type:
        return datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC) + timedelta(seconds=seq - 1)
    if "timestamp" in pg_type:
        return datetime(2026, 1, 1, 12, 0, 0) + timedelta(seconds=seq - 1)  # noqa: DTZ001
    return None


def _synth_network_or_geom(pg_type: str, seq: int) -> object:
    octet = ((seq - 1) % 250) + 1
    if pg_type == "inet":
        return IPv4Address(f"10.0.0.{octet}")
    if pg_type == "cidr":
        return IPv4Network(f"10.0.{octet}.0/24")
    if pg_type == "point":
        return pgd.Point(float(seq), 0.0)
    if pg_type == "box":
        return pgd.Box(pgd.Point(float(seq) + 1.0, 1.0), pgd.Point(float(seq), 0.0))
    return None


def _synth_interval(col: object, seq: int) -> object:
    py_type = getattr(col, "py_type", None)
    if py_type is pgd.Interval:
        return pgd.Interval(days=seq)
    return timedelta(seconds=seq)


def _synth_enum_or_type_table(col: object) -> object | None:
    py_type = getattr(col, "py_type", None)
    if isinstance(py_type, type) and issubclass(py_type, IntEnum):
        members = list(py_type)
        if members:
            return members[0]
    fk_ref = getattr(col, "fk_target", None)
    if isinstance(fk_ref, type) and issubclass(fk_ref, pgd.TypeTable):
        enum_cls = getattr(fk_ref, "__pg_enum__", None)
        if isinstance(enum_cls, type) and issubclass(enum_cls, IntEnum):
            members = list(enum_cls)
            if members:
                return members[0]
    return None


def _as_plain_int(val: object) -> int | None:
    return val if isinstance(val, int) and not isinstance(val, bool) else None


def _expr_int_bounds(expr: object, col_name: str) -> tuple[int | None, int | None]:
    if (
        getattr(expr, "negated", None) is False
        and getattr(getattr(expr, "expr", None), "name", None) == col_name
    ):
        return (
            _as_plain_int(getattr(getattr(expr, "low", None), "value", None)),
            _as_plain_int(getattr(getattr(expr, "high", None), "value", None)),
        )
    rhs = (
        _as_plain_int(getattr(getattr(expr, "right", None), "value", None))
        if getattr(getattr(expr, "left", None), "name", None) == col_name
        else None
    )
    if rhs is None:
        return None, None
    op = getattr(expr, "op", None)
    bounds_map: dict[object, tuple[int | None, int | None]] = {
        ">=": (rhs, None),
        ">": (rhs + 1, None),
        "<=": (None, rhs),
        "<": (None, rhs - 1),
    }
    return bounds_map.get(op, (None, None))


def _int_bounds_from_checks(table: type[object], col_name: str) -> tuple[int | None, int | None]:
    lo: int | None = None
    hi: int | None = None
    for rc in getattr(table, "__pg_resolved_checks__", ()):
        c_lo, c_hi = _expr_int_bounds(getattr(rc, "expr", None), col_name)
        if c_lo is not None:
            lo = c_lo if lo is None else max(lo, c_lo)
        if c_hi is not None:
            hi = c_hi if hi is None else min(hi, c_hi)
    return lo, hi


def _clamp_int_seq(table: type[object], col_name: str, seq: int) -> int:
    lo, hi = _int_bounds_from_checks(table, col_name)
    if lo is not None and hi is not None and lo <= hi:
        return lo + ((seq - 1) % (hi - lo + 1))
    if lo is not None and seq < lo:
        return lo + (seq - 1)
    if hi is not None and seq > hi:
        return hi - (seq - 1)
    return seq


def _synth_by_pg_type(table: type[object], col: object, pg_type: str, seq: int) -> object:
    col_name = str(getattr(col, "name", "col"))
    val: object = _UNSUPPORTED
    if pg_type.endswith("[]"):
        val = []
    elif pg_type in ("smallint", "int2", "integer", "int4", "bigint", "int8"):
        val = _clamp_int_seq(table, col_name, seq)
    elif pg_type in ("real", "float4", "double precision", "float8"):
        val = float(seq)
    elif pg_type in ("boolean", "bool"):
        val = False
    elif pg_type.startswith(("numeric", "decimal")):
        val = _synth_decimal(pg_type, seq)
    elif pg_type == "bytea":
        val = f"{col_name}_{seq}".encode()
    elif pg_type == "uuid":
        val = UUID(int=0x10000000000040008000000000000000 + seq)
    elif pg_type == "interval":
        val = _synth_interval(col, seq)
    elif pg_type.endswith("range"):
        val = _synth_range(pg_type, seq)
    elif (temporal := _synth_temporal(pg_type, seq)) is not None:
        val = temporal
    elif (net_geom := _synth_network_or_geom(pg_type, seq)) is not None:
        val = net_geom
    elif pg_type in ("text", "citext") or pg_type.startswith(("varchar", "character", "char")):
        val = _synth_str(col_name, seq, _max_len_of(col))
    return val


_UNSUPPORTED = object()


def synthesize_column_value(table: type[object], col: object, seq: int) -> object:
    enum_val = _synth_enum_or_type_table(col)
    if enum_val is not None:
        return enum_val
    py_type = getattr(col, "py_type", None)
    if py_type is IPv6Address:
        return IPv6Address(f"2001:db8::{seq}")
    if py_type is IPv6Network:
        return IPv6Network(f"2001:db8:{seq}::/48")
    pg_type = str(getattr(col, "pg_type", "")).lower().strip().removeprefix("custom:")
    val = _synth_by_pg_type(table, col, pg_type, seq)
    if val is not _UNSUPPORTED:
        return val
    raise TypeError(
        f"Cannot synthesize default for {getattr(table, '__pg_table__', table.__name__)}."
        f"{getattr(col, 'name', '?')} "
        f"(pg_type={pg_type!r}); pass an explicit override or factory default."
    )


__all__ = ["synthesize_column_value"]
