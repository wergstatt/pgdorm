"""Native PostgreSQL geometric types (`Point`, `Box`) and text/array codecs."""

import math
import re
from collections.abc import Sequence
from typing import Protocol

from pydantic import GetCoreSchemaHandler
from pydantic_core import core_schema as cs

from pgdorm.model._expr._setting import TypeDecorator

_FLOAT_PAT = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_POINT_RE = re.compile(rf"^\s*\(\s*({_FLOAT_PAT})\s*,\s*({_FLOAT_PAT})\s*\)\s*$")
_BOX_RE = re.compile(
    rf"^\s*\(?\s*\(\s*({_FLOAT_PAT})\s*,\s*({_FLOAT_PAT})\s*\)\s*,\s*"
    rf"\(\s*({_FLOAT_PAT})\s*,\s*({_FLOAT_PAT})\s*\)\s*\)?\s*$"
)


def _check_coord(val: object, attr: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise TypeError(f"Point.{attr} must be a finite int or float, got {type(val).__name__}")
    fval = float(val)
    if not math.isfinite(fval):
        raise ValueError(f"Point.{attr} must be finite, got {val!r}")
    return fval


class Point:
    """PostgreSQL `point` `(x, y)` coordinate pair."""

    __slots__ = ("x", "y")
    x: float
    y: float

    def __init__(self, x: float, y: float) -> None:
        object.__setattr__(self, "x", _check_coord(x, "x"))
        object.__setattr__(self, "y", _check_coord(y, "y"))

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"Point is immutable (cannot set {name!r})")

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Point):
            return self.x == other.x and self.y == other.y
        return NotImplemented

    def __hash__(self) -> int:
        return hash((self.x, self.y))

    def __repr__(self) -> str:
        return f"Point(x={self.x!r}, y={self.y!r})"

    def __str__(self) -> str:
        return f"({self.x!r},{self.y!r})"

    @classmethod
    def __get_pydantic_core_schema__(
        cls, _source: object, _handler: GetCoreSchemaHandler
    ) -> cs.CoreSchema:
        td = cs.typed_dict_schema(
            {
                "x": cs.typed_dict_field(cs.float_schema(), required=True),
                "y": cs.typed_dict_field(cs.float_schema(), required=True),
            },
            extra_behavior="forbid",
        )

        def _from_dict(d: dict[str, float]) -> Point:
            return cls(d.get("x", 0.0), d.get("y", 0.0))

        return cs.union_schema(
            [
                cs.is_instance_schema(cls),
                cs.no_info_after_validator_function(parse_pg_point, cs.str_schema()),
                cs.no_info_after_validator_function(_from_dict, td),
            ],
            serialization=cs.plain_serializer_function_ser_schema(str),
        )


class Box:
    """PostgreSQL `box` normalized with upper-right (`high`) and lower-left (`low`) corners."""

    __slots__ = ("high", "low")
    high: Point
    low: Point

    def __init__(self, a: Point, b: Point) -> None:
        if not isinstance(a, Point) or not isinstance(b, Point):
            raise TypeError(
                f"Box corners must be pg.Point instances, got "
                f"({type(a).__name__}, {type(b).__name__})"
            )
        object.__setattr__(self, "high", Point(max(a.x, b.x), max(a.y, b.y)))
        object.__setattr__(self, "low", Point(min(a.x, b.x), min(a.y, b.y)))

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"Box is immutable (cannot set {name!r})")

    @classmethod
    def from_bounds(cls, x1: float, y1: float, x2: float, y2: float) -> Box:
        return cls(Point(x1, y1), Point(x2, y2))

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Box):
            return self.high == other.high and self.low == other.low
        return NotImplemented

    def __hash__(self) -> int:
        return hash((self.high, self.low))

    def __repr__(self) -> str:
        return f"Box(high={self.high!r}, low={self.low!r})"

    def __str__(self) -> str:
        return f"({self.high},{self.low})"

    @classmethod
    def __get_pydantic_core_schema__(
        cls, _source: object, handler: GetCoreSchemaHandler
    ) -> cs.CoreSchema:
        pt_schema = handler.generate_schema(Point)
        td = cs.typed_dict_schema(
            {
                "high": cs.typed_dict_field(pt_schema, required=True),
                "low": cs.typed_dict_field(pt_schema, required=True),
            },
            extra_behavior="forbid",
        )

        def _from_dict(d: dict[str, Point]) -> Box:
            high, low = d.get("high"), d.get("low")
            assert high is not None
            assert low is not None
            return cls(high, low)

        return cs.union_schema(
            [
                cs.is_instance_schema(cls),
                cs.no_info_after_validator_function(parse_pg_box, cs.str_schema()),
                cs.no_info_after_validator_function(_from_dict, td),
            ],
            serialization=cs.plain_serializer_function_ser_schema(str),
        )


def parse_pg_point(text: str) -> Point:
    m = _POINT_RE.match(text)
    if m is None:
        raise ValueError(f"Invalid PostgreSQL point literal: {text!r}")
    return Point(float(m.group(1)), float(m.group(2)))


def parse_pg_box(text: str) -> Box:
    m = _BOX_RE.match(text)
    if m is None:
        raise ValueError(f"Invalid PostgreSQL box literal: {text!r}")
    return Box(
        Point(float(m.group(1)), float(m.group(2))),
        Point(float(m.group(3)), float(m.group(4))),
    )


def _read_geom_token(inner: str, pos: int, sep: str, orig: str) -> tuple[str | None, int]:
    if inner[pos] == '"':
        end = inner.find('"', pos + 1)
        if end < 0:
            raise ValueError(f"Invalid PostgreSQL geometric array literal: {orig!r}")
        nxt = end + 1
        if nxt < len(inner) and inner[nxt] == sep:
            nxt += 1
        return inner[pos + 1 : end], nxt
    sep_pos = inner.find(sep, pos)
    tok = inner[pos:] if sep_pos < 0 else inner[pos:sep_pos]
    nxt = len(inner) if sep_pos < 0 else sep_pos + 1
    return (None if tok.upper() == "NULL" else tok), nxt


def _split_pg_geom_array(text: str, *, sep: str) -> list[str | None]:
    stripped = text.strip()
    if len(stripped) < 2 or stripped[0] != "{" or stripped[-1] != "}":
        raise ValueError(f"Invalid PostgreSQL geometric array literal: {text!r}")
    inner = stripped[1:-1]
    if not inner:
        return []
    out: list[str | None] = []
    pos = 0
    while pos < len(inner):
        tok, pos = _read_geom_token(inner, pos, sep, text)
        out.append(tok)
    return out


class _PointCodec(TypeDecorator[object, object]):
    impl = "custom:point"

    def process_bind_param(self, value: object) -> str:
        if not isinstance(value, Point):
            raise TypeError(f"Expected pg.Point, got {type(value).__name__}")
        return str(value)

    def process_result_value(self, value: object) -> Point:
        if isinstance(value, Point):
            return value
        if not isinstance(value, str):
            raise TypeError(f"Expected PostgreSQL point text, got {type(value).__name__}")
        return parse_pg_point(value)


class _BoxCodec(TypeDecorator[object, object]):
    impl = "custom:box"

    def process_bind_param(self, value: object) -> str:
        if not isinstance(value, Box):
            raise TypeError(f"Expected pg.Box, got {type(value).__name__}")
        return str(value)

    def process_result_value(self, value: object) -> Box:
        if isinstance(value, Box):
            return value
        if not isinstance(value, str):
            raise TypeError(f"Expected PostgreSQL box text, got {type(value).__name__}")
        return parse_pg_box(value)


class _GeomElemCodec[T](Protocol):
    def process_bind_param(self, value: object) -> str: ...
    def process_result_value(self, value: object) -> T: ...


class _GeomArrayCodec[T](TypeDecorator[object, object]):
    def __init__(
        self,
        elem_codec: _GeomElemCodec[T],
        elem_cls: type[T],
        *,
        sep: str,
        impl: str,
    ) -> None:
        self._elem = elem_codec
        self._elem_cls = elem_cls
        self._sep = sep
        self.impl = impl

    def process_bind_param(self, value: object) -> list[str | None]:
        if isinstance(value, (str, bytes, bytearray, memoryview)) or not isinstance(
            value, Sequence
        ):
            raise TypeError(f"Expected sequence of geometric values, got {type(value).__name__}")
        return [None if item is None else self._elem.process_bind_param(item) for item in value]

    def process_result_value(self, value: object) -> list[T | None]:
        if isinstance(value, str):
            raw_items: Sequence[object] = _split_pg_geom_array(value, sep=self._sep)
        elif isinstance(value, list):
            raw_items = value
        else:
            raise TypeError(
                f"Expected PostgreSQL geometric array text or list, got {type(value).__name__}"
            )
        out: list[T | None] = []
        for item in raw_items:
            if item is None:
                out.append(None)
            elif isinstance(item, self._elem_cls):
                out.append(item)
            else:
                out.append(self._elem.process_result_value(item))
        return out


_POINT_CODEC = _PointCodec()
_BOX_CODEC = _BoxCodec()
_POINT_ARRAY_CODEC: _GeomArrayCodec[Point] = _GeomArrayCodec(
    _POINT_CODEC, Point, sep=",", impl="custom:point[]"
)
_BOX_ARRAY_CODEC: _GeomArrayCodec[Box] = _GeomArrayCodec(
    _BOX_CODEC, Box, sep=";", impl="custom:box[]"
)


def geom_array_decorator(
    inner: object, *, array_dims: int
) -> _GeomArrayCodec[Point] | _GeomArrayCodec[Box] | None:
    if array_dims != 0:
        return None
    if inner is _POINT_CODEC:
        return _POINT_ARRAY_CODEC
    if inner is _BOX_CODEC:
        return _BOX_ARRAY_CODEC
    return None


__all__ = [
    "_BOX_ARRAY_CODEC",
    "_BOX_CODEC",
    "_POINT_ARRAY_CODEC",
    "_POINT_CODEC",
    "Box",
    "Point",
    "geom_array_decorator",
    "parse_pg_box",
    "parse_pg_point",
]
