"""Canonical parsers for PostgreSQL text-format scalars, geometry, and ranges."""

import ipaddress
import json
import re
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from typing import Never
from uuid import UUID

from pgdorm.enums import PgInfinity
from pgdorm.model import Box, Interval, Point, Range, UnknownEnumMemberError
from pgdorm.runtime._primitives import _codecs_oids as oids

_TRUE_BOOL_TEXTS = frozenset({"t", "true", "1", "y", "yes", "on"})
_FALSE_BOOL_TEXTS = frozenset({"f", "false", "0", "n", "no", "off"})
IP_NET_TYPES = frozenset({ipaddress.IPv4Network, ipaddress.IPv6Network})
ALL_IP_TYPES = IP_NET_TYPES | {
    ipaddress.IPv4Address,
    ipaddress.IPv6Address,
    ipaddress.IPv4Interface,
    ipaddress.IPv6Interface,
}
_PG_IV_TIME_RE = re.compile(r"^([+-]?)(\d+):(\d{2}):(\d{2})(?:\.(\d+))?$")
_PG_IV_UNITS: dict[str, tuple[int, int]] = (
    dict.fromkeys(("year", "years", "yr", "yrs"), (12, 0))
    | dict.fromkeys(("mon", "mons", "month", "months"), (1, 0))
    | dict.fromkeys(("day", "days"), (0, 1))
)


def parse_pg_infinity_text(raw: str) -> PgInfinity | None:
    """Parse PostgreSQL text infinity literals into `PgInfinity` or `None`."""
    low = raw.strip().lower()
    if low in ("infinity", "+infinity", "inf", "+inf"):
        return PgInfinity.POSITIVE
    return PgInfinity.NEGATIVE if low in ("-infinity", "-inf") else None


def parse_pg_date_text(raw: str) -> date | PgInfinity:
    """Parse PostgreSQL DATE text (including `infinity` / `-infinity`; rejects BC/>9999)."""
    if (inf := parse_pg_infinity_text(raw)) is not None:
        return inf
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"PostgreSQL date ({raw!r}) is out of Python date range") from exc


def parse_pg_time_text(raw: str) -> time:
    """Parse PostgreSQL TIME text (rejecting `24:00:00` outside Python `datetime.time`)."""
    if raw.startswith("24:00:00"):
        raise ValueError(f"PostgreSQL time ({raw!r}) is out of Python time range")
    return time.fromisoformat(raw)


def parse_pg_timestamp_text(raw: str) -> datetime | PgInfinity:
    """Parse PostgreSQL TIMESTAMP / TIMESTAMPTZ text (including `infinity` / `-infinity`)."""
    if (inf := parse_pg_infinity_text(raw)) is not None:
        return inf
    try:
        return datetime.fromisoformat(raw.replace(" ", "T"))
    except ValueError as exc:
        raise ValueError(f"PostgreSQL timestamp ({raw!r}) is out of Python datetime range") from exc


def _parse_pg_interval_hms(tok: str) -> int:
    if (m := _PG_IV_TIME_RE.match(tok)) is None:
        raise ValueError(f"Invalid PostgreSQL interval time component: {tok!r}")
    sign = -1 if m.group(1) == "-" else 1
    hh, mm, ss = int(m.group(2)), int(m.group(3)), int(m.group(4))
    frac = int(m.group(5).ljust(6, "0")[:6]) if m.group(5) is not None else 0
    return sign * ((hh * 3600 + mm * 60 + ss) * 1_000_000 + frac)


def parse_pg_interval_text(raw: str) -> timedelta | Interval | PgInfinity:
    """Parse PostgreSQL interval text into `timedelta`, `Interval`, or `PgInfinity`."""
    if (inf := parse_pg_infinity_text(raw)) is not None:
        return inf
    if not (tokens := raw.strip().split()):
        raise ValueError(f"Invalid PostgreSQL interval literal: {raw!r}")
    months = days = us = i = 0
    while i < len(tokens):
        tok = tokens[i]
        if ":" in tok:
            us += _parse_pg_interval_hms(tok)
            i += 1
        elif i + 1 < len(tokens) and (unit := _PG_IV_UNITS.get(tokens[i + 1].lower())) is not None:
            qty = int(tok)
            months, days, i = months + qty * unit[0], days + qty * unit[1], i + 2
        else:
            raise ValueError(f"Invalid PostgreSQL interval literal: {raw!r}")
    return (
        timedelta(days=days, microseconds=us)
        if months == 0
        else Interval(months=months, days=days, microseconds=us)
    )


def parse_pg_point_text(raw: str) -> Point | None:
    """Parse PostgreSQL POINT text `(x,y)` into `Point`, or `None` if malformed."""
    s = raw.strip()
    if s.startswith("(") and s.endswith(")") and len(parts := s[1:-1].split(",")) == 2:
        return Point(float(parts[0]), float(parts[1]))
    return None


def parse_pg_box_text(raw: str) -> Box | None:
    """Parse PostgreSQL BOX text `((x1,y1),(x2,y2))` or `(x1,y1),(x2,y2)` into `Box`."""
    parts = [p.strip() for p in raw.replace("(", "").replace(")", "").split(",") if p.strip()]
    if len(parts) == 4:
        return Box(Point(float(parts[0]), float(parts[1])), Point(float(parts[2]), float(parts[3])))
    return None


def split_pg_range_bounds(inner: str) -> tuple[str, str]:
    """Split the interior of a PostgreSQL range literal into `(lower_tok, upper_tok)`."""
    in_quotes, i, n = False, 0, len(inner)
    while i < n:
        ch = inner[i]
        if in_quotes and ch == "\\":
            i += 2
            continue
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == "," and not in_quotes:
            return inner[:i], inner[i + 1 :]
        i += 1
    return inner, ""


def _unescape_range_inner(inner: str) -> str:
    out, i, n = [], 0, len(inner)
    while i < n:
        ch = inner[i]
        if (ch == "\\" and i + 1 < n) or (ch == '"' and i + 1 < n and inner[i + 1] == '"'):
            out.append(inner[i + 1])
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def unquote_pg_range_bound(tok: str) -> str:
    """Strip surrounding double quotes and unescape `\\"`, `\"\"`, `\\\\` in a range bound."""
    s = tok.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        inner = s[1:-1]
        return inner if ("\\" not in inner and '""' not in inner) else _unescape_range_inner(inner)
    return s


_RANGE_BOUND_PARSERS_BY_OID: dict[int, Callable[[str], object]] = {
    oids.OID_INT4: int, oids.OID_INT8: int, oids.OID_NUMERIC: Decimal,
    oids.OID_DATE: parse_pg_date_text, oids.OID_TIMESTAMP: parse_pg_timestamp_text,
    oids.OID_TIMESTAMPTZ: parse_pg_timestamp_text,
}  # fmt: skip


def parse_pg_range_text(raw: str, sub_parser: Callable[[str], object]) -> Range[object] | None:
    """Parse a PostgreSQL range text literal using `sub_parser`, or `None` if malformed."""
    if raw == "empty":
        return Range(empty=True, lower_inc=False, upper_inc=False)
    if len(raw) < 3 or raw[0] not in "[(" or raw[-1] not in "])":
        return None
    lo_s, hi_s = split_pg_range_bounds(raw[1:-1])
    lo = sub_parser(unquote_pg_range_bound(lo_s)) if lo_s.strip() else None
    hi = sub_parser(unquote_pg_range_bound(hi_s)) if hi_s.strip() else None
    return Range(lower=lo, upper=hi, lower_inc=(raw[0] == "["), upper_inc=(raw[-1] == "]"))


def decode_pg_range_text(raw: str, subtype_oid: int) -> Range[object]:
    """Decode a PostgreSQL wire-text range literal for `subtype_oid`."""
    sub_parser = _RANGE_BOUND_PARSERS_BY_OID.get(subtype_oid, parse_pg_timestamp_text)
    if (parsed := parse_pg_range_text(raw, sub_parser)) is not None:
        return parsed
    raise ValueError(f"Invalid PostgreSQL range literal: {raw!r}")


def parse_pg_bool_text(raw: str) -> bool:
    low = raw.strip().lower()
    if low in _TRUE_BOOL_TEXTS:
        return True
    if low in _FALSE_BOOL_TEXTS:
        return False
    raise ValueError(f"Invalid PostgreSQL boolean literal: {raw!r}")


def _require_geom[T](fn: Callable[[str], T | None], raw: str, kind: str) -> T:
    if (parsed := fn(raw)) is not None:
        return parsed
    raise ValueError(f"Invalid PostgreSQL {kind} literal: {raw!r}")


def parse_pg_ip_for_types(raw: str, allowed: frozenset[object]) -> object:
    if allowed <= IP_NET_TYPES:
        net = ipaddress.ip_network(raw, strict=False)
        if type(net) in allowed:
            return net
        raise ValueError(f"Invalid PostgreSQL network literal: {raw!r}")
    ifc = ipaddress.ip_interface(raw)
    cand: object = (
        ifc.ip
        if (ifc.network.prefixlen == ifc.ip.max_prefixlen and type(ifc.ip) in allowed)
        else ifc
    )
    if type(cand) in allowed:
        return cand
    raise ValueError(f"Invalid PostgreSQL inet literal: {raw!r}")


DIRECT_PG_TEXT_PARSERS: dict[object, Callable[[str], object]] = {
    bool: parse_pg_bool_text, int: int, float: float, Decimal: Decimal, UUID: UUID,
    time: parse_pg_time_text, dict: json.loads,
    Point: lambda s: _require_geom(parse_pg_point_text, s, "point"),
    Box: lambda s: _require_geom(parse_pg_box_text, s, "box"),
}  # fmt: skip


def coerce_pg_interval_kind(val: object, interval_kind: str | None, label: str) -> object:
    if interval_kind == "timedelta" and isinstance(val, Interval):
        if val.months != 0:
            raise ValueError(
                f"Column {label!r} has non-zero months ({val.months}) and cannot convert to "
                "datetime.timedelta; annotate field as pgd.types.Interval instead"
            )
        return timedelta(days=val.days, microseconds=val.microseconds)
    if interval_kind == "pg_interval" and isinstance(val, timedelta):
        return Interval(
            months=0, days=val.days, microseconds=val.seconds * 1_000_000 + val.microseconds
        )
    return val


def coerce_pg_text_list(items: list[object], elem_fn: Callable[[object], object]) -> list[object]:
    if not items or not any(isinstance(x, (str, list)) for x in items):
        return items
    return [
        None
        if x is None
        else (coerce_pg_text_list(x, elem_fn) if isinstance(x, list) else elem_fn(x))
        for x in items
    ]


def check_pg_inf_allowed(val: object, *, allows_inf: bool, label: str) -> object:
    if not allows_inf and isinstance(val, PgInfinity):
        raise ValueError(
            f"Column {label!r} returned PostgreSQL {val.value!r} for non-PgInfinity field"
        )
    return val


def make_temporal_text_coercer(
    parser: Callable[[str], object], *, allows_inf: bool, label: str
) -> Callable[[object], object]:
    return lambda v: check_pg_inf_allowed(
        parser(v) if isinstance(v, str) else v, allows_inf=allows_inf, label=label
    )


def make_interval_text_coercer(
    iv_kind: str | None, *, allows_inf: bool, label: str
) -> Callable[[object], object]:
    def _coerce(val: object) -> object:
        out = check_pg_inf_allowed(
            parse_pg_interval_text(val) if isinstance(val, str) else val,
            allows_inf=allows_inf,
            label=label,
        )
        return coerce_pg_interval_kind(out, iv_kind, label) if iv_kind is not None else out

    return _coerce


def _raise_unknown_enum(enum_cls: type[Enum], val: object, label: str, exc: BaseException) -> Never:
    if "." in label:
        table, column = label.split(".", 1)
    else:
        table, column = None, (label or None)
    raw: int | str | bytes | float | Decimal | bool | None = (
        val
        if isinstance(val, (int, str, bytes, float, Decimal, bool)) or val is None
        else repr(val)
    )
    raise UnknownEnumMemberError(enum_cls, raw, table=table, column=column) from exc


def coerce_enum_post(val: object, enum_cls: type[object], label: str = "") -> object:
    """Coerce a wire value (or list) to `enum_cls`, raising `UnknownEnumMemberError` on miss."""
    if isinstance(val, list):
        return [None if item is None else coerce_enum_post(item, enum_cls, label) for item in val]
    if isinstance(val, enum_cls):
        return val
    try:
        if isinstance(val, str) and issubclass(enum_cls, int):
            return enum_cls(int(val))
        return enum_cls(val)
    except ValueError as exc:
        if issubclass(enum_cls, Enum):
            _raise_unknown_enum(enum_cls, val, label, exc)
        raise


def make_range_text_coercer(sub_coercer: Callable[[str], object]) -> Callable[[object], object]:
    return lambda v: (
        _require_geom(lambda s: parse_pg_range_text(s, sub_coercer), v, "range")
        if isinstance(v, str)
        else v
    )
