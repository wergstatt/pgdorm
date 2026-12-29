"""Typed `UnnestSource` and `unnest(...)` table-valued function source."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import overload
from uuid import UUID

from pgdorm._compat import frozendict
from pgdorm.model import ColNode, NamedExpr, PgType, QueryBuildError, resolve_pg_type

_UNNEST_TYPE_MAP: tuple[tuple[type[object], str], ...] = (
    (bool, "bool"),
    (int, "bigint"),
    (float, "float8"),
    (Decimal, "numeric"),
    (str, "text"),
    (bytes, "bytea"),
    (UUID, "uuid"),
    (date, "date"),
    (time, "time"),
    (timedelta, "interval"),
)


def _infer_unnest_elem_pg_type(values: Sequence[object]) -> str:
    for item in values:
        if item is None:
            continue
        if isinstance(item, datetime):
            return "timestamptz" if item.tzinfo is not None else "timestamp"
        for py_cls, pg_name in _UNNEST_TYPE_MAP:
            if isinstance(item, py_cls):
                return pg_name
        return "text"
    return "text"


@dataclass(frozen=True, kw_only=True, slots=True)
class UnnestSource:
    """Typed `unnest($1, ...) WITH ORDINALITY AS alias(col1, ..., ord)` table source."""

    columns: frozendict[str, tuple[object, ...]]
    col_types: frozendict[str, str]
    alias_name: str = "u"
    with_ordinality: bool = True
    column_types: tuple[PgType, ...] = ()
    column_arrays: tuple[tuple[object, ...], ...] = ()

    def __post_init__(self) -> None:
        names = tuple(self.columns.keys())
        if self.column_types and len(self.column_types) == len(names):
            object.__setattr__(
                self,
                "col_types",
                frozendict(zip(names, (pt.canonical for pt in self.column_types), strict=True)),
            )
        elif not self.column_types and names:
            object.__setattr__(
                self,
                "column_types",
                tuple(PgType.parse(self.col_types[n]) for n in names),
            )
        if self.column_arrays and len(self.column_arrays) == len(names):
            object.__setattr__(
                self,
                "columns",
                frozendict(zip(names, (tuple(a) for a in self.column_arrays), strict=True)),
            )
        elif not self.column_arrays and names:
            object.__setattr__(self, "column_arrays", tuple(self.columns[n] for n in names))

    def as_(self, alias: str) -> UnnestSource:
        if not isinstance(alias, str) or not alias.strip():
            raise QueryBuildError("UnnestSource.as_() requires a non-empty alias")
        return replace(self, alias_name=alias.strip())

    @overload
    def col[T](self, name: str, py_type: type[T]) -> NamedExpr[T]: ...

    @overload
    def col(self, name: str, py_type: None = None) -> NamedExpr[object]: ...

    def col[T](self, name: str, py_type: type[T] | None = None) -> NamedExpr[T]:
        if name == "ord" and self.with_ordinality:
            return NamedExpr(
                ColNode(table=self.alias_name, name="ord", pg_type="int8"),
                name="ord",
                pg_type="int8",
            )
        if name not in self.col_types:
            valid = [*self.col_types.keys(), *(["ord"] if self.with_ordinality else [])]
            raise QueryBuildError(
                f"Unknown column {name!r} on UnnestSource '{self.alias_name}'; "
                f"valid columns: {', '.join(valid)}"
            )
        pg_t = self.col_types[name]
        if py_type is not None:
            pg_t = resolve_pg_type(py_type).pg_type
        return NamedExpr(
            ColNode(table=self.alias_name, name=name, pg_type=pg_t),
            name=name,
            pg_type=pg_t,
        )

    def __getattr__(self, name: str) -> NamedExpr[object]:
        if name.startswith("_"):
            raise AttributeError(name)
        if name == "ord" and self.with_ordinality:
            return NamedExpr(
                ColNode(table=self.alias_name, name="ord", pg_type="int8"),
                name="ord",
                pg_type="int8",
            )
        col_types = object.__getattribute__(self, "col_types")
        if name in col_types:
            alias_name = object.__getattribute__(self, "alias_name")
            pg_t = col_types[name]
            return NamedExpr(
                ColNode(table=alias_name, name=name, pg_type=pg_t),
                name=name,
                pg_type=pg_t,
            )
        raise AttributeError(name)


def unnest(
    *,
    with_ordinality: bool = True,
    **columns: Sequence[object],
) -> UnnestSource:
    """Create a typed `unnest(...) WITH ORDINALITY` source from parallel column arrays.

    When `with_ordinality=True` (the default), a 1-based `int8` position column named `ord`
    is included in default projections and accessible via `.ord` or `.col("ord")`.
    """
    if not columns:
        raise QueryBuildError("unnest() requires at least one column")
    expected_len: int | None = None
    norm_cols: dict[str, tuple[object, ...]] = {}
    col_types: dict[str, str] = {}
    for col_name, seq in columns.items():
        if isinstance(seq, (str, bytes)) or not isinstance(seq, Sequence):
            raise QueryBuildError(f"unnest() column {col_name!r} expects a sequence")
        vals = tuple(seq)
        if expected_len is None:
            expected_len = len(vals)
        elif len(vals) != expected_len:
            raise QueryBuildError(
                f"unnest() column {col_name!r} has length {len(vals)}, expected {expected_len}"
            )
        norm_cols[col_name] = vals
        col_types[col_name] = _infer_unnest_elem_pg_type(vals)
    return UnnestSource(
        columns=frozendict(norm_cols),
        col_types=frozendict(col_types),
        with_ordinality=with_ordinality,
    )
