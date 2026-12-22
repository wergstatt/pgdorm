"""Typed PostgreSQL partition bound builders (`RANGE`, `LIST`, `HASH`, `DEFAULT`)."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import ClassVar, Literal
from uuid import UUID

type PartitionBoundStrategy = Literal["RANGE", "LIST", "HASH", "DEFAULT"]


@dataclass(frozen=True, kw_only=True, slots=True)
class _BoundLimit:
    keyword: Literal["MINVALUE", "MAXVALUE"]


_MINVALUE = _BoundLimit(keyword="MINVALUE")
_MAXVALUE = _BoundLimit(keyword="MAXVALUE")

type PartitionScalar = (
    int | float | Decimal | str | bool | date | datetime | UUID | Enum | _BoundLimit | None
)


def _format_scalar_literal(value: object, *, allow_naive: bool = False) -> str:
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    if isinstance(value, datetime):
        _validate_naive_bound(value, allow_naive=allow_naive)
        return f"'{value.isoformat()}'"
    if isinstance(value, date):
        return f"'{value.isoformat()}'"
    if isinstance(value, UUID):
        return f"'{value}'"
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    raise TypeError(f"Unsupported partition bound literal type: {type(value).__name__}")


def _validate_naive_bound(value: object, *, allow_naive: bool) -> None:
    if allow_naive:
        return
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, datetime) and (value.tzinfo is None or value.utcoffset() is None):
        raise ValueError(
            f"Partition bound datetime {value!r} must be timezone-aware "
            "(e.g. tzinfo=timezone.utc) to avoid session TimeZone ambiguity; "
            "pass allow_naive=True only for TIMESTAMP WITHOUT TIME ZONE columns."
        )


def _format_bound_value(
    value: PartitionScalar, *, allow_limit: bool, allow_null: bool, allow_naive: bool = False
) -> str:
    if isinstance(value, _BoundLimit):
        if not allow_limit:
            raise ValueError(f"{value.keyword} is only valid in RANGE partition bounds")
        return value.keyword
    if value is None:
        if not allow_null:
            raise ValueError("NULL is only valid in LIST partition bounds")
        return "NULL"
    return _format_scalar_literal(value, allow_naive=allow_naive)


def _as_bound_tuple(
    val: PartitionScalar | tuple[PartitionScalar, ...],
) -> tuple[PartitionScalar, ...]:
    if isinstance(val, tuple):
        if not val:
            raise ValueError("RANGE partition bound tuple cannot be empty")
        return val
    return (val,)


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionBounds:
    """Typed partition bound specification compiled to PostgreSQL `FOR VALUES` / `DEFAULT`."""

    MINVALUE: ClassVar[_BoundLimit] = _MINVALUE
    MAXVALUE: ClassVar[_BoundLimit] = _MAXVALUE

    strategy: PartitionBoundStrategy
    lower: tuple[PartitionScalar, ...] = ()
    upper: tuple[PartitionScalar, ...] = ()
    values: tuple[PartitionScalar, ...] = ()
    modulus: int | None = None
    remainder: int | None = None
    allow_naive: bool = False

    @classmethod
    def range(
        cls,
        lower: PartitionScalar | tuple[PartitionScalar, ...],
        upper: PartitionScalar | tuple[PartitionScalar, ...],
        *,
        allow_naive: bool = False,
    ) -> PartitionBounds:
        """Build `FOR VALUES FROM (lower) TO (upper)` bounds (supports multi-column tuples)."""
        lo, hi = _as_bound_tuple(lower), _as_bound_tuple(upper)
        if len(lo) != len(hi):
            raise ValueError(
                f"RANGE partition lower ({len(lo)}) and upper ({len(hi)}) must have equal arity"
            )
        for v in (*lo, *hi):
            _validate_naive_bound(v, allow_naive=allow_naive)
        return cls(strategy="RANGE", lower=lo, upper=hi, allow_naive=allow_naive)

    @classmethod
    def list(cls, *values: PartitionScalar, allow_naive: bool = False) -> PartitionBounds:
        """Build `FOR VALUES IN (v1, v2, ...)` bounds."""
        if not values:
            raise ValueError("LIST partition bounds require at least one value")
        for v in values:
            _validate_naive_bound(v, allow_naive=allow_naive)
        return cls(strategy="LIST", values=values, allow_naive=allow_naive)

    @classmethod
    def hash(cls, *, modulus: int, remainder: int) -> PartitionBounds:
        """Build `FOR VALUES WITH (MODULUS m, REMAINDER r)` bounds."""
        if modulus < 1:
            raise ValueError(f"HASH partition modulus must be >= 1, got {modulus}")
        if remainder < 0 or remainder >= modulus:
            raise ValueError(
                f"HASH partition remainder must satisfy 0 <= remainder < {modulus}, got {remainder}"
            )
        return cls(strategy="HASH", modulus=modulus, remainder=remainder)

    @classmethod
    def default(cls) -> PartitionBounds:
        """Build a `DEFAULT` catch-all partition bound."""
        return cls(strategy="DEFAULT")

    def to_sql(self, *, expected_strategy: str | None = None) -> tuple[str | None, bool]:
        """Compile to `(for_values_sql, is_default)` and verify parent strategy match."""
        if self.strategy == "DEFAULT":
            return None, True
        if expected_strategy is not None and expected_strategy.upper() != self.strategy:
            raise ValueError(
                f"Partition bounds strategy {self.strategy!r} does not match parent table "
                f"PARTITION BY {expected_strategy.upper()!r}"
            )
        if self.strategy == "RANGE":
            lo = ", ".join(
                _format_bound_value(
                    v, allow_limit=True, allow_null=False, allow_naive=self.allow_naive
                )
                for v in self.lower
            )
            hi = ", ".join(
                _format_bound_value(
                    v, allow_limit=True, allow_null=False, allow_naive=self.allow_naive
                )
                for v in self.upper
            )
            return f"FROM ({lo}) TO ({hi})", False
        if self.strategy == "LIST":
            vals = ", ".join(
                _format_bound_value(
                    v, allow_limit=False, allow_null=True, allow_naive=self.allow_naive
                )
                for v in self.values
            )
            return f"IN ({vals})", False
        return f"WITH (MODULUS {self.modulus}, REMAINDER {self.remainder})", False
