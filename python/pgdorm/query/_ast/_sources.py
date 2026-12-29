"""Core query protocols and tabular sources (UnnestSource, FuncSource, LateralSource, CTEs)."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, is_dataclass, replace
from datetime import timedelta
from typing import (
    Concatenate,
    Generic,
    Never,
    Protocol,
    Self,
    TypeIs,
    TypeVar,
    cast,
    overload,
    runtime_checkable,
)

from pgdorm._compat import disjoint_base, frozendict
from pgdorm.model import (
    AliasedExpr,
    AnyShape,
    ColBase,
    ColNode,
    ExprBase,
    ExprNode,
    NamedExpr,
    OrderSpec,
    PgType,
    QueryBuildError,
    ShapeAlias,
    ShapeInfo,
    ShapeMeta,
    Table,
    TableAlias,
    TableMeta,
    TypeTable,
    TypeTableAlias,
    TypeTableMeta,
    resolve_pg_type,
)
from pgdorm.query._ast._unnest import UnnestSource
from pgdorm.query._clauses import (
    CycleClause,
    GroupByItem,
    SearchClause,
    validate_reason,
    validate_timeout_ms,
)

type AnyTableLike = type[Table | TypeTable] | TableAlias | TypeTableAlias
type SelectSource = AnyTableLike | AnyCte | UnnestSource | FuncSource
type FromSource = SelectSource | LateralSource


_T_co = TypeVar("_T_co", covariant=True)


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class StmtChildren:
    """Direct structural children of an `Executable` statement AST."""

    sources: tuple[object, ...] = ()
    stmts: tuple[Executable[object], ...] = ()
    exprs: tuple[object, ...] = ()


EMPTY_STMT_CHILDREN = StmtChildren()


def iter_expr_nodes(obj: object) -> tuple[ExprNode, ...]:
    """Extract top-level `ExprNode`s from a statement child (`Expr`/`OrderSpec`/`GroupByItem`)."""
    if isinstance(obj, (ExprNode, ExprBase)):
        return (obj.to_expr_node(),)
    if isinstance(obj, OrderSpec):
        return (obj.expr.to_expr_node(),)
    if isinstance(obj, GroupByItem):
        nodes = [e.to_expr_node() for e in obj.exprs]
        for grp in obj.sets:
            nodes.extend(e.to_expr_node() for e in grp)
        return tuple(nodes)
    return ()


@disjoint_base
class Executable(Generic[_T_co]):  # noqa: UP046
    """Base marker for all compilable/executable statements (reads and writes)."""

    __slots__ = ()

    def children(self) -> StmtChildren:
        return EMPTY_STMT_CHILDREN

    @property
    def _covariant_row_type(self) -> _T_co:
        raise NotImplementedError

    @property
    def op_tag(self) -> str | None:
        raise NotImplementedError

    @property
    def timeout_ms(self) -> int | None:
        raise NotImplementedError

    @property
    def unprobeable_ack_reason(self) -> str | None:
        raise NotImplementedError

    def tag(self, op_tag: str) -> Self:
        if not isinstance(op_tag, str) or not op_tag.strip():
            raise QueryBuildError("tag() requires a non-empty operation name")
        return dc_replace(self, op_tag=op_tag.strip())

    def timeout(self, duration: float | timedelta) -> Self:
        return dc_replace(self, timeout_ms=validate_timeout_ms(duration))

    def allow_unprobeable(self, *, reason: str) -> Self:
        return dc_replace(
            self,
            unprobeable_ack_reason=validate_reason(reason, exc_type=QueryBuildError),
        )

    def pipe[R, **P](
        self, fn: Callable[Concatenate[Self, P], R], *args: P.args, **kwargs: P.kwargs
    ) -> R:
        return fn(self, *args, **kwargs)

    def apply_if[V, R](self, value: V | None, fn: Callable[[Self, V], R]) -> Self | R:
        if value is None:
            return self
        return fn(self, value)

    def when[R](self, cond: bool, fn: Callable[[Self], R]) -> Self | R:
        return fn(self) if cond else self

    def fold[U](self, items: Iterable[U], fn: Callable[[Self, U], Self]) -> Self:
        acc = self
        for item in items:
            acc = fn(acc, item)
        return acc

    def __getattr__(self, name: Never) -> Never:
        if name == "compile":
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute 'compile'. "
                "Did you mean 'pg.compile(stmt)'?"
            )
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")


class _SeqScanMixin:
    """Shared `allow_seq_scan(reason=...)` escape hatch for query and DML statements."""

    __slots__ = ()

    def allow_seq_scan(self, *, reason: str) -> Self:
        return dc_replace(
            self,
            allow_seq_scan_reason=validate_reason(reason, exc_type=QueryBuildError),
        )


class ReadQuery(Executable[_T_co], Generic[_T_co]):  # noqa: UP046
    """Base marker for read-only queries allowed on `ReadPool` / `ReadTransaction`."""

    __slots__ = ()


type KeyedSeed = Executable[object] | None
type KeyedStepInput[T] = (
    Executable[object]
    | Sequence[Executable[object]]
    | Callable[[type[T]], Executable[object] | Sequence[Executable[object]]]
)


@runtime_checkable
class SelectLike(Protocol):
    """Structural protocol for `Select` ASTs inspected by sibling `_ast` modules."""

    @property
    def explicit_columns(self) -> tuple[object, ...]: ...
    @property
    def source(self) -> SelectSource | None: ...
    @property
    def joins(self) -> tuple[object, ...]: ...
    @property
    def laterals(self) -> tuple[object, ...]: ...
    @property
    def asof_joins(self) -> tuple[object, ...]: ...
    @property
    def knn_joins(self) -> tuple[object, ...]: ...
    @property
    def group_by_items(self) -> tuple[object, ...]: ...


def as_select_like(obj: object) -> SelectLike | None:
    """Narrow an arbitrary query object to `SelectLike` without intersecting `__getattr__`."""
    return obj if isinstance(obj, SelectLike) else None


def is_concrete_table(obj: object) -> TypeIs[AnyTableLike]:
    """Return True if `obj` is a concrete `Table`/`TypeTable` class or alias (not base/abstract)."""
    if isinstance(obj, (TableAlias, TypeTableAlias)):
        return True
    if isinstance(obj, TableMeta):
        return obj is not Table and not obj.__pg_meta__.abstract
    if isinstance(obj, TypeTableMeta):
        return obj is not TypeTable
    return False


def dc_replace[S](obj: S, /, **changes: object) -> S:
    """Typed `dataclasses.replace` helper for non-dataclass AST mixins."""
    if not is_dataclass(obj) or isinstance(obj, type):
        # coverage-boundary: AST mixins are always dataclass instances
        raise TypeError(  # pragma: no cover
            f"Expected a dataclass instance, got {type(obj).__name__}"
        )
    return replace(obj, **changes)


def retype_replace[R](obj: object, /, **changes: object) -> R:
    """Typed `dataclasses.replace` helper for immutable query row/source re-parameterization."""
    # typing-boundary: dataclass replace() re-parameterizes immutable query generic type
    return cast("R", dc_replace(obj, **changes))


def unwrap_table_cls(obj: object) -> type[Table | TypeTable]:
    """Return the underlying `Table`/`TypeTable` class for a table class or alias."""
    if isinstance(obj, (TableAlias, TypeTableAlias)):
        cls = obj.__pg_table_cls__
        assert issubclass(cls, (Table, TypeTable))
        return cls
    if isinstance(obj, type) and issubclass(obj, (Table, TypeTable)):
        return obj
    raise TypeError(f"Expected a Table or TypeTable, got {type(obj).__name__}")


def source_alias_name(obj: object) -> str:
    """Return the SQL alias or qualifier name of a table, alias, shape, CTE, unnest, or func."""
    if isinstance(obj, (TableAlias, TypeTableAlias)):
        return obj.__pg_alias__
    if isinstance(obj, (TableMeta, TypeTableMeta)):
        return obj.__pg_meta__.table or obj.__name__.lower()
    if isinstance(obj, (ShapeMeta, ShapeAlias)):
        return ShapeInfo.of(obj).name
    if isinstance(obj, (Cte, WriteCte, RecursiveCte, CteRef)):
        return obj.name
    if isinstance(obj, (UnnestSource, LateralSource, FuncSource)):
        return obj.alias_name
    raise TypeError(f"Unsupported FROM/JOIN source: {type(obj).__name__}")


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class FuncSource:
    """Typed set-returning function FROM source (`FROM func(...) AS alias`)."""

    func_expr: ExprBase
    alias_name: str
    column_defs: tuple[tuple[str, str], ...] = ()
    with_ordinality: bool = False
    shape: AnyShape | None = None
    _projected_col_defs: frozendict[str, ColBase] = frozendict()

    @overload
    def col[T](self, name: str, py_type: type[T]) -> NamedExpr[T]: ...

    @overload
    def col(self, name: str, py_type: object = ...) -> NamedExpr[object]: ...

    def col[T](self, name: str, py_type: type[T] | object = object) -> NamedExpr[T]:
        return self._make_col(name, py_type)

    def _resolve_col_pg_type(self, clean: str, py_type: object) -> str:
        for cname, ctype in self.column_defs:
            if cname == clean:
                return ctype
        if clean == "ord" and self.with_ordinality:
            return "int8"
        if self.column_defs:
            valid = [c for c, _ in self.column_defs]
            if self.with_ordinality:
                valid.append("ord")
            raise QueryBuildError(
                f"Unknown column {clean!r} on FuncSource '{self.alias_name}'; "
                f"valid columns: {', '.join(valid)}"
            )
        return resolve_pg_type(py_type).pg_type if py_type is not object else "text"

    def _make_col[T](self, name: str, py_type: type[T] | object = object) -> NamedExpr[T]:
        if not isinstance(name, str) or not name.strip():
            raise QueryBuildError("FuncSelect.col() requires a non-empty column name")
        clean = name.strip()
        pg_t = self._resolve_col_pg_type(clean, py_type)
        return NamedExpr(
            ColNode(table=self.alias_name, name=clean, pg_type=pg_t),
            name=clean,
            pg_type=pg_t,
            source_col=self._projected_col_defs.get(clean),
        )


def _resolve_source_col(
    col_defs: Mapping[str, ColBase], col_name: str, key: object = None
) -> ColBase | None:
    if (found := col_defs.get(col_name)) is not None:
        return found
    if isinstance(key, ColBase):
        return key
    return (
        key._source_col
        if isinstance(key, NamedExpr) and isinstance(key._source_col, ColBase)
        else None
    )


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class LateralSource:
    """Typed `LATERAL (SELECT ...) AS alias` subquery source."""

    query: ReadQuery[object]
    alias_name: str
    shape: AnyShape | None = None
    _projected_cols: frozendict[str, str] = frozendict()
    _projected_col_defs: frozendict[str, ColBase] = frozendict()
    _projected_nulls: frozendict[str, bool | None] = frozendict()

    def __getitem__[T](self, col: ColBase[T] | AliasedExpr[T] | NamedExpr[T]) -> NamedExpr[T]:
        col_name, col_pg_type = _extract_cte_lookup_key(col, owner=f"LATERAL '{self.alias_name}'")
        if self.shape is not None:
            resolved = _check_cte_col_compat(
                self.alias_name, self._projected_cols, col_name, col_pg_type, kind="LATERAL"
            )
        else:
            resolved = self._projected_cols.get(col_name, col_pg_type or "text")
        return NamedExpr(
            ColNode(table=self.alias_name, name=col_name, pg_type=resolved),
            name=col_name,
            pg_type=resolved,
            source_col=_resolve_source_col(self._projected_col_defs, col_name, col),
        )

    @overload
    def col[T](self, name: str, py_type: type[T]) -> NamedExpr[T]: ...

    @overload
    def col(self, name: str, py_type: object = ...) -> NamedExpr[object]: ...

    def col[T](self, name: str, py_type: type[T] | object = object) -> NamedExpr[T]:
        if not isinstance(name, str) or not name.strip():
            raise QueryBuildError("lateral.col() requires a non-empty column name")
        clean = name.strip()
        if self.shape is not None and clean not in self._projected_cols:
            valid = ", ".join(self._projected_cols)
            raise QueryBuildError(
                f"Unknown column {clean!r} on LateralSource '{self.alias_name}'; "
                f"valid columns: {valid}"
            )
        pg_t = self._projected_cols.get(clean)
        if pg_t is None:
            pg_t = resolve_pg_type(py_type).pg_type if py_type is not object else "text"
        return NamedExpr(
            ColNode(table=self.alias_name, name=clean, pg_type=pg_t),
            name=clean,
            pg_type=pg_t,
            source_col=self._projected_col_defs.get(clean),
        )


def _extract_cte_lookup_key(col: object, *, owner: str) -> tuple[str, str | None]:
    if isinstance(col, ColBase):
        return col.name, col.pg_type
    if isinstance(col, (AliasedExpr, NamedExpr)):
        return col.name, col._pg_type
    raise QueryBuildError(
        f"{owner}[...] expects a Col or aliased Expr, got {type(col).__name__}; "
        "use .col('name', py_type) for untyped access"
    )


def _check_cte_col_compat(
    cte_name: str,
    projected: Mapping[str, str],
    col_name: str,
    expected_pg_type: str | None,
    *,
    kind: str = "CTE",
) -> str:
    if projected and col_name not in projected:
        raise QueryBuildError(f"Column {col_name!r} is not projected by {kind} '{cte_name}'")
    actual_pg = projected.get(col_name, expected_pg_type or "text")
    if expected_pg_type and col_name in projected:
        actual_norm = PgType.parse(actual_pg).canonical
        exp_norm = PgType.parse(expected_pg_type).canonical
        if not _pg_types_compatible(actual_norm, exp_norm):
            raise QueryBuildError(
                f"{kind} '{cte_name}' column {col_name!r} has type {actual_pg!r}, "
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
    _projected_col_defs: frozendict[str, ColBase]

    def __getitem__[T](self, col: ColBase[T] | AliasedExpr[T] | NamedExpr[T]) -> NamedExpr[T]:
        col_name, exp_pg = _extract_cte_lookup_key(col, owner=f"CTE '{self.name}'")
        actual = _check_cte_col_compat(self.name, self._projected_cols, col_name, exp_pg)
        return NamedExpr(
            ColNode(table=self.name, name=col_name, pg_type=actual),
            name=col_name,
            col_ref=(self.name, col_name),
            pg_type=actual,
            source_col=_resolve_source_col(self._projected_col_defs, col_name, col),
        )

    @overload
    def col[T](self, name: str, py_type: type[T]) -> NamedExpr[T]: ...

    @overload
    def col(self, name: str, py_type: None = None) -> NamedExpr[object]: ...

    def col[T](self, name: str, py_type: type[T] | None = None) -> NamedExpr[T]:
        if not isinstance(name, str) or not name.strip():
            raise QueryBuildError(f"CTE '{self.name}'.col() requires a non-empty column name")
        col_name = name.strip()
        if self._projected_cols and col_name not in self._projected_cols:
            raise QueryBuildError(f"CTE '{self.name}' does not project column {col_name!r}")
        pg_t = self._projected_cols.get(col_name)
        if pg_t is None:
            pg_t = resolve_pg_type(py_type).pg_type if py_type is not None else "text"
        return NamedExpr(
            ColNode(table=self.name, name=col_name, pg_type=pg_t),
            name=col_name,
            col_ref=(self.name, col_name),
            pg_type=pg_t,
            source_col=self._projected_col_defs.get(col_name),
        )


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class CteRef(_CteLookupMixin):
    """Self-reference handle passed to `recursive_cte` step builders."""

    name: str
    shape: AnyShape | None = None
    _projected_cols: frozendict[str, str] = frozendict()
    _projected_col_defs: frozendict[str, ColBase] = frozendict()
    _projected_nulls: frozendict[str, bool | None] = frozendict()


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class Cte(_CteLookupMixin):
    """Non-recursive read CTE (`WITH name AS (SELECT ...)`)."""

    name: str
    query: ReadQuery[object]
    columns: tuple[str, ...] = ()
    materialized: bool | None = None
    shape: AnyShape | None = None
    _projected_cols: frozendict[str, str] = frozendict()
    _projected_col_defs: frozendict[str, ColBase] = frozendict()
    _projected_nulls: frozendict[str, bool | None] = frozendict()

    @property
    def search_col(self) -> NamedExpr[str]:
        raise QueryBuildError(f"CTE '{self.name}' has no SEARCH clause")

    @property
    def cycle_flag(self) -> NamedExpr[bool]:
        raise QueryBuildError(f"CTE '{self.name}' has no CYCLE clause")

    @property
    def cycle_path(self) -> NamedExpr[list[str]]:
        raise QueryBuildError(f"CTE '{self.name}' has no CYCLE clause")


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class WriteCte(_CteLookupMixin):
    """Writable data-modifying CTE (`WITH name AS (INSERT|UPDATE|DELETE|MERGE RETURNING ...)`)."""

    name: str
    query: Executable[object]
    columns: tuple[str, ...] = ()
    shape: AnyShape | None = None
    _projected_cols: frozendict[str, str] = frozendict()
    _projected_col_defs: frozendict[str, ColBase] = frozendict()
    _projected_nulls: frozendict[str, bool | None] = frozendict()


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class RecursiveCte(_CteLookupMixin):
    """Recursive CTE (`WITH RECURSIVE name AS (base UNION [ALL] step) [SEARCH ...] [CYCLE ...]`)."""

    name: str
    base: ReadQuery[object]
    step: ReadQuery[object]
    columns: tuple[str, ...] = ()
    union_all: bool = True
    search: SearchClause | None = None
    cycle: CycleClause | None = None
    shape: AnyShape | None = None
    _projected_cols: frozendict[str, str] = frozendict()
    _projected_col_defs: frozendict[str, ColBase] = frozendict()
    _projected_nulls: frozendict[str, bool | None] = frozendict()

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
    def cycle_path(self) -> NamedExpr[list[str]]:
        if self.cycle is None:
            raise QueryBuildError(f"RecursiveCte '{self.name}' has no CYCLE clause")
        return NamedExpr(
            ColNode(table=self.name, name=self.cycle.using_col, pg_type="text[]"),
            name=self.cycle.using_col,
            pg_type="text[]",
        )

    @property
    def search_col(self) -> NamedExpr[str]:
        if self.search is None:
            raise QueryBuildError(f"RecursiveCte '{self.name}' has no SEARCH clause")
        return NamedExpr(
            ColNode(table=self.name, name=self.search.set_col, pg_type="text"),
            name=self.search.set_col,
            pg_type="text",
        )

    search_seq = search_col


type AnyCte = Cte | WriteCte | RecursiveCte | CteRef
