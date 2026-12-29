"""Parameter slots, binders, window frames, ordering, and assignments."""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Never, Protocol, cast

from pgdorm.enums import FrameBoundKind, FrameOffsetDir, FrameUnits
from pgdorm.model._expr._errors import QueryBuildError


class TypeDecorator[PyT, DbT]:
    """Base class for custom Python <-> PostgreSQL bind/result value transformers."""

    impl: str = "text"

    def process_bind_param(self, value: PyT) -> DbT:
        # typing-boundary: default pass-through identity when PyT == DbT
        return cast(DbT, value)

    def process_result_value(self, value: DbT) -> PyT:
        # typing-boundary: default pass-through identity when PyT == DbT
        return cast(PyT, value)

    def validate_value(self, value: PyT) -> PyT:
        return value


class _ArrayDecorator(TypeDecorator[object, object]):
    """Apply an element `TypeDecorator` to every element of a `list[...]` column."""

    __slots__ = ("_elem", "impl")

    def __init__(self, elem: TypeDecorator[object, object]) -> None:
        self._elem = elem
        self.impl = f"{elem.impl}[]"

    def _map(self, value: object, fn: Callable[[object], object]) -> object:
        if isinstance(value, (list, tuple)):
            return [self._map(v, fn) for v in value]
        return None if value is None else fn(value)

    def process_bind_param(self, value: object) -> object:
        if not isinstance(value, (list, tuple)):
            raise TypeError(f"Array parameter expects a list or tuple, got {type(value).__name__}")
        return [self._map(v, self._elem.process_bind_param) for v in value]

    def process_result_value(self, value: object) -> object:
        return self._map(value, self._elem.process_result_value)


class _ColLikeProto(Protocol):
    @property
    def pg_type(self) -> str: ...
    @property
    def type_decorator(self) -> TypeDecorator[object, object] | None: ...


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class SlotBinder:
    """Transforms a runtime parameter value (e.g. TypeDecorator or JSONB model) before binding."""

    fn: Callable[[object], object] | None = None
    type_decorator: TypeDecorator[object, object] | None = None
    elementwise: bool = False
    is_array: bool = False
    is_jsonb: bool = False
    reject_none: bool = False
    pg_type: str | None = None

    def __post_init__(self) -> None:
        if self.fn is None and self.type_decorator is not None:
            object.__setattr__(self, "fn", self.type_decorator.process_bind_param)
        if (
            self.is_array
            and not self.elementwise
            and self.type_decorator is not None
            and not str(self.type_decorator.impl).endswith("[]")
        ):
            object.__setattr__(self, "elementwise", True)

    def bind(self, value: object) -> object:
        if value is None:
            if self.reject_none and self.fn is not None:
                return self.fn(None)
            return None
        fn = self.fn
        if fn is None:
            return value
        if not self.elementwise:
            return fn(value)
        if isinstance(value, (str, bytes, bytearray, memoryview)) or not isinstance(
            value, Sequence
        ):
            raise TypeError(
                f"Prepared array parameter expects a sequence, got {type(value).__name__}"
            )
        return [None if item is None else fn(item) for item in value]

    @classmethod
    def from_col(cls, col: _ColLikeProto) -> SlotBinder | None:
        dec = col.type_decorator
        if not isinstance(dec, TypeDecorator):
            return None
        is_arr = col.pg_type.endswith("[]") and not str(dec.impl).endswith("[]")
        return cls(fn=dec.process_bind_param, type_decorator=dec, elementwise=is_arr)


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class WindowFrame:
    """SQL window frame specification (`ROWS`/`RANGE`/`GROUPS BETWEEN ...`)."""

    units: FrameUnits = FrameUnits.ROWS
    start: FrameBoundKind | tuple[int | timedelta | Decimal | float, FrameOffsetDir] = (
        FrameBoundKind.UNBOUNDED_PRECEDING
    )
    end: FrameBoundKind | tuple[int | timedelta | Decimal | float, FrameOffsetDir] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.units, FrameUnits):
            raise TypeError(
                "WindowFrame.units must be a FrameUnits enum member, "
                f"got {type(self.units).__name__}"
            )
        _validate_frame_bound(self.units, self.start)
        if self.end is not None:
            _validate_frame_bound(self.units, self.end)


def _validate_frame_bound(units: FrameUnits, bound: object) -> None:
    if isinstance(bound, FrameBoundKind):
        return
    if not isinstance(bound, tuple):
        raise TypeError(
            f"WindowFrame bound must be FrameBoundKind or (offset, FrameOffsetDir), got {bound!r}"
        )
    if len(bound) != 2:
        raise QueryBuildError(
            f"Window frame offset bound must be a 2-tuple (offset, FrameOffsetDir), got {bound!r}"
        )
    val, direction = bound
    if not isinstance(direction, FrameOffsetDir):
        raise TypeError(f"Window frame direction must be FrameOffsetDir, got {direction!r}")
    if units is FrameUnits.RANGE:
        _validate_range_unit_offset(val)
        return
    if isinstance(val, (timedelta, Decimal, float)):
        raise QueryBuildError(f"Non-integer window frame offset {val!r} requires FrameUnits.RANGE")
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise ValueError(f"Window frame offset must be a non-negative integer, got {val!r}")


def _validate_range_unit_offset(val: object) -> None:
    if isinstance(val, bool):
        raise QueryBuildError("Window frame offset cannot be a boolean")
    if isinstance(val, int):
        if val < 0:
            raise QueryBuildError(f"Window frame offset must be >= 0, got {val}")
        return
    if isinstance(val, (timedelta, Decimal, float)):
        _validate_range_frame_offset(val)
        return
    raise QueryBuildError(f"Unsupported window frame offset type: {type(val).__name__}")


def _validate_range_frame_offset(val: timedelta | Decimal | float) -> None:
    if isinstance(val, timedelta):
        if val < timedelta(0):
            raise QueryBuildError("Window frame timedelta offset must be >= 0")
    elif isinstance(val, Decimal):
        if not val.is_finite() or val < 0:
            raise QueryBuildError(f"Window frame Decimal offset must be finite >= 0, got {val!r}")
    elif not math.isfinite(val) or val < 0:
        raise QueryBuildError(f"Window frame float offset must be finite >= 0, got {val!r}")


class ValueExpr[T]:
    """Covariant read-only expression value carrier (`Expr[T]` and `ParamRef[T]`)."""

    __slots__ = ()

    def _expr_value_type(self) -> T:
        raise NotImplementedError


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class Assign[OwnerT = Never]:
    """Typed column assignment (`Col.to(value)`) for UPDATE / ON CONFLICT / MERGE."""

    col: object
    value: object

    def _accepts_owner(self, _owner: OwnerT) -> None:
        raise NotImplementedError


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ParamRefBase:
    """Common frozen base for typed and untyped named parameter references."""

    name: str

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("param name must be non-empty")

    def _param_spec(self) -> tuple[str, str, SlotBinder | None]:
        return (self.name, "text", None)


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class UntypedParamRef(ParamRefBase):
    """Internal untyped parameter reference (rejected when PG type cannot be inferred)."""


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ParamRef[T](ParamRefBase, ValueExpr[T]):
    """Typed named parameter slot for `pg.prepare(...)`."""

    pg_type: str
    py_type: object = None
    binder: SlotBinder | None = field(default=None, compare=False)

    def _slot_binder(self) -> SlotBinder | None:
        return self.binder

    def _param_spec(self) -> tuple[str, str, SlotBinder | None]:
        return (self.name, self.pg_type, self.binder)


class SettingBase:
    """Marker base class for `Setting[T]` so expression guards avoid circular imports."""

    __slots__ = ()
    name: str
