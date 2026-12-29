"""Typed `UnnestSource` and `unnest(...)` table-valued function source."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import GenericAlias
from typing import Annotated, get_origin, overload
from uuid import UUID

from pgdorm._compat import frozendict
from pgdorm.model import (
    AliasedExpr,
    ColBase,
    ColNode,
    NamedExpr,
    PgType,
    QueryBuildError,
    TypeDecorator,
    resolve_pg_type,
)

type UnnestTypeSpec = ColBase | type[object] | PgType | str | object
type UnnestColInput = Sequence[object] | tuple[UnnestTypeSpec, Sequence[object]]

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


def _infer_unnest_elem_pg_type(col_name: str, values: Sequence[object]) -> str:
    for item in values:
        if item is None:
            continue
        if isinstance(item, datetime):
            return "timestamptz" if item.tzinfo is not None else "timestamp"
        for py_cls, pg_name in _UNNEST_TYPE_MAP:
            if isinstance(item, py_cls):
                return pg_name
        return "text"
    raise QueryBuildError(
        f"unnest() column {col_name!r} has no non-None values to infer a PostgreSQL type; "
        f"pass (Table.col, values) or types={{{col_name!r}: Table.col | py_type}}"
    )


def _is_type_spec_in_pair(obj: object) -> bool:
    return isinstance(obj, (ColBase, type, PgType, GenericAlias)) or get_origin(obj) is Annotated


def _is_typed_unnest_pair(raw: object) -> bool:
    return (
        isinstance(raw, tuple)
        and len(raw) == 2
        and _is_type_spec_in_pair(raw[0])
        and isinstance(raw[1], Sequence)
        and not isinstance(raw[1], (str, bytes))
    )


def _resolve_unnest_type_spec(
    col_name: str, spec: object
) -> tuple[str, ColBase | None, TypeDecorator[object, object] | None]:
    if isinstance(spec, ColBase):
        return spec.pg_type, spec, spec.type_decorator
    if isinstance(spec, PgType):
        return spec.canonical, None, None
    if isinstance(spec, str):
        clean = spec.strip()
        if not clean:
            raise QueryBuildError(f"unnest() type for column {col_name!r} cannot be empty")
        PgType.parse(clean)
        return clean, None, None
    resolved = resolve_pg_type(spec)
    return resolved.pg_type, None, resolved.type_decorator


def _parse_unnest_column(
    col_name: str,
    raw: object,
    explicit_spec: object | None,
) -> tuple[tuple[object, ...], str, ColBase | None, TypeDecorator[object, object] | None]:
    if _is_typed_unnest_pair(raw):
        assert isinstance(raw, tuple)
        if explicit_spec is not None:
            raise QueryBuildError(
                f"unnest() column {col_name!r} specifies a type in both value and types="
            )
        pg_t, src_col, dec = _resolve_unnest_type_spec(col_name, raw[0])
        return tuple(raw[1]), pg_t, src_col, dec
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise QueryBuildError(f"unnest() column {col_name!r} expects a sequence")
    vals = tuple(raw)
    if explicit_spec is not None:
        pg_t, src_col, dec = _resolve_unnest_type_spec(col_name, explicit_spec)
        return vals, pg_t, src_col, dec
    return vals, _infer_unnest_elem_pg_type(col_name, vals), None, None


@dataclass(frozen=True, kw_only=True, slots=True)
class UnnestSource:
    """Typed `unnest($1, ...) WITH ORDINALITY AS alias(col1, ..., ord)` table source."""

    columns: frozendict[str, tuple[object, ...]]
    col_types: frozendict[str, str]
    alias_name: str = "u"
    with_ordinality: bool = True
    column_types: tuple[PgType, ...] = ()
    column_arrays: tuple[tuple[object, ...], ...] = ()
    _source_cols: frozendict[str, ColBase] = frozendict()
    _col_decorators: frozendict[str, TypeDecorator[object, object]] = frozendict()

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

    def _unknown_col_error(self, name: str) -> QueryBuildError:
        valid = [*self.col_types.keys(), *(["ord"] if self.with_ordinality else [])]
        return QueryBuildError(
            f"Unknown column {name!r} on UnnestSource '{self.alias_name}'; "
            f"valid columns: {', '.join(valid)}"
        )

    def __getitem__[T](self, col: ColBase[T] | AliasedExpr[T] | NamedExpr[T]) -> NamedExpr[T]:
        if isinstance(col, (ColBase, AliasedExpr, NamedExpr)):
            col_name = col.name
        else:
            raise QueryBuildError(
                f"UnnestSource '{self.alias_name}'[...] expects a Col or aliased Expr, "
                f"got {type(col).__name__}"
            )
        if col_name == "ord" and self.with_ordinality:
            return NamedExpr(
                ColNode(table=self.alias_name, name="ord", pg_type="int8"),
                name="ord",
                pg_type="int8",
            )
        if col_name not in self.col_types:
            raise self._unknown_col_error(col_name)
        pg_t = self.col_types[col_name]
        src_col = self._source_cols.get(col_name)
        if src_col is None and isinstance(col, ColBase):
            src_col = col
        return NamedExpr(
            ColNode(table=self.alias_name, name=col_name, pg_type=pg_t),
            name=col_name,
            pg_type=pg_t,
            source_col=src_col,
        )

    @overload
    def col[T](self, name: str, py_type: type[T] | ColBase[T]) -> NamedExpr[T]: ...

    @overload
    def col(self, name: str, py_type: None = None) -> NamedExpr[object]: ...

    def col[T](self, name: str, py_type: type[T] | ColBase[T] | None = None) -> NamedExpr[T]:
        if name == "ord" and self.with_ordinality:
            return NamedExpr(
                ColNode(table=self.alias_name, name="ord", pg_type="int8"),
                name="ord",
                pg_type="int8",
            )
        if name not in self.col_types:
            raise self._unknown_col_error(name)
        pg_t = self.col_types[name]
        src_col = self._source_cols.get(name)
        if isinstance(py_type, ColBase):
            if src_col is None:
                src_col = py_type
        elif py_type is not None:
            pg_t = resolve_pg_type(py_type).pg_type
        return NamedExpr(
            ColNode(table=self.alias_name, name=name, pg_type=pg_t),
            name=name,
            pg_type=pg_t,
            source_col=src_col,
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
            src_cols = object.__getattribute__(self, "_source_cols")
            pg_t = col_types[name]
            return NamedExpr(
                ColNode(table=alias_name, name=name, pg_type=pg_t),
                name=name,
                pg_type=pg_t,
                source_col=src_cols.get(name),
            )
        raise AttributeError(name)


def unnest(
    *,
    with_ordinality: bool = True,
    types: Mapping[str, UnnestTypeSpec] | None = None,
    **columns: UnnestColInput,
) -> UnnestSource:
    """Create a typed `unnest(...) WITH ORDINALITY` source from parallel column arrays.

    Each column may be a plain sequence (type inferred from the first non-`None` value),
    a `(Table.col | py_type | PgType, sequence)` pair, or typed via `types={col: ...}`.
    Empty or all-`None` columns require an explicit type specification.

    When `with_ordinality=True` (the default), a 1-based `int8` position column named `ord`
    is included in default projections and accessible via `.ord` or `.col("ord")`.
    """
    if not columns:
        raise QueryBuildError("unnest() requires at least one column")
    type_map = dict(types) if types is not None else {}
    unknown_type_keys = [k for k in type_map if k not in columns]
    if unknown_type_keys:
        raise QueryBuildError(
            f"unnest() types= contains unknown column(s): {', '.join(unknown_type_keys)}"
        )
    expected_len: int | None = None
    norm_cols: dict[str, tuple[object, ...]] = {}
    col_types: dict[str, str] = {}
    src_cols: dict[str, ColBase] = {}
    col_decs: dict[str, TypeDecorator[object, object]] = {}
    for col_name, raw in columns.items():
        vals, pg_t, src_col, dec = _parse_unnest_column(col_name, raw, type_map.get(col_name))
        if expected_len is None:
            expected_len = len(vals)
        elif len(vals) != expected_len:
            raise QueryBuildError(
                f"unnest() column {col_name!r} has length {len(vals)}, expected {expected_len}"
            )
        norm_cols[col_name] = vals
        col_types[col_name] = pg_t
        if src_col is not None:
            src_cols[col_name] = src_col
        if dec is not None:
            col_decs[col_name] = dec
    return UnnestSource(
        columns=frozendict(norm_cols),
        col_types=frozendict(col_types),
        with_ordinality=with_ordinality,
        _source_cols=frozendict(src_cols),
        _col_decorators=frozendict(col_decs),
    )
