import dataclasses
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Literal, Never, Self, cast, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import OnCommit, PoolMode, RowLockMode, RowLockWait, _require_enum
from pgdorm.model import (
    AnyTable,
    BoolPredicate,
    Col,
    ColBase,
    Expr,
    ExprBase,
    NamedExpr,
    OrderSpec,
    ParamRefBase,
    PgValue,
    QueryBuildError,
    Table,
    TableRef,
    TypeTable,
    coerce_bool_predicate,
)
from pgdorm.query._into import resolve_field_post, resolve_into, wrap_flat_into_target
from pgdorm.query._joins import (
    CteTarget,
    FromSource,
    FuncSource,
    TableSource,
    UnnestSource,
    normalize_order_spec,
)

type ResultRow = tuple[PgValue, ...]
type QueryRow = Table | TypeTable | ResultRow
type UpdateValue = PgValue | ExprBase | ColBase | ParamRefBase | CurrvalRef
type CteJoinCol = ColBase | ExprBase | str
type CteJoinKey = CteJoinCol | Sequence[CteJoinCol]


class UnsafeDmlError(QueryBuildError):
    """Raised when an UPDATE/DELETE lacks a WHERE clause or targets a read-only / TypeTable."""


def validate_temp_table_for_pool_mode(
    table: type[Table], pool_mode: PoolMode, *, context: str, kind: str = "staging"
) -> None:
    """Validate that `table` is a `pg_temp` table safe to use with `pool_mode`."""
    _require_enum(pool_mode, PoolMode, param="pool_mode")
    if table.__pg_temp_mode__ is None:
        raise QueryBuildError(
            f"{table.__name__} must be declared with `temp=True` to use {context}"
        )
    if pool_mode is PoolMode.TRANSACTION and table.__pg_temp_mode__ is OnCommit.DELETE_ROWS:
        raise QueryBuildError(
            f"{table.__name__} uses `on_commit=OnCommit.DELETE_ROWS`, which is incompatible with "
            "pool_mode=PoolMode.TRANSACTION (PgBouncer can swap backend connections between "
            f"transactions). Declare the {kind} table with `on_commit=OnCommit.DROP` instead."
        )


def ensure_writable(table: type[Table], op: str) -> None:
    if getattr(table, "__pg_is_type_table__", False):
        raise UnsafeDmlError(f"Cannot {op} read-only TypeTable {table.__name__!r}.")
    if table.__pg_read_only__:
        raise UnsafeDmlError(f"Cannot {op} read_only=True table {table.__name__!r}")


class Executable[RetT]:
    """Covariant base for any compilable pgdorm statement yielding rows of type `RetT`."""

    __slots__ = ()

    def _row_type(self) -> RetT:
        raise NotImplementedError  # pragma: no cover

    def pipe[R](self, fn: Callable[[Self], R]) -> R:
        return fn(self)

    def apply_if[V, R](self, val: V | None, fn: Callable[[Self, V], R]) -> Self | R:
        return self if val is None else fn(self, val)

    def when[R](self, cond: bool, fn: Callable[[Self], R]) -> Self | R:
        return fn(self) if cond else self

    def fold[V](self, items: Iterable[V], fn: Callable[[Self, V], Self]) -> Self:
        acc = self
        for item in items:
            acc = fn(acc, item)
        return acc

    def __getattr__(self, name: Never) -> Never:
        attr: str = name
        if attr == "compile":
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute 'compile'. "
                "Did you mean 'pg.compile(stmt)'?"
            )
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {attr!r}")


class ReadQuery[RetT](Executable[RetT]):
    """Covariant base for read-only queries allowed on `ReadPool` and `ReadTransaction`."""

    __slots__ = ()


def _parse_timeout_ms(timeout: float | timedelta) -> int:
    secs = timeout.total_seconds() if isinstance(timeout, timedelta) else float(timeout)
    if not math.isfinite(secs) or secs <= 0:
        raise ValueError(f"statement timeout must be a positive finite duration, got {timeout!r}")
    return max(1, round(secs * 1000))


@dataclass(frozen=True, kw_only=True, slots=True)
class _TimeoutMixin:
    _timeout_ms: int | None = None

    def timeout(self, duration: float | timedelta) -> Self:
        """Apply a per-statement PostgreSQL `statement_timeout` fused at 0 extra RTT."""
        return replace(self, _timeout_ms=_parse_timeout_ms(duration))


def _require_unfiltered_reason(reason: str) -> str:
    if not reason.strip():
        raise QueryBuildError("unfiltered requires a non-empty reason")
    return reason


def _require_unprobeable_reason(reason: str) -> str:
    if not isinstance(reason, str) or not (trimmed := reason.strip()):
        raise QueryBuildError("allow_unprobeable requires a non-empty reason")
    return trimmed


@dataclass(frozen=True, kw_only=True, slots=True)
class _TaggableMixin(_TimeoutMixin):
    _tag: str | None = None
    _allow_unprobeable_reason: str | None = None

    def tag(self, op_name: str) -> Self:
        return replace(self, _tag=op_name)

    def allow_unprobeable(self, *, reason: str) -> Self:
        """Explicitly acknowledge that this statement uses the Non-Verifiable SQL coverage arm."""
        return replace(self, _allow_unprobeable_reason=_require_unprobeable_reason(reason))

    def _copy_tags[Q: _TaggableMixin](self, target: Q) -> Q:
        return replace(
            target,
            _tag=self._tag,
            _timeout_ms=self._timeout_ms,
            _allow_unprobeable_reason=self._allow_unprobeable_reason,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class _OrderLimitMixin(_TaggableMixin):
    _order_by: tuple[OrderSpec, ...] = ()
    _limit: int | None = None

    def order_by(self, *specs: OrderSpec | ColBase | ExprBase) -> Self:
        norm = tuple(normalize_order_spec(s) for s in specs)
        return replace(self, _order_by=(*self._order_by, *norm))

    def limit(self, n: int) -> Self:
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise QueryBuildError(f"limit(n) requires a non-negative integer, got {n!r}")
        return replace(self, _limit=n)

    def _copy_order_limit[Q: _OrderLimitMixin](self, target: Q) -> Q:
        return replace(self._copy_tags(target), _order_by=self._order_by, _limit=self._limit)


def _and_pred(
    cur: Expr[bool] | None, pred: BoolPredicate, *, context: str = "where(...)"
) -> Expr[bool]:
    coerced = coerce_bool_predicate(pred, context=context)
    return coerced if cur is None else (cur & coerced)


def _and_preds(
    cur: Expr[bool] | None,
    predicates: tuple[BoolPredicate | None, ...],
    *,
    context: str = "where(...)",
) -> Expr[bool] | None:
    acc = cur
    for pred in predicates:
        if pred is not None:
            acc = _and_pred(acc, pred, context=context)
    return acc


@dataclass(frozen=True, kw_only=True, slots=True)
class _WhereOrderLimitMixin(_OrderLimitMixin):
    _filter: Expr[bool] | None = None
    _unfiltered_reason: str | None = None

    def where(self, *predicates: BoolPredicate | None) -> Self:
        nxt = _and_preds(self._filter, predicates, context="Select.where(...)")
        return self if nxt is self._filter else replace(self, _filter=nxt)

    def unfiltered(self, *, reason: str) -> Self:
        """Bypass declarative table `default_filter`s (never bypasses STI discriminator scope)."""
        return replace(self, _unfiltered_reason=_require_unfiltered_reason(reason))


def build_tuple_hydration_target(cols: Sequence[ColBase | None]) -> type[object] | None:
    posts = tuple(resolve_field_post(col, None) for col in cols)
    if not any(p is not None for p in posts):
        return None
    return type("_TupleHydrate", (), {"__pg_tuple_post__": posts})


def wrap_into_if_flat(
    into_cls: type[object], col_map: Mapping[str, ColBase | None]
) -> type[object]:
    return wrap_flat_into_target(into_cls, col_map)


def row_model_fields(model: type[object]) -> tuple[str, ...]:
    """Validate a `.into(RowModel)` target and return its ordered field names (ER4)."""
    if issubclass(model, Table):
        raise TypeError(
            f"{model.__name__} is a pg.Table; select it directly with pg.select({model.__name__}) "
            "instead of .into(...)"
        )
    if dataclasses.is_dataclass(model):
        return tuple(f.name for f in dataclasses.fields(model) if f.init)
    if issubclass(model, tuple) and isinstance(nt_fields := getattr(model, "_fields", None), tuple):
        return tuple(str(f) for f in nt_fields)
    if isinstance(model_fields := getattr(model, "model_fields", None), Mapping):
        return tuple(str(k) for k in model_fields)
    raise TypeError(
        f".into(...) requires a @dataclass, NamedTuple, or Pydantic BaseModel, got {model!r}"
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class _ReturningStmtBase(_TaggableMixin):
    _returning: tuple[ReturningRefBase, ...] = ()
    _hydrate_table: bool = False
    _returning_cols: tuple[ColBase | None, ...] = ()

    def _narrow_into(
        self, model: type[object], fields: tuple[str, ...]
    ) -> tuple[Self, type[object]]:
        raise NotImplementedError  # pragma: no cover


@dataclass(frozen=True, kw_only=True, slots=True)
class Returning[RetT](_TimeoutMixin, Executable[RetT]):
    """Terminal DML statement with a `RETURNING` clause yielding rows of type `RetT`."""

    _stmt: _ReturningStmtBase
    _into: type[object] | None = None

    def into[M](self, model: type[M]) -> Returning[M]:
        """Hydrate returned columns by name into a `@dataclass`, `NamedTuple`, or `BaseModel`."""
        fields = row_model_fields(model)
        if self._stmt._hydrate_table:
            narrowed, target = self._stmt._narrow_into(model, fields)
            return Returning(_stmt=narrowed, _timeout_ms=self._timeout_ms, _into=target)
        return Returning(_stmt=self._stmt, _timeout_ms=self._timeout_ms, _into=model)

    def tag(self, op_name: str) -> Returning[RetT]:
        return replace(self, _stmt=self._stmt.tag(op_name))

    def allow_unprobeable(self, *, reason: str) -> Returning[RetT]:
        """Explicitly acknowledge that this statement uses the Non-Verifiable SQL coverage arm."""
        return replace(self, _stmt=self._stmt.allow_unprobeable(reason=reason))


@dataclass(frozen=True, kw_only=True, slots=True)
class _ReturningMixin[T: Table](_ReturningStmtBase):
    _table: type[T]

    def _narrow_into(
        self, model: type[object], fields: tuple[str, ...]
    ) -> tuple[Self, type[object]]:
        projected, _, target = resolve_into(
            model,
            fields,
            TableSource(table=self._table, alias=None),
            (),
            row_model_fields,
        )
        refs = tuple(ReturningRef(kind="col", column=col_name) for _, col_name in projected)
        col_descs: tuple[ColBase | None, ...] = tuple(
            self._table.__pg_columns__.get(col_name) for _, col_name in projected
        )
        return replace(
            self, _returning=refs, _hydrate_table=False, _returning_cols=col_descs
        ), target

    @overload
    def returning(self, target: type[T], /) -> Returning[T]: ...

    @overload
    def returning[T1: PgValue](self, c1: ReturningExpr[T1], /) -> Returning[tuple[T1]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], /
    ) -> Returning[tuple[T1, T2]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue](
        self, c1: ReturningExpr[T1], c2: ReturningExpr[T2], c3: ReturningExpr[T3], /
    ) -> Returning[tuple[T1, T2, T3]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5]]: ...

    @overload
    def returning[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue, T5: PgValue, T6: PgValue](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6]]: ...

    @overload
    def returning[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
    ](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7]]: ...

    @overload
    def returning[
        T1: PgValue,
        T2: PgValue,
        T3: PgValue,
        T4: PgValue,
        T5: PgValue,
        T6: PgValue,
        T7: PgValue,
        T8: PgValue,
    ](
        self,
        c1: ReturningExpr[T1],
        c2: ReturningExpr[T2],
        c3: ReturningExpr[T3],
        c4: ReturningExpr[T4],
        c5: ReturningExpr[T5],
        c6: ReturningExpr[T6],
        c7: ReturningExpr[T7],
        c8: ReturningExpr[T8],
        /,
    ) -> Returning[tuple[T1, T2, T3, T4, T5, T6, T7, T8]]: ...

    @overload
    def returning(
        self, *targets: ColBase | ReturningRefBase | ExprBase
    ) -> Returning[ResultRow]: ...

    def _normalize_returning(
        self, targets: tuple[ReturningTarget, ...]
    ) -> tuple[bool, tuple[ReturningRefBase, ...], tuple[ColBase | None, ...]]:
        return normalize_returning(self._table, targets)

    def returning(self, *targets: ReturningTarget) -> Returning[T | ResultRow]:
        hydrate_table, refs, col_descs = self._normalize_returning(targets)
        return Returning(
            _stmt=replace(
                self,
                _returning=refs,
                _hydrate_table=hydrate_table,
                _returning_cols=col_descs,
            ),
            _timeout_ms=self._timeout_ms,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class _FilterableReturningMixin[T: Table](_ReturningMixin[T]):
    _unfiltered_reason: str | None = None

    def unfiltered(self, *, reason: str) -> Self:
        """Bypass declarative table `default_filter`s (never bypasses STI discriminator scope)."""
        return replace(self, _unfiltered_reason=_require_unfiltered_reason(reason))


@dataclass(frozen=True, kw_only=True, slots=True)
class ReturningRefBase:
    kind: Literal["col", "source_col", "old", "new", "merge_action", "expr"]
    column: str = ""
    table: str | None = None
    expr: RustExpr | None = None
    output_alias: str | None = None
    pg_type: str | None = None


class ReturningRef[T = PgValue](ReturningRefBase):
    __slots__ = ()

    def alias(self, name: str) -> ReturningRef[T]:
        if not isinstance(name, str) or not name.strip():
            raise QueryBuildError("ReturningRef .alias(...) requires a non-empty alias name")
        return replace(self, output_alias=name)


def old[T: PgValue](col: Col[T]) -> ReturningRef[T]:
    return ReturningRef(kind="old", column=col.name)


def new[T: PgValue](col: Col[T]) -> ReturningRef[T]:
    return ReturningRef(kind="new", column=col.name)


def merge_action() -> ReturningRef[str]:
    return ReturningRef(kind="merge_action", column="")


@dataclass(frozen=True, kw_only=True, slots=True)
class CurrvalRef:
    table: TableRef
    column: str

    def _to_rust_value(self) -> RustExpr:
        return RustExpr.currval(self.table.__pg_table__, self.column, self.table.__pg_schema__)


def currval(col: Col[int]) -> int:
    # typing-boundary: CurrvalRef sentinel typed as int for inline Table(fk=pg.currval(...))
    return cast(int, CurrvalRef(table=col.owner, column=col.name))


type ReturningExpr[T: PgValue] = Col[T] | ReturningRef[T] | Expr[T]
type ProjectableExpr[T: PgValue] = Col[T] | Expr[T]
type ReturningTarget = type[Table] | ColBase | ReturningRefBase | ExprBase


def _is_source_col_on(table: type[Table], source_table: AnyTable, col: ColBase) -> bool:
    if table.__pg_columns__.get(col.name) is col:
        return False
    orig = source_table.__pg_columns__.get(col.name)
    return orig is not None and (orig is col or col.owner is orig.owner)


def _normalize_returning_item(
    table: type[Table],
    item: ReturningTarget,
    *,
    source_table: AnyTable | None,
    source_cte_name: str | None,
) -> tuple[ReturningRefBase, ColBase | None]:
    match item:
        case ReturningRefBase():
            desc = (
                table.__pg_columns__.get(item.column)
                if item.kind in ("col", "old", "new")
                else None
            )
            return item, desc
        case ColBase():
            if source_table is not None and _is_source_col_on(table, source_table, item):
                return ReturningRef(kind="source_col", column=item.name, pg_type=item.pg_type), item
            return ReturningRef(kind="col", column=item.name), item
        case ExprBase():
            if (
                source_cte_name is not None
                and item._alias is None
                and item._func is None
                and item._col_ref is not None
                and item._col_ref[0] == source_cte_name
            ):
                return (
                    ReturningRef(kind="source_col", column=item._col_ref[1], pg_type=item._pg_type),
                    None,
                )
            ref = ReturningRef(
                kind="expr", expr=item._rust, output_alias=item._alias, pg_type=item._pg_type
            )
            desc = (
                table.__pg_columns__.get(item._col_ref[1])
                if item._col_ref is not None and item._col_ref[0] == table.__pg_table__
                else None
            )
            return ref, desc
        case _:
            raise TypeError(f"Invalid RETURNING target: {item!r}")


def normalize_returning(
    table: type[Table],
    targets: tuple[ReturningTarget, ...],
    *,
    source_table: AnyTable | None = None,
    source_cte_name: str | None = None,
) -> tuple[bool, tuple[ReturningRefBase, ...], tuple[ColBase | None, ...]]:
    if not targets:
        raise QueryBuildError("returning(...) requires a Table or at least one column/expression")
    if len(targets) == 1 and targets[0] is table:
        cols: list[ReturningRefBase] = [
            ReturningRef(kind="col", column=name) for name in table.__pg_column_order__
        ]
        if table.__pg_optimistic_lock__:
            cols.append(ReturningRef(kind="col", column="xmin"))
        return True, tuple(cols), ()

    refs: list[ReturningRefBase] = []
    col_descs: list[ColBase | None] = []
    for item in targets:
        ref, desc = _normalize_returning_item(
            table, item, source_table=source_table, source_cte_name=source_cte_name
        )
        refs.append(ref)
        col_descs.append(desc)
    return False, tuple(refs), tuple(col_descs)


@dataclass(frozen=True, kw_only=True, slots=True)
class RowLockSpec:
    mode: RowLockMode
    of_tables: tuple[str, ...] = ()
    wait: RowLockWait = RowLockWait.WAIT


@dataclass(frozen=True, kw_only=True, slots=True)
class AllTableCols:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class SelectedCols:
    cols: tuple[tuple[str | None, str], ...]
    pg_types: tuple[str | None, ...] = ()
    col_descs: tuple[ColBase | None, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class SelectedExprs:
    exprs: tuple[tuple[RustExpr, str | None], ...]
    meta: tuple[tuple[str | None, str | None], ...] = ()
    subqueries: tuple[object, ...] = ()
    raw_items: tuple[ColBase | ExprBase, ...] = ()
    col_descs: tuple[ColBase | None, ...] = ()
    col_refs: tuple[tuple[str | None, str] | None, ...] = ()


type Projection = AllTableCols | SelectedCols | SelectedExprs


_PG_TYPE_FAMILY: frozendict[str, str] = frozendict(
    {
        alias: fam
        for fam, names in (
            ("string", "text|varchar|character varying|char|character|bpchar|citext"),
            ("int", "int2|smallint|int4|int|integer|int8|bigint"),
            ("number", "float4|real|float8|double precision|numeric|decimal"),
            (
                "timestamp",
                "timestamp|timestamptz|timestamp without time zone|timestamp with time zone",
            ),
            ("bool", "bool|boolean"),
        )
        for alias in names.split("|")
    }
)


def pg_type_family(pg_type: str) -> str:
    norm = pg_type.strip().lower()
    if norm.startswith("custom:"):
        return norm
    if norm.endswith("[]"):
        return f"{pg_type_family(norm[:-2])}[]"
    base = norm.split("(", 1)[0].strip()
    return _PG_TYPE_FAMILY.get(base, base)


def extract_select_projected_cols(
    source: FromSource, projection: object
) -> list[tuple[str | None, str | None]]:
    if isinstance(projection, AllTableCols):
        if isinstance(source, TableSource):
            tbl = source.table
            cols: list[tuple[str | None, str | None]] = [
                (name, tbl.__pg_columns__[name].pg_type) for name in tbl.__pg_column_order__
            ]
            if tbl.__pg_optimistic_lock__:
                cols.append(("xmin", "xid"))
            return cols
        if isinstance(source, UnnestSource):
            return [
                (name, ty.canonical)
                for name, ty in zip(source.columns, source.column_types, strict=True)
            ]
        if isinstance(source, FuncSource):
            return [(source.alias, source.func_expr._pg_type)]
        return []
    if isinstance(projection, SelectedCols):
        return [
            (name, ty) for (_, name), ty in zip(projection.cols, projection.pg_types, strict=True)
        ]
    assert isinstance(projection, SelectedExprs)
    return list(projection.meta)


def build_projected_cols_map(
    owner_desc: str,
    raw_cols: Sequence[tuple[str | None, str | None]],
    *,
    explicit_columns: Sequence[str] = (),
) -> frozendict[str, str | None]:
    if explicit_columns:
        if raw_cols and len(explicit_columns) != len(raw_cols):
            raise QueryBuildError(
                f"{owner_desc} declares {len(explicit_columns)} explicit column(s) "
                f"but query projects {len(raw_cols)}"
            )
        entries: Sequence[tuple[str | None, str | None]] = [
            (col_name, raw_cols[idx][1] if idx < len(raw_cols) else None)
            for idx, col_name in enumerate(explicit_columns)
        ]
    else:
        entries = raw_cols
    out: dict[str, str | None] = {}
    for col_name, pg_ty in entries:
        if col_name is None:
            continue
        if not col_name.strip():
            raise QueryBuildError(f"{owner_desc} contains an empty/whitespace column name")
        if col_name in out:
            raise QueryBuildError(
                f"{owner_desc} projects duplicate column name {col_name!r}; "
                "add .alias(...) to disambiguate"
            )
        out[col_name] = pg_ty
    return frozendict(out)


def resolve_projected_col_ref[T](
    owner_desc: str,
    qualifier: str,
    projected: frozendict[str, str | None],
    key: Col[T] | NamedExpr[T],
) -> NamedExpr[T]:
    if not isinstance(key, (ColBase, NamedExpr)):
        raise QueryBuildError(
            f"{owner_desc}[...] expects a Col or aliased Expr (.alias(...)), "
            f"got {type(key).__name__}"
        )
    col_name = key.name
    if col_name not in projected:
        raise QueryBuildError(
            f"Column {col_name!r} is not projected by {owner_desc} (available: {sorted(projected)})"
        )
    proj_ty = projected[col_name]
    key_ty = key.pg_type if isinstance(key, ColBase) else key._pg_type
    if (
        proj_ty is not None
        and key_ty is not None
        and pg_type_family(proj_ty) != pg_type_family(key_ty)
    ):
        raise QueryBuildError(
            f"Column {col_name!r} on {owner_desc} has PostgreSQL type {proj_ty!r}, "
            f"which is incompatible with key type {key_ty!r}"
        )
    return NamedExpr(
        RustExpr.column(col_name, qualifier),
        pg_type=proj_ty or key_ty,
        col_ref=(qualifier, col_name),
    )


def _extract_cte_join_col(
    item: CteJoinCol, *, side: str, default_qual: str = ""
) -> tuple[str, str]:
    raw: object = item  # typing-boundary: runtime guard for untyped callers
    match raw:
        case ColBase():
            return raw.qualifier, raw.name
        case ExprBase(_col_ref=(q, name)):
            return q or default_qual, name
        case str() if raw:
            return default_qual, raw
        case _:
            raise TypeError(f"Unsupported {side} join column: {item!r}")


def _to_col_seq(val: CteJoinKey) -> tuple[CteJoinCol, ...]:
    return (val,) if isinstance(val, (ColBase, ExprBase, str)) else tuple(val)


def normalize_cte_join_pairs(
    target: CteTarget,
    left: CteJoinKey | None,
    right: CteJoinKey | None,
    on: Sequence[tuple[CteJoinCol, CteJoinCol]] | None,
) -> tuple[tuple[str, str, str, str], ...]:
    if on is not None:
        if left is not None or right is not None:
            raise QueryBuildError("Select.join_cte(...) accepts (left, right) or on=..., not both")
        if not on:
            raise QueryBuildError("Select.join_cte(..., on=...) requires at least one column pair")
        raw_pairs = tuple(on)
    else:
        if left is None or right is None:
            raise QueryBuildError("Select.join_cte(...) requires (left, right) or on=[...]")
        lseq, rseq = _to_col_seq(left), _to_col_seq(right)
        if not lseq or len(lseq) != len(rseq):
            raise QueryBuildError(
                f"Select.join_cte(...) left/right key lengths must be non-empty and equal "
                f"(got {len(lseq)} and {len(rseq)})"
            )
        raw_pairs = tuple(zip(lseq, rseq, strict=True))
    return tuple(
        (
            *_extract_cte_join_col(l_col, side="left"),
            *_extract_cte_join_col(r_col, side="right", default_qual=target.name),
        )
        for l_col, r_col in raw_pairs
    )
