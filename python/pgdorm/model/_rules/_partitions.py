"""Declarative partitioning (`PartitionBy`, `PartitionBounds`, `ExternalPartition`)."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import ClassVar
from uuid import UUID

from pgdorm.enums import PartitionStrategy
from pgdorm.model._expr import (
    ExprBase,
    ExprNode,
    Extension,
    SchemaLintError,
    ValueExpr,
    quote_literal,
    to_ddl_sql,
)
from pgdorm.model._fields import ColBase


class TableConstraint:
    """Base class for declarative constraints returned by `Table.__constraints__()`."""

    __slots__ = ()

    def _dedup_key(self) -> tuple[object, ...] | None:
        return None


class Generated:
    """Typed expression binding returned by `Table.__generated__()`."""

    __slots__ = ("col", "expr", "expr_sql")
    col: ColBase
    expr: ExprNode
    expr_sql: str

    def __init__[T](self, col: ColBase[T], expr: ValueExpr[T]) -> None:
        if not isinstance(col, ColBase):
            raise TypeError(
                f"pg.Generated(col, ...) expects a Col descriptor, got {type(col).__name__}"
            )
        if not isinstance(expr, ExprBase):
            raise TypeError(
                f"pg.Generated(..., expr) expects a Col or Expr, got {type(expr).__name__}"
            )
        self.col = col
        self.expr = expr._as_expr_node()
        self.expr_sql = to_ddl_sql(self.expr)

    def _dedup_key(self) -> tuple[object, ...]:
        return (Generated, self.col.owner, self.col.name, self.expr_sql)


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionBy(TableConstraint):
    """Declarative PostgreSQL `PARTITION BY RANGE|LIST|HASH (...)` specification."""

    strategy: PartitionStrategy
    columns: tuple[str, ...]
    col_refs: tuple[ColBase, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.strategy, PartitionStrategy):
            raise TypeError(
                f"PartitionBy strategy must be PartitionStrategy, "
                f"got {type(self.strategy).__name__}"
            )
        if not self.columns:
            raise SchemaLintError("pg.PartitionBy requires at least one column.")

    @classmethod
    def _from_cols(cls, strategy: PartitionStrategy, cols: tuple[ColBase, ...]) -> PartitionBy:
        if not cols:
            raise SchemaLintError("pg.PartitionBy requires at least one column.")
        for c in cols:
            if not isinstance(c, ColBase):
                raise TypeError(f"pg.PartitionBy requires Col descriptors, got {type(c).__name__}")
        return cls(strategy=strategy, columns=tuple(c.name for c in cols), col_refs=cols)

    @classmethod
    def range(cls, *cols: ColBase) -> PartitionBy:
        return cls._from_cols(PartitionStrategy.RANGE, cols)

    @classmethod
    def list(cls, *cols: ColBase) -> PartitionBy:
        return cls._from_cols(PartitionStrategy.LIST, cols)

    @classmethod
    def hash(cls, *cols: ColBase) -> PartitionBy:
        return cls._from_cols(PartitionStrategy.HASH, cols)

    def _dedup_key(self) -> tuple[object, ...]:
        return (
            PartitionBy,
            self.strategy,
            self.columns,
            tuple((c.owner, c.name) for c in self.col_refs),
        )


class _PartitionBoundSentinel:
    """Sentinel for PostgreSQL `MINVALUE` / `MAXVALUE` range partition bounds."""

    __slots__ = ("sql",)
    sql: str

    def __init__(self, sql: str) -> None:
        self.sql = sql

    def __repr__(self) -> str:
        return f"PartitionBounds.{self.sql}"


_MINVALUE = _PartitionBoundSentinel("MINVALUE")
_MAXVALUE = _PartitionBoundSentinel("MAXVALUE")


def _format_scalar_bound_val(val: object, *, allow_naive: bool) -> str | None:
    if isinstance(val, datetime):
        if val.tzinfo is None and not allow_naive:
            raise ValueError(
                "PartitionBounds requires timezone-aware datetime values "
                "(pass allow_naive=True for TIMESTAMP WITHOUT TIME ZONE)."
            )
        return quote_literal(val.isoformat())
    if isinstance(val, date):
        return quote_literal(val.isoformat())
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, (int, Decimal)):
        return str(val)
    if isinstance(val, str):
        return quote_literal(val)
    return None


def _format_bound_val(val: object, *, allow_naive: bool, in_list: bool = False) -> str:
    if val is None:
        return "NULL"
    if isinstance(val, _PartitionBoundSentinel):
        if in_list:
            raise ValueError(f"{val!r} is only valid in RANGE partition bounds.")
        return val.sql
    if isinstance(val, Enum):
        return _format_bound_val(val.value, allow_naive=allow_naive, in_list=in_list)
    if isinstance(val, UUID):
        return quote_literal(str(val))
    if (scalar := _format_scalar_bound_val(val, allow_naive=allow_naive)) is not None:
        return scalar
    raise TypeError(f"Unsupported partition bound literal: {val!r}")


def _format_range_item(item: object, *, allow_naive: bool) -> str:
    if item is None:
        raise ValueError(
            "NULL / None is only valid in LIST partition bounds; "
            "use PartitionBounds.MINVALUE or PartitionBounds.MAXVALUE."
        )
    return _format_bound_val(item, allow_naive=allow_naive)


def _format_range_bound(val: object, *, allow_naive: bool) -> str:
    if isinstance(val, tuple):
        if not val:
            raise ValueError("Composite PartitionBounds.range() tuple cannot be empty.")
        return ", ".join(_format_range_item(item, allow_naive=allow_naive) for item in val)
    return _format_range_item(val, allow_naive=allow_naive)


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionBounds:
    """Typed PostgreSQL `FOR VALUES ...` / `DEFAULT` partition boundary descriptor."""

    MINVALUE: ClassVar[_PartitionBoundSentinel] = _MINVALUE
    MAXVALUE: ClassVar[_PartitionBoundSentinel] = _MAXVALUE

    kind: str  # "range" | "list" | "hash" | "default"
    values_sql: str | None = None

    @classmethod
    def range(cls, lower: object, upper: object, *, allow_naive: bool = False) -> PartitionBounds:
        if (isinstance(lower, tuple) and not lower) or (isinstance(upper, tuple) and not upper):
            raise ValueError("PartitionBounds.range() composite bound tuple cannot be empty.")
        lo_arity = len(lower) if isinstance(lower, tuple) else 1
        hi_arity = len(upper) if isinstance(upper, tuple) else 1
        if lo_arity != hi_arity:
            raise ValueError(
                f"PartitionBounds.range() lower and upper bounds must have equal arity, "
                f"got {lo_arity} and {hi_arity}."
            )
        lo = _format_range_bound(lower, allow_naive=allow_naive)
        hi = _format_range_bound(upper, allow_naive=allow_naive)
        return cls(kind="range", values_sql=f"FROM ({lo}) TO ({hi})")

    @classmethod
    def list(cls, *values: object, allow_naive: bool = False) -> PartitionBounds:
        if not values:
            raise ValueError("PartitionBounds.list() requires at least one value.")
        formatted = ", ".join(
            _format_bound_val(v, allow_naive=allow_naive, in_list=True) for v in values
        )
        return cls(kind="list", values_sql=f"IN ({formatted})")

    @classmethod
    def hash(cls, *, modulus: int, remainder: int) -> PartitionBounds:
        if modulus < 1:
            raise ValueError(f"PartitionBounds.hash modulus must be >= 1, got {modulus}")
        if remainder < 0 or remainder >= modulus:
            raise ValueError(
                f"PartitionBounds.hash remainder must satisfy 0 <= remainder < modulus, "
                f"got remainder={remainder} for modulus={modulus}"
            )
        return cls(kind="hash", values_sql=f"WITH (MODULUS {modulus}, REMAINDER {remainder})")

    @classmethod
    def default(cls) -> PartitionBounds:
        return cls(kind="default", values_sql=None)

    def to_sql(
        self, *, expected_strategy: PartitionStrategy | str | None = None
    ) -> tuple[str | None, bool]:
        if expected_strategy is not None and self.kind != "default":
            exp = (
                expected_strategy.value.lower()
                if isinstance(expected_strategy, PartitionStrategy)
                else str(expected_strategy).lower()
            )
            if self.kind != exp:
                raise ValueError(
                    f"PartitionBounds.{self.kind}(...) does not match parent table partition "
                    f"strategy {exp.upper()}."
                )
        return (self.values_sql, self.kind == "default")


class ExternalPartition(TableConstraint):
    """Declares extension-managed partitioning (e.g. TimescaleDB hypertables)."""

    __slots__ = ("col_refs", "columns", "extension")
    extension: Extension
    columns: tuple[str, ...]
    col_refs: tuple[ColBase | str, ...]

    def __init__(self, extension: Extension, *columns: ColBase | str) -> None:
        if not isinstance(extension, Extension):
            raise TypeError(
                f"pg.ExternalPartition expects a pg.Extension, got {type(extension).__name__}"
            )
        if not columns:
            raise SchemaLintError("pg.ExternalPartition requires at least one column.")
        names: list[str] = []
        for c in columns:
            if isinstance(c, ColBase):
                names.append(c.name)
            elif isinstance(c, str) and c.strip():
                names.append(c.strip())
            else:
                raise TypeError(
                    "pg.ExternalPartition columns must be Col descriptors or non-empty str."
                )
        self.extension = extension
        self.columns = tuple(names)
        self.col_refs = columns

    def _dedup_key(self) -> tuple[object, ...]:
        return (ExternalPartition, self.extension, self.columns)
