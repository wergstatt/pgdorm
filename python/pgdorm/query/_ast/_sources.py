"""Core query protocols and tabular sources (UnnestSource, FuncSource, LateralSource, CTEs)."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Self
from uuid import UUID

from pgdorm._compat import frozendict
from pgdorm.model import (
    AliasedExpr,
    ColBase,
    ColNode,
    ExprBase,
    NamedExpr,
    PgType,
    QueryBuildError,
    Table,
    TableAlias,
    TableMeta,
    TypeTable,
    TypeTableAlias,
    TypeTableMeta,
    resolve_pg_type,
)
from pgdorm.query._clauses import CycleClause, SearchClause

type AnyTableLike = type[Table | TypeTable] | TableAlias | TypeTableAlias


class Executable[T]:
    """Base marker for all compilable/executable statements (reads and writes)."""

    __slots__ = ()

    def pipe(self, fn: Callable[..., Self], *args: object, **kwargs: object) -> Self:
        return fn(self, *args, **kwargs)

    def apply_if[V](self, value: V | None, fn: Callable[[Self, V], Self]) -> Self:
        if value is None:
            return self
        return fn(self, value)

    def fold[U](self, items: Iterable[U], fn: Callable[[Self, U], Self]) -> Self:
        acc = self
        for item in items:
            acc = fn(acc, item)
        return acc

    def __getattr__(self, name: str) -> object:
        if name == "compile":
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute 'compile'. "
                "Did you mean 'pg.compile(stmt)'?"
            )
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")


class ReadQuery[T](Executable[T]):
    """Base marker for read-only queries allowed on `ReadPool` / `ReadTransaction`."""

    __slots__ = ()


type KeyedSeed = Executable[object] | None
type KeyedStepInput[T] = (
    Executable[object]
    | Sequence[Executable[object]]
    | Callable[[type[T]], Executable[object] | Sequence[Executable[object]]]
)


def is_concrete_table(obj: object) -> bool:
    """Return True if `obj` is a concrete `Table`/`TypeTable` class or alias (not base/abstract)."""
    if isinstance(obj, (TableAlias, TypeTableAlias)):
        return True
    if isinstance(obj, TableMeta):
        return obj is not Table and not getattr(obj, "__pg_abstract__", False)
    if isinstance(obj, TypeTableMeta):
        return obj is not TypeTable
    return False


def unwrap_table_cls(obj: object) -> type[Table | TypeTable]:
    """Return the underlying `Table`/`TypeTable` class for a table class or alias."""
    if isinstance(obj, (TableAlias, TypeTableAlias)):
        return obj.__pg_table_cls__  # ty: ignore[invalid-explicit-return]
    if isinstance(obj, (TableMeta, TypeTableMeta)):
        return obj  # ty: ignore[invalid-explicit-return]
    raise TypeError(f"Expected a Table or TypeTable, got {type(obj).__name__}")


def source_alias_name(obj: object) -> str:
    """Return the SQL alias / qualifier name of a table, alias, CTE, unnest, lateral, or func."""
    if isinstance(obj, (TableAlias, TypeTableAlias)):
        return obj.__pg_alias__
    if isinstance(obj, (TableMeta, TypeTableMeta)):
        return str(getattr(obj, "__pg_table__", obj.__name__.lower()))
    if isinstance(obj, (Cte, WriteCte, RecursiveCte, CteRef)):
        return obj.name
    if isinstance(obj, (UnnestSource, LateralSource, FuncSource)):
        return obj.alias_name
    raise TypeError(f"Unsupported FROM/JOIN source: {type(obj).__name__}")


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

    @property
    def column_types(self) -> frozendict[str, str]:
        return self.col_types

    def as_(self, alias: str) -> UnnestSource:
        if not isinstance(alias, str) or not alias.strip():
            raise QueryBuildError("UnnestSource.as_() requires a non-empty alias")
        return UnnestSource(
            columns=self.columns,
            col_types=self.col_types,
            alias_name=alias.strip(),
            with_ordinality=self.with_ordinality,
        )

    def col[T](self, name: str, py_type: type[T] | object = object) -> NamedExpr[T]:
        if name == "ord" and self.with_ordinality:
            return NamedExpr(
                ColNode(table=self.alias_name, name="ord", pg_type="int8"),
                name="ord",
                pg_type="int8",
            )
        if name not in self.col_types:
            raise QueryBuildError(f"Unknown column {name!r} on UnnestSource '{self.alias_name}'")
        pg_t = self.col_types[name]
        if py_type is not object:
            resolved = resolve_pg_type(py_type)
            pg_t = resolved.pg_type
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
    """Create a typed `unnest(...) WITH ORDINALITY` source from parallel column arrays."""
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


@dataclass(frozen=True, kw_only=True, slots=True)
class FuncSource:
    """Typed set-returning function FROM source (`FROM func(...) AS alias`)."""

    func_expr: ExprBase
    alias_name: str
    column_defs: tuple[tuple[str, str], ...] = ()
    with_ordinality: bool = False

    def col[T](self, name: str, py_type: type[T] | object = object) -> NamedExpr[T]:
        pg_t = "text"
        for cname, ctype in self.column_defs:
            if cname == name:
                pg_t = ctype
                break
        else:
            if name == "ord" and self.with_ordinality:
                pg_t = "int8"
            elif py_type is not object:
                pg_t = resolve_pg_type(py_type).pg_type
        return NamedExpr(
            ColNode(table=self.alias_name, name=name, pg_type=pg_t),
            name=name,
            pg_type=pg_t,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class LateralSource:
    """Typed `LATERAL (SELECT ...) AS alias` subquery source."""

    query: ReadQuery[object]
    alias_name: str
    _projected_cols: frozendict[str, str] = frozendict()

    def __getitem__[T](self, col: ColBase | AliasedExpr[T] | NamedExpr[T] | str) -> NamedExpr[T]:
        col_name, col_pg_type = _extract_cte_lookup_key(col, owner=f"LATERAL '{self.alias_name}'")
        resolved = self._projected_cols.get(col_name, col_pg_type or "text")
        return NamedExpr(
            ColNode(table=self.alias_name, name=col_name, pg_type=resolved),
            name=col_name,
            pg_type=resolved,
        )

    def col[T](self, name: str, py_type: type[T] | object = object) -> NamedExpr[T]:
        if not isinstance(name, str) or not name.strip():
            raise QueryBuildError("lateral.col() requires a non-empty column name")
        pg_t = self._projected_cols.get(name)
        if pg_t is None:
            pg_t = resolve_pg_type(py_type).pg_type if py_type is not object else "text"
        return NamedExpr(
            ColNode(table=self.alias_name, name=name, pg_type=pg_t),
            name=name,
            pg_type=pg_t,
        )


def _extract_cte_lookup_key(col: object, *, owner: str) -> tuple[str, str | None]:
    if isinstance(col, ColBase):
        return col.name, col.pg_type
    if isinstance(col, AliasedExpr):
        return col.name, getattr(col, "_pg_type", None)
    if isinstance(col, NamedExpr):
        return col.name, getattr(col, "_pg_type", None)
    raise QueryBuildError(
        f"{owner}[...] expects a Col or aliased Expr, got {type(col).__name__}; "
        "use .col('name', py_type) for untyped access"
    )


def _check_cte_col_compat(
    cte_name: str,
    projected: Mapping[str, str],
    col_name: str,
    expected_pg_type: str | None,
) -> str:
    if projected and col_name not in projected:
        raise QueryBuildError(f"Column {col_name!r} is not projected by CTE '{cte_name}'")
    actual_pg = projected.get(col_name, expected_pg_type or "text")
    if expected_pg_type and col_name in projected:
        actual_norm = PgType.parse(actual_pg).canonical
        exp_norm = PgType.parse(expected_pg_type).canonical
        if not _pg_types_compatible(actual_norm, exp_norm):
            raise QueryBuildError(
                f"CTE '{cte_name}' column {col_name!r} has type {actual_pg!r}, "
                f"incompatible with key type {expected_pg_type!r}"
            )
    return actual_pg


def _pg_types_compatible(a: str, b: str) -> bool:
    if a == b:
        return True
    if a.endswith("[]") and b.endswith("[]"):
        return _pg_types_compatible(a[:-2], b[:-2])
    int_family = {"smallint", "integer", "bigint", "int2", "int4", "int8"}
    if a in int_family and b in int_family:
        return True
    num_family = {"real", "double precision", "float4", "float8", "numeric"}
    a_num = a in num_family or a.startswith("numeric(")
    b_num = b in num_family or b.startswith("numeric(")
    if a_num and b_num:
        return True
    str_family = {"text", "varchar", "character varying", "name"}
    a_str = a in str_family or a.startswith(("varchar(", "character varying("))
    b_str = b in str_family or b.startswith(("varchar(", "character varying("))
    return a_str and b_str


class _CteLookupMixin:
    __slots__ = ()
    name: str
    _projected_cols: frozendict[str, str]

    def __getitem__[T](self, col: ColBase | AliasedExpr[T] | NamedExpr[T] | str) -> NamedExpr[T]:
        col_name, exp_pg = _extract_cte_lookup_key(col, owner=f"CTE '{self.name}'")
        actual = _check_cte_col_compat(self.name, self._projected_cols, col_name, exp_pg)
        return NamedExpr(
            ColNode(table=self.name, name=col_name, pg_type=actual),
            name=col_name,
            pg_type=actual,
        )

    def col[T](self, name: str, py_type: type[T] | object = object) -> NamedExpr[T]:
        if not isinstance(name, str) or not name.strip():
            raise QueryBuildError(f"CTE '{self.name}'.col() requires a non-empty column name")
        col_name = name.strip()
        if self._projected_cols and col_name not in self._projected_cols:
            raise QueryBuildError(f"CTE '{self.name}' does not project column {col_name!r}")
        pg_t = self._projected_cols.get(col_name)
        if pg_t is None:
            pg_t = resolve_pg_type(py_type).pg_type if py_type is not object else "text"
        return NamedExpr(
            ColNode(table=self.name, name=col_name, pg_type=pg_t),
            name=col_name,
            pg_type=pg_t,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CteRef(_CteLookupMixin):
    """Self-reference handle passed to `recursive_cte` step builders."""

    name: str
    _projected_cols: frozendict[str, str] = frozendict()


@dataclass(frozen=True, kw_only=True, slots=True)
class Cte(_CteLookupMixin):
    """Non-recursive read CTE (`WITH name AS (SELECT ...)`)."""

    name: str
    query: ReadQuery[object]
    columns: tuple[str, ...] = ()
    materialized: bool | None = None
    _projected_cols: frozendict[str, str] = frozendict()

    @property
    def search_col(self) -> NamedExpr[object]:
        raise QueryBuildError(f"CTE '{self.name}' has no SEARCH clause")

    @property
    def cycle_flag(self) -> NamedExpr[bool]:
        raise QueryBuildError(f"CTE '{self.name}' has no CYCLE clause")

    @property
    def cycle_path(self) -> NamedExpr[list[object]]:
        raise QueryBuildError(f"CTE '{self.name}' has no CYCLE clause")


@dataclass(frozen=True, kw_only=True, slots=True)
class WriteCte(_CteLookupMixin):
    """Writable data-modifying CTE (`WITH name AS (INSERT|UPDATE|DELETE|MERGE RETURNING ...)`)."""

    name: str
    query: Executable[object]
    columns: tuple[str, ...] = ()
    _projected_cols: frozendict[str, str] = frozendict()


@dataclass(frozen=True, kw_only=True, slots=True)
class RecursiveCte(_CteLookupMixin):
    """Recursive CTE (`WITH RECURSIVE name AS (base UNION [ALL] step) [SEARCH ...] [CYCLE ...]`)."""

    name: str
    base: ReadQuery[object]
    step: ReadQuery[object]
    columns: tuple[str, ...] = ()
    union_all: bool = True
    search: SearchClause | None = None
    cycle: CycleClause | None = None
    _projected_cols: frozendict[str, str] = frozendict()

    @property
    def recursive(self) -> bool:
        return True

    @property
    def cycle_flag(self) -> NamedExpr[bool]:
        if self.cycle is None:
            raise QueryBuildError(f"RecursiveCte '{self.name}' has no CYCLE clause")
        return NamedExpr(
            ColNode(table=self.name, name=self.cycle.set_col, pg_type="bool"),
            name=self.cycle.set_col,
            pg_type="bool",
        )

    @property
    def cycle_path(self) -> NamedExpr[list[object]]:
        if self.cycle is None:
            raise QueryBuildError(f"RecursiveCte '{self.name}' has no CYCLE clause")
        return NamedExpr(
            ColNode(table=self.name, name=self.cycle.using_col, pg_type="text[]"),
            name=self.cycle.using_col,
            pg_type="text[]",
        )

    @property
    def search_col(self) -> NamedExpr[object]:
        if self.search is None:
            raise QueryBuildError(f"RecursiveCte '{self.name}' has no SEARCH clause")
        return NamedExpr(
            ColNode(table=self.name, name=self.search.set_col, pg_type="text"),
            name=self.search.set_col,
            pg_type="text",
        )

    search_seq = search_col


type AnyCte = Cte | WriteCte | RecursiveCte | CteRef
