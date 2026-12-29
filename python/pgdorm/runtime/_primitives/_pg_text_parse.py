"""Canonical parsers for PostgreSQL text-format scalars, geometry, and ranges."""

import re
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from pgdorm.enums import PgInfinity
from pgdorm.model import Box, Interval, Point, Range
from pgdorm.runtime._primitives import _codecs_oids as oids

_PG_IV_TIME_RE = re.compile(r"^([+-]?)(\d+):(\d{2}):(\d{2})(?:\.(\d+))?$")
_PG_IV_UNITS: dict[str, tuple[int, int]] = {
    "year": (12, 0),
    "years": (12, 0),
    "yr": (12, 0),
    "yrs": (12, 0),
    "mon": (1, 0),
    "mons": (1, 0),
    "month": (1, 0),
    "months": (1, 0),
    "day": (0, 1),
    "days": (0, 1),
}


def parse_pg_infinity_text(raw: str) -> PgInfinity | None:
    """Parse PostgreSQL text infinity literals into `PgInfinity` or `None`."""
    low = raw.strip().lower()
    if low in ("infinity", "+infinity", "inf", "+inf"):
        return PgInfinity.POSITIVE
    if low in ("-infinity", "-inf"):
        return PgInfinity.NEGATIVE
    return None


def parse_pg_date_text(raw: str) -> date | PgInfinity:
    """Parse PostgreSQL DATE text (including `infinity` / `-infinity`; rejects BC/>9999)."""
    inf = parse_pg_infinity_text(raw)
    if inf is not None:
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
    inf = parse_pg_infinity_text(raw)
    if inf is not None:
        return inf
    try:
        return datetime.fromisoformat(raw.replace(" ", "T"))
    except ValueError as exc:
        raise ValueError(f"PostgreSQL timestamp ({raw!r}) is out of Python datetime range") from exc


def _parse_pg_interval_hms(tok: str) -> int:
    m = _PG_IV_TIME_RE.match(tok)
    if m is None:
        raise ValueError(f"Invalid PostgreSQL interval time component: {tok!r}")
    sign = -1 if m.group(1) == "-" else 1
    hh, mm, ss = int(m.group(2)), int(m.group(3)), int(m.group(4))
    frac = int(m.group(5).ljust(6, "0")[:6]) if m.group(5) is not None else 0
    return sign * ((hh * 3600 + mm * 60 + ss) * 1_000_000 + frac)


def parse_pg_interval_text(raw: str) -> timedelta | Interval | PgInfinity:
    """Parse PostgreSQL interval text into `timedelta`, `Interval`, or `PgInfinity`."""
    inf = parse_pg_infinity_text(raw)
    if inf is not None:
        return inf
    tokens = raw.strip().split()
    if not tokens:
        raise ValueError(f"Invalid PostgreSQL interval literal: {raw!r}")
    months = days = us = 0
    i, n = 0, len(tokens)
    while i < n:
        tok = tokens[i]
        if ":" in tok:
            us += _parse_pg_interval_hms(tok)
            i += 1
        elif i + 1 < n and (unit := _PG_IV_UNITS.get(tokens[i + 1].lower())) is not None:
            qty = int(tok)
            months += qty * unit[0]
            days += qty * unit[1]
            i += 2
        else:
            raise ValueError(f"Invalid PostgreSQL interval literal: {raw!r}")
    if months == 0:
        return timedelta(days=days, microseconds=us)
    return Interval(months=months, days=days, microseconds=us)


def parse_pg_point_text(raw: str) -> Point | None:
    """Parse PostgreSQL POINT text `(x,y)` into `Point`, or `None` if malformed."""
    s = raw.strip()
    if s.startswith("(") and s.endswith(")"):
        parts = s[1:-1].split(",")
        if len(parts) == 2:
            return Point(float(parts[0]), float(parts[1]))
    return None


def parse_pg_box_text(raw: str) -> Box | None:
    """Parse PostgreSQL BOX text `((x1,y1),(x2,y2))` or `(x1,y1),(x2,y2)` into `Box`."""
    cleaned = raw.replace("(", "").replace(")", "")
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    if len(parts) == 4:
        return Box(
            Point(float(parts[0]), float(parts[1])),
            Point(float(parts[2]), float(parts[3])),
        )
    return None


def split_pg_range_bounds(inner: str) -> tuple[str, str]:
    """Split the interior of a PostgreSQL range literal into `(lower_tok, upper_tok)`."""
    in_quotes = False
    i = 0
    n = len(inner)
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
    out: list[str] = []
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch == "\\" and i + 1 < n:
            out.append(inner[i + 1])
            i += 2
        elif ch == '"' and i + 1 < n and inner[i + 1] == '"':
            out.append('"')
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
        if "\\" not in inner and '""' not in inner:
            return inner
        return _unescape_range_inner(inner)
    return s


_RANGE_BOUND_PARSERS_BY_OID: dict[int, Callable[[str], object]] = {
    oids.OID_INT4: int,
    oids.OID_INT8: int,
    oids.OID_NUMERIC: Decimal,
    oids.OID_DATE: parse_pg_date_text,
    oids.OID_TIMESTAMP: parse_pg_timestamp_text,
    oids.OID_TIMESTAMPTZ: parse_pg_timestamp_text,
}

RANGE_BOUND_PARSERS_BY_NAME: dict[str, Callable[[str], object]] = {
    "int4range": int,
    "int8range": int,
    "numrange": Decimal,
    "daterange": parse_pg_date_text,
    "tsrange": parse_pg_timestamp_text,
    "tstzrange": parse_pg_timestamp_text,
}


def parse_pg_range_text(raw: str, sub_parser: Callable[[str], object]) -> Range[object] | None:
    """Parse a PostgreSQL range text literal using `sub_parser`, or `None` if malformed."""
    if raw == "empty":
        return Range(empty=True, lower_inc=False, upper_inc=False)
    if len(raw) < 3 or raw[0] not in "[(" or raw[-1] not in "])":
        return None
    lo_s, hi_s = split_pg_range_bounds(raw[1:-1])
    lo = sub_parser(unquote_pg_range_bound(lo_s)) if lo_s.strip() else None
    hi = sub_parser(unquote_pg_range_bound(hi_s)) if hi_s.strip() else None
    return Range(
        lower=lo,
        upper=hi,
        lower_inc=(raw[0] == "["),
        upper_inc=(raw[-1] == "]"),
    )


def decode_pg_range_text(raw: str, subtype_oid: int) -> Range[object]:
    """Decode a PostgreSQL wire-text range literal for `subtype_oid`."""
    sub_parser = _RANGE_BOUND_PARSERS_BY_OID.get(subtype_oid, parse_pg_timestamp_text)
    parsed = parse_pg_range_text(raw, sub_parser)
    if parsed is None:
        raise ValueError(f"Invalid PostgreSQL range literal: {raw!r}")
    return parsed
