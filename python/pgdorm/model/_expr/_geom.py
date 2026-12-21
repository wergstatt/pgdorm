"""Native PostgreSQL geometric value types (`Point`, `Box`) and wire text codecs."""

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import ClassVar

_NUM_RE = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_POINT_RE = re.compile(rf"^\s*\(\s*({_NUM_RE})\s*,\s*({_NUM_RE})\s*\)\s*$")
_BOX_RE = re.compile(
    rf"^\s*\(?\s*\(\s*({_NUM_RE})\s*,\s*({_NUM_RE})\s*\)\s*,\s*"
    rf"\(\s*({_NUM_RE})\s*,\s*({_NUM_RE})\s*\)\s*\)?\s*$"
)


def _coerce_coord(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"Point.{name} must be a finite int or float, got {type(value).__name__}")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"Point.{name} must be finite, got {value!r}")
    return out


@dataclass(frozen=True, kw_only=True, slots=True)
class Point:
    """Native PostgreSQL `point` coordinate pair `(x, y)`."""

    x: float = field(kw_only=False)
    y: float = field(kw_only=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "x", _coerce_coord(self.x, name="x"))
        object.__setattr__(self, "y", _coerce_coord(self.y, name="y"))

    def __str__(self) -> str:
        return f"({self.x!r},{self.y!r})"


@dataclass(frozen=True, kw_only=True, slots=True)
class Box:
    """Native PostgreSQL `box` rectangle canonicalized to `(high, low)` opposite corners."""

    high: Point = field(kw_only=False)
    low: Point = field(kw_only=False)

    def __post_init__(self) -> None:
        if not isinstance(self.high, Point) or not isinstance(self.low, Point):
            raise TypeError(
                f"Box corners must be pg.Point instances, got "
                f"({type(self.high).__name__}, {type(self.low).__name__})"
            )
        p1, p2 = self.high, self.low
        hi = Point(max(p1.x, p2.x), max(p1.y, p2.y))
        lo = Point(min(p1.x, p2.x), min(p1.y, p2.y))
        object.__setattr__(self, "high", hi)
        object.__setattr__(self, "low", lo)

    @classmethod
    def from_bounds(cls, x1: float, y1: float, x2: float, y2: float) -> Box:
        """Construct a canonical `Box` from any two opposite corner coordinates."""
        return cls(Point(x1, y1), Point(x2, y2))

    def __str__(self) -> str:
        return f"({self.high},{self.low})"


def parse_pg_point(raw: str) -> Point:
    """Parse PostgreSQL `point_out` text `'(x,y)'` into a `Point`."""
    match = _POINT_RE.match(raw)
    if match is None:
        raise ValueError(f"Invalid PostgreSQL point literal: {raw!r}")
    return Point(float(match.group(1)), float(match.group(2)))


def parse_pg_box(raw: str) -> Box:
    """Parse PostgreSQL `box_out` / `box_in` text `'(x1,y1),(x2,y2)'` into a `Box`."""
    match = _BOX_RE.match(raw)
    if match is None:
        raise ValueError(f"Invalid PostgreSQL box literal: {raw!r}")
    return Box(
        Point(float(match.group(1)), float(match.group(2))),
        Point(float(match.group(3)), float(match.group(4))),
    )


class _PointCodec:
    """Internal PostgreSQL `point` text-wire bind/result codec."""

    __slots__ = ()

    def process_bind_param(self, value: Point) -> str:
        if not isinstance(value, Point):
            raise TypeError(f"Expected pg.Point for point column, got {type(value).__name__}")
        return str(value)

    def process_result_value(self, value: object) -> Point:
        if isinstance(value, Point):
            return value
        if isinstance(value, str):
            return parse_pg_point(value)
        raise TypeError(f"Expected PostgreSQL point text, got {type(value).__name__}")


class _BoxCodec:
    """Internal PostgreSQL `box` text-wire bind/result codec."""

    __slots__ = ()

    def process_bind_param(self, value: Box) -> str:
        if not isinstance(value, Box):
            raise TypeError(f"Expected pg.Box for box column, got {type(value).__name__}")
        return str(value)

    def process_result_value(self, value: object) -> Box:
        if isinstance(value, Box):
            return value
        if isinstance(value, str):
            return parse_pg_box(value)
        raise TypeError(f"Expected PostgreSQL box text, got {type(value).__name__}")


def _split_pg_geom_array(raw: str, *, sep: str) -> list[str | None]:
    stripped = raw.strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        raise ValueError(f"Invalid PostgreSQL geometric array literal: {raw!r}")
    inner = stripped[1:-1]
    if not inner:
        return []
    out: list[str | None] = []
    cur: list[str] = []
    in_quotes = False
    for ch in inner:
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == sep and not in_quotes:
            part = "".join(cur).strip()
            out.append(None if part == "NULL" else part)
            cur.clear()
        else:
            cur.append(ch)
    part = "".join(cur).strip()
    out.append(None if part == "NULL" else part)
    return out


class _GeomArrayCodec[T: (Point, Box)]:
    """Array codec for `list[Point]` (`point[]`, `,`) and `list[Box]` (`box[]`, `;`)."""

    _binds_sequence: ClassVar[bool] = True
    __slots__ = ("_elem", "_sep")

    def __init__(self, elem: _PointCodec | _BoxCodec, *, sep: str) -> None:
        self._elem = elem
        self._sep = sep

    def process_bind_param(self, value: Sequence[T | None]) -> list[str | None]:
        if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
            raise TypeError(f"Expected sequence of geometric values, got {type(value).__name__}")
        return [
            None if item is None else self._elem.process_bind_param(item)  # ty: ignore[invalid-argument-type]
            for item in value
        ]

    def process_result_value(self, value: object) -> list[Point | Box | None]:
        if isinstance(value, list):
            return [None if v is None else self._elem.process_result_value(v) for v in value]
        if isinstance(value, str):
            return [
                None if item is None else self._elem.process_result_value(item)
                for item in _split_pg_geom_array(value, sep=self._sep)
            ]
        raise TypeError(
            f"Expected PostgreSQL geometric array text or list, got {type(value).__name__}"
        )


_POINT_CODEC = _PointCodec()
_BOX_CODEC = _BoxCodec()
_POINT_ARRAY_CODEC: _GeomArrayCodec[Point] = _GeomArrayCodec(_POINT_CODEC, sep=",")
_BOX_ARRAY_CODEC: _GeomArrayCodec[Box] = _GeomArrayCodec(_BOX_CODEC, sep=";")


def geom_array_decorator(
    elem_decorator: object, *, array_dims: int
) -> _GeomArrayCodec[Point] | _GeomArrayCodec[Box] | None:
    if array_dims == 0:
        if elem_decorator is _POINT_CODEC:
            return _POINT_ARRAY_CODEC
        if elem_decorator is _BOX_CODEC:
            return _BOX_ARRAY_CODEC
    return None
