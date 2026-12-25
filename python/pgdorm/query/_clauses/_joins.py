from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import ClassVar, Protocol, runtime_checkable

from pgdorm._pgdorm import RustExpr, RustPgType
from pgdorm.enums import JoinKind
from pgdorm.model import (
    AnyTable,
    BoolPredicate,
    Col,
    ColBase,
    Expr,
    ExprBase,
    NamedExpr,
    OrderSpec,
    PgValue,
    QueryBuildError,
    coerce_bool_predicate,
    lit,
)


def normalize_order_spec(item: OrderSpec | ColBase | ExprBase) -> OrderSpec:
    match item:
        case OrderSpec():
            return item
        case ColBase() | ExprBase():
            return item.asc()
        case _:
            raise QueryBuildError(
                f"order_by(...) expects OrderSpec, Col, or Expr, got {type(item).__name__}"
            )


def opt_bool_pred(pred: BoolPredicate | None, *, context: str) -> Expr[bool] | None:
    return None if pred is None else coerce_bool_predicate(pred, context=context)


def pairs_expr(pairs: tuple[tuple[str, str, str, str], ...]) -> Expr[bool]:
    exprs = [
        Expr[bool](RustExpr.binary(RustExpr.column(rc, rt), "=", RustExpr.column(lc, lt)))
        for lt, lc, rt, rc in pairs
    ]
    acc = exprs[0]
    for e in exprs[1:]:
        acc = acc & e
    return acc


@dataclass(frozen=True, kw_only=True, slots=True)
class UnnestCompileSpec:
    alias: str
    columns: list[str]
    column_types: list[RustPgType]
    column_arrays: list[list[PgValue]]


@dataclass(frozen=True, kw_only=True, slots=True)
class UnnestSource:
    """Typed inline `unnest($1::T[], ...) WITH ORDINALITY AS <alias>(..., ord)` relation."""

    alias: str = "u"
    columns: tuple[str, ...]
    column_types: tuple[RustPgType, ...]
    column_arrays: tuple[tuple[PgValue, ...], ...]

    def _to_compile_spec(self) -> UnnestCompileSpec:
        return UnnestCompileSpec(
            alias=self.alias,
            columns=list(self.columns),
            column_types=list(self.column_types),
            column_arrays=[list(arr) for arr in self.column_arrays],
        )

    def as_(self, alias: str) -> UnnestSource:
        if not alias.strip():
            raise QueryBuildError("UnnestSource.as_(alias) requires a non-empty alias")
        return replace(self, alias=alias)

    @property
    def ord(self) -> NamedExpr[int]:
        return NamedExpr(
            RustExpr.column("ord", self.alias), pg_type="int8", col_ref=(self.alias, "ord")
        )

    def _named_col[R = PgValue](self, col_name: str) -> NamedExpr[R]:
        pg_type = (
            "int8"
            if col_name == "ord"
            else self.column_types[self.columns.index(col_name)].canonical
        )
        return NamedExpr(
            RustExpr.column(col_name, self.alias),
            pg_type=pg_type,
            col_ref=(self.alias, col_name),
        )

    def col[R: PgValue](self, col_name: str, py_type: type[R]) -> NamedExpr[R]:
        del py_type
        if col_name != "ord" and col_name not in self.columns:
            raise QueryBuildError(
                f"Unknown column {col_name!r} on UnnestSource {self.alias!r}; "
                f"available columns: {(*self.columns, 'ord')}"
            )
        return self._named_col(col_name)

    def __getattr__(self, name: str) -> NamedExpr[PgValue]:
        if name in self.columns:
            return self._named_col(name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")


def _infer_col_type(col_name: str, values: Sequence[PgValue]) -> RustPgType:
    for v in values:
        if v is not None:
            pg_type = lit(v)._pg_type
            if pg_type is None:  # pragma: no cover - lit() always assigns _pg_type
                raise QueryBuildError(
                    f"Cannot infer PostgreSQL type for pg.unnest() column {col_name!r}"
                )
            return RustPgType.parse(pg_type)
    return RustPgType.parse("text")


def unnest(**cols: Sequence[PgValue]) -> UnnestSource:
    if not cols:
        raise QueryBuildError("pg.unnest(...) requires at least one column sequence")
    col_names, col_types, col_arrays = [], [], []
    expected_len: int | None = None
    for name, raw_vals in cols.items():
        if isinstance(raw_vals, (str, bytes, bytearray)) or not isinstance(raw_vals, Sequence):
            raise QueryBuildError(
                f"pg.unnest() column {name!r} expects a sequence of values, "
                f"got {type(raw_vals).__name__}"
            )
        vals = tuple(raw_vals)
        if expected_len is None:
            expected_len = len(vals)
        elif len(vals) != expected_len:
            raise QueryBuildError(
                f"pg.unnest() column {name!r} has length {len(vals)}, expected {expected_len}"
            )
        col_names.append(name)
        col_types.append(_infer_col_type(name, vals))
        col_arrays.append(vals)
    return UnnestSource(
        columns=tuple(col_names), column_types=tuple(col_types), column_arrays=tuple(col_arrays)
    )


@runtime_checkable
class CteTarget(Protocol):
    """Structural protocol satisfied by `Cte` and `CteRef` for pure-ORM CTE queries & joins."""

    __pg_is_cte__: ClassVar[bool]

    @property
    def name(self) -> str: ...

    def __getitem__[T](self, key: Col[T] | NamedExpr[T]) -> NamedExpr[T]: ...

    def col[R: PgValue](self, col_name: str, py_type: type[R]) -> NamedExpr[R]: ...


class JoinLintError(QueryBuildError):
    """Raised on unindexed FKs, violated `require_using=True`, or ambiguous FKs."""


@dataclass(frozen=True, kw_only=True, slots=True)
class TableSource:
    table: AnyTable
    alias: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class CteSource:
    name: str
    target: CteTarget | None = None


@runtime_checkable
class SelectSubquery(Protocol):
    """Structural protocol satisfied by `Select` for typed `LATERAL` subqueries."""

    @property
    def _source(self) -> FromSource: ...

    @property
    def _projection(self) -> object: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class AsofLateralSpec:
    target: TableSource
    predicate: Expr[bool]
    order_col: str
    descending: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class NearestLateralSpec:
    target: TableSource
    le_predicate: Expr[bool]
    gt_predicate: Expr[bool]
    le_dist: RustExpr
    gt_dist: RustExpr
    order_col: str
    k: int


@dataclass(frozen=True, kw_only=True, slots=True)
class LateralSource:
    subquery: SelectSubquery | AsofLateralSpec | NearestLateralSpec
    alias: str


@dataclass(frozen=True, kw_only=True, slots=True)
class FuncSource:
    """Typed `FROM func(...) AS <alias>` set-returning function relation."""

    func_expr: ExprBase
    alias: str = "f"


@dataclass(frozen=True, kw_only=True, slots=True)
class ScalarSource:
    pass


type FromSource = TableSource | CteSource | ScalarSource | UnnestSource | FuncSource

type JoinTarget = TableSource | CteSource | LateralSource | UnnestSource


@dataclass(frozen=True, kw_only=True, slots=True)
class UsingJoin:
    cols: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class OnJoin:
    pairs: tuple[tuple[str, str, str, str], ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class OnExprJoin:
    expr: Expr[bool]


@dataclass(frozen=True, kw_only=True, slots=True)
class CrossJoin:
    pass


type JoinPredicate = UsingJoin | OnJoin | OnExprJoin | CrossJoin


@dataclass(frozen=True, kw_only=True, slots=True)
class JoinSpec:
    kind: JoinKind
    target: JoinTarget
    predicate: JoinPredicate
    lint_warning: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class SemiJoinSpec:
    negated: bool
    target: TableSource
    predicate: Expr[bool]
    lint_warning: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class IncludeSpec:
    """Typed 1:N or M:N nested collection lowered via decorrelated CTE or `CROSS JOIN LATERAL`."""

    name: str
    lat_alias: str
    child: TableSource
    correlation: Expr[bool]
    correlation_pairs: tuple[tuple[str, str, str, str], ...] = ()
    through: TableSource | None = None
    through_join: JoinSpec | None = None
    where: Expr[bool] | None = None
    order_by: tuple[OrderSpec, ...] = ()
    limit: int | None = None
    projected_cols: tuple[str, ...] | None = None
    columnar: bool = False
    lint_warning: str | None = None


_COLUMNAR_SAFE_PG_TYPES: frozenset[str] = frozenset(
    {
        "bool",
        "boolean",
        "int2",
        "smallint",
        "int4",
        "integer",
        "int8",
        "bigint",
        "float4",
        "real",
        "float8",
        "double precision",
        "numeric",
        "text",
        "varchar",
        "character varying",
        "char",
        "bpchar",
        "character",
        "bytea",
        "uuid",
        "date",
        "time",
        "time without time zone",
        "timestamp",
        "timestamp without time zone",
        "timestamptz",
        "timestamp with time zone",
        "interval",
        "json",
        "jsonb",
        "inet",
        "cidr",
        "macaddr",
        "macaddr8",
        "oid",
        "xid",
        "oid8",
        "xid8",
        "pg_lsn",
        "tid",
        "int4range",
        "int8range",
        "numrange",
        "tsrange",
        "tstzrange",
        "daterange",
    }
)
_COLUMNAR_PARAM_BASE_TYPES: frozenset[str] = frozenset(
    {"numeric", "varchar", "character varying", "char", "bpchar", "character"}
)


def is_decorrelatable_include(inc: IncludeSpec) -> bool:
    return inc.limit is None and bool(inc.correlation_pairs)


def is_columnar_safe_pg_type(raw: str) -> bool:
    low = raw.strip().lower()
    if low.endswith("[]") or low.startswith("custom:"):
        return False
    if low in _COLUMNAR_SAFE_PG_TYPES:
        return True
    base = low.split("(", 1)[0].strip()
    return base in _COLUMNAR_PARAM_BASE_TYPES


def is_columnar_include_eligible(inc: IncludeSpec, cols: tuple[str, ...]) -> bool:
    if not is_decorrelatable_include(inc) or not cols:
        return False
    tbl_cols = inc.child.table.__pg_columns__
    return all(c == "xmin" or is_columnar_safe_pg_type(tbl_cols[c].pg_type) for c in cols)
