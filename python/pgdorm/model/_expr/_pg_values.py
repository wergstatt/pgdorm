"""PostgreSQL `Interval`, `Range[T]`, and canonical JSON serialization (`dump_json`)."""

import dataclasses
import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from typing import get_args
from uuid import UUID

_I32_MIN = -(2**31)
_I32_MAX = 2**31 - 1
_I64_MIN = -(2**63)
_I64_MAX = 2**63 - 1


def _check_int_range(val: object, name: str, lo: int, hi: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise TypeError(f"Interval.{name} must be an int, got {type(val).__name__}")
    if val < lo or val > hi:
        raise OverflowError(f"Interval.{name} out of range [{lo}, {hi}]: {val}")
    return val


@dataclass(frozen=True, kw_only=True, slots=True)
class Interval:
    """Lossless PostgreSQL `interval` value (`months`, `days`, `microseconds`)."""

    months: int = 0
    days: int = 0
    microseconds: int = 0

    def __post_init__(self) -> None:
        _check_int_range(self.months, "months", _I32_MIN, _I32_MAX)
        _check_int_range(self.days, "days", _I32_MIN, _I32_MAX)
        _check_int_range(self.microseconds, "microseconds", _I64_MIN, _I64_MAX)

    @classmethod
    def from_timedelta(cls, td: timedelta) -> Interval:
        us = td.seconds * 1_000_000 + td.microseconds
        return cls(days=td.days, microseconds=us)

    def to_timedelta(self) -> timedelta:
        if self.months != 0:
            raise ValueError(
                f"Cannot losslessly convert month-bearing Interval(months={self.months}) "
                "to datetime.timedelta."
            )
        return timedelta(days=self.days, microseconds=self.microseconds)


class Range[T]:
    """PostgreSQL discrete/continuous range value (`daterange`, `int4range`, `tstzrange`, ...)."""

    __slots__ = ("empty", "lower", "lower_inc", "upper", "upper_inc")
    lower: T | None
    upper: T | None
    lower_inc: bool
    upper_inc: bool
    empty: bool

    def __init__(
        self,
        lower: T | None = None,
        upper: T | None = None,
        *,
        lower_inc: bool = True,
        upper_inc: bool = False,
        empty: bool = False,
    ) -> None:
        if empty:
            object.__setattr__(self, "lower", None)
            object.__setattr__(self, "upper", None)
            object.__setattr__(self, "lower_inc", False)
            object.__setattr__(self, "upper_inc", False)
            object.__setattr__(self, "empty", True)
        else:
            object.__setattr__(self, "lower", lower)
            object.__setattr__(self, "upper", upper)
            object.__setattr__(self, "lower_inc", bool(lower_inc))
            object.__setattr__(self, "upper_inc", bool(upper_inc))
            object.__setattr__(self, "empty", False)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"Range is immutable (cannot set {name!r})")

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Range):
            return (self.empty, self.lower, self.upper, self.lower_inc, self.upper_inc) == (
                other.empty,
                other.lower,
                other.upper,
                other.lower_inc,
                other.upper_inc,
            )
        return NotImplemented

    def __hash__(self) -> int:
        return hash((self.empty, self.lower, self.upper, self.lower_inc, self.upper_inc))

    def __repr__(self) -> str:
        if self.empty:
            return "Range(empty=True)"
        return (
            f"Range(lower={self.lower!r}, upper={self.upper!r}, "
            f"lower_inc={self.lower_inc!r}, upper_inc={self.upper_inc!r})"
        )

    @classmethod
    def __get_pydantic_core_schema__(cls, source_type: object, handler: object) -> object:
        from pydantic_core import core_schema as cs  # noqa: PLC0415

        args = get_args(source_type)
        gen = getattr(handler, "generate_schema", None)
        elem_schema = gen(args[0]) if (args and callable(gen)) else cs.any_schema()
        td_schema = cs.typed_dict_schema(
            {
                "lower": cs.typed_dict_field(cs.nullable_schema(elem_schema), required=False),
                "upper": cs.typed_dict_field(cs.nullable_schema(elem_schema), required=False),
                "lower_inc": cs.typed_dict_field(cs.bool_schema(), required=False),
                "upper_inc": cs.typed_dict_field(cs.bool_schema(), required=False),
                "empty": cs.typed_dict_field(cs.bool_schema(), required=False),
            },
            extra_behavior="forbid",
        )

        def _from_dict(val: dict[str, object]) -> object:
            if val.get("empty"):
                return Range(empty=True)
            return Range(
                lower=val.get("lower"),
                upper=val.get("upper"),
                lower_inc=bool(val.get("lower_inc", True)),
                upper_inc=bool(val.get("upper_inc", False)),
            )

        def _to_dict(r: Range[object]) -> dict[str, object]:
            return {
                "lower": r.lower,
                "upper": r.upper,
                "lower_inc": r.lower_inc,
                "upper_inc": r.upper_inc,
                "empty": r.empty,
            }

        return cs.union_schema(
            [
                cs.is_instance_schema(cls),
                cs.no_info_after_validator_function(_from_dict, td_schema),
            ],
            serialization=cs.plain_serializer_function_ser_schema(_to_dict),
        )


def _json_default(obj: object) -> object:
    if isinstance(obj, Enum):
        val = obj.value
        if isinstance(val, (str, int, float, bool)) or val is None:
            return val
        return _json_default(val)
    if isinstance(
        obj,
        (
            UUID,
            Decimal,
            IPv4Address,
            IPv6Address,
            IPv4Interface,
            IPv6Interface,
            IPv4Network,
            IPv6Network,
        ),
    ):
        return str(obj)
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}
    model_dump = getattr(obj, "model_dump", None)
    if callable(model_dump):
        return model_dump(mode="json")
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def dump_json(value: object) -> str:
    """Serialize a Python value to canonical PostgreSQL JSON text (rejects NaN/Inf)."""
    return json.dumps(value, default=_json_default, allow_nan=False)


__all__ = [
    "Interval",
    "Range",
    "dump_json",
]
