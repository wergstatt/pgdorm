"""`Select` join dispatch, `FuncSelect`, and constructors (`lateral`, `exists`, `subquery`)."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import overload

from pgdorm.enums import JoinKind
from pgdorm.model import (
    BoolPredicate,
    ColBase,
    ColNode,
    ExistsNode,
    Expr,
    ExprBase,
    FuncNode,
    InSubqueryNode,
    NamedExpr,
    QueryBuildError,
    SubqueryNode,
    coerce_bool_predicate,
    resolve_pg_type,
)
from pgdorm.query._ast._joins import JoinSpec, resolve_fk_join
from pgdorm.query._ast._select_helpers import (
    check_duplicate_alias,
    check_target_not_duplicate_table,
    track_uncoalesced_cols,
)
from pgdorm.query._ast._sources import (
    AnyCte,
    AnyTableLike,
    Cte,
    CteRef,
    FuncSource,
    LateralSource,
    ReadQuery,
    RecursiveCte,
    UnnestSource,
    WriteCte,
    is_concrete_table,
    unwrap_table_cls,
)
from pgdorm.query._clauses import JoinLintError

type LateralSubquery = LateralSource
type ResultRow = tuple[object, ...]
type QueryRow = object
type HydrationTarget = object
type TableRef = AnyTableLike
type CteTarget = AnyCte


@dataclass(frozen=True, kw_only=True, slots=True)
class JoinBuildState:
    """Snapshot of current SELECT FROM/JOIN state passed to `build_join_spec`."""

    source: object
    joins: tuple[JoinSpec, ...]
    aliases: set[str]
    tables: list[tuple[str, AnyTableLike]]


def build_join_spec(
    state: JoinBuildState,
    target: AnyTableLike | AnyCte | UnnestSource,
    *,
    kind: JoinKind,
    via: ColBase | Sequence[ColBase] | None,
    on: BoolPredicate | None,
    require_using: bool,
) -> JoinSpec:
    """Validate and construct a `JoinSpec` for table, CTE, or UnnestSource targets."""
    if not isinstance(kind, JoinKind):
        raise TypeError(f"Select.join(kind=...) expects a JoinKind enum, got {kind!r}")
    if state.source is None:
        raise TypeError("Cannot call .join() on a table-less Select")
    if isinstance(target, (Cte, WriteCte, RecursiveCte, CteRef)):
        return _build_cte_join_spec(
            state.aliases, target, kind=kind, via=via, on=on, require_using=require_using
        )
    if isinstance(target, UnnestSource):
        return _build_unnest_join_spec(
            state.aliases, target, kind=kind, via=via, on=on, require_using=require_using
        )
    if not is_concrete_table(target):
        raise TypeError(f"Select.join() expects a concrete Table/CTE/UnnestSource, got {target!r}")
    return _build_table_join_spec(
        state,
        target,
        kind=kind,
        via=via,
        on=on,
        require_using=require_using,
    )


def _build_cte_join_spec(
    existing_aliases: set[str],
    target: AnyCte,
    *,
    kind: JoinKind,
    via: ColBase | Sequence[ColBase] | None,
    on: BoolPredicate | None,
    require_using: bool,
) -> JoinSpec:
    if via is not None or require_using:
        raise QueryBuildError("Joining a CTE does not support via= or require_using=")
    check_duplicate_alias(existing_aliases, target.name)
    if kind is JoinKind.CROSS:
        if on is not None:
            raise QueryBuildError("CROSS JOIN cannot specify on=")
        return JoinSpec(target=target, kind=kind)
    if on is None:
        raise QueryBuildError(
            "Joining a CTE with .join() requires on=<predicate> or kind=JoinKind.CROSS"
        )
    return JoinSpec(
        target=target,
        kind=kind,
        on_expr=coerce_bool_predicate(on, context="Select.join(cte, on=...)"),
    )


def _build_unnest_join_spec(
    existing_aliases: set[str],
    target: UnnestSource,
    *,
    kind: JoinKind,
    via: ColBase | Sequence[ColBase] | None,
    on: BoolPredicate | None,
    require_using: bool,
) -> JoinSpec:
    if via is not None or require_using:
        raise QueryBuildError("Joining an UnnestSource does not support via= or require_using=")
    check_duplicate_alias(existing_aliases, target.alias_name, hint="pass UnnestSource.as_(...)")
    if kind is JoinKind.CROSS:
        if on is not None:
            raise QueryBuildError("CROSS JOIN cannot specify on=")
        return JoinSpec(target=target, kind=kind)
    if on is None:
        raise QueryBuildError("Joining UnnestSource requires on=<predicate> or CROSS JOIN")
    return JoinSpec(
        target=target,
        kind=kind,
        on_expr=coerce_bool_predicate(on, context="Select.join(unnest, on=...)"),
    )


def _build_table_join_spec(
    state: JoinBuildState,
    target: AnyTableLike,
    *,
    kind: JoinKind,
    via: ColBase | Sequence[ColBase] | None,
    on: BoolPredicate | None,
    require_using: bool,
) -> JoinSpec:
    check_target_not_duplicate_table(state.aliases, target, context="Select.join()")
    if via is not None and on is not None:
        raise QueryBuildError("Cannot combine via= and on= in Select.join()")
    if kind is JoinKind.CROSS:
        if on is not None or via is not None:
            raise QueryBuildError("CROSS JOIN cannot specify on= or via=")
        return JoinSpec(target=target, kind=kind)
    if on is not None:
        if require_using:
            raise JoinLintError(
                "Cannot combine explicit on= with require_using=True; "
                "use FK auto-join or omit require_using=True"
            )
        return JoinSpec(
            target=target,
            kind=kind,
            on_expr=coerce_bool_predicate(on, context="Select.join(on=...)"),
        )
    if not state.tables:
        if isinstance(state.source, (Cte, WriteCte, RecursiveCte, CteRef)):
            raise TypeError(
                "Cannot join a Table by FK onto a CTE-rooted Select; pass on=<predicate> explicitly"
            )
        raise TypeError(
            "Cannot join a Table by FK onto a non-table root; pass on=<predicate> explicitly"
        )
    uncoalesced = track_uncoalesced_cols(state.source, state.joins)
    pair = resolve_fk_join(
        state.tables, target, via=via, require_using=require_using, uncoalesced_cols=uncoalesced
    )
    return JoinSpec(
        target=target,
        kind=kind,
        using_cols=pair.right_cols if pair.use_using else (),
        resolved_pair=pair,
    )


def func_select_col[T](
    src: FuncSource, name: str, py_type: type[T] | object = object
) -> NamedExpr[T]:
    """Build a qualified `NamedExpr` referencing a column on a `FuncSource`."""
    if not isinstance(name, str) or not name.strip():
        raise QueryBuildError("FuncSelect.col() requires a non-empty column name")
    clean = name.strip()
    pg_t = "text"
    for cname, ctype in src.column_defs:
        if cname == clean:
            pg_t = ctype
            break
    else:
        if clean == "ord" and src.with_ordinality:
            pg_t = "int8"
        elif py_type is not object:
            pg_t = resolve_pg_type(py_type).pg_type
    return NamedExpr(
        ColNode(table=src.alias_name, name=clean, pg_type=pg_t), name=clean, pg_type=pg_t
    )


def lateral(query: ReadQuery[object], *, alias: str) -> LateralSource:
    """Wrap a correlated subquery as a typed `LATERAL (...) AS alias` source."""
    if not isinstance(alias, str) or not alias.strip():
        raise QueryBuildError("lateral() requires a non-empty alias")
    from pgdorm.query._ast._setop_cte import infer_projected_cols  # noqa: PLC0415

    return LateralSource(
        query=query,
        alias_name=alias.strip(),
        _projected_cols=infer_projected_cols(query),
    )


@overload
def subquery[T](query: ReadQuery[tuple[T]], *, pg_type: str | None = None) -> Expr[T | None]: ...


@overload
def subquery[T](query: ReadQuery[T], *, pg_type: str | None = None) -> Expr[T | None]: ...


def subquery[T](query: ReadQuery[T], *, pg_type: str | None = None) -> Expr[T | None]:
    """Wrap a scalar subquery `(SELECT ...)` as an `Expr`."""
    if not isinstance(query, ReadQuery):
        raise TypeError(
            f"pg.subquery() requires a Select, SetOp, or WithQuery, got {type(query).__name__}"
        )
    pg_t: str | None = pg_type
    if pg_t is None:
        explicit = getattr(query, "explicit_columns", ())
        if len(explicit) == 1:
            col0 = explicit[0]
            if isinstance(col0, ColBase):
                pg_t = col0.pg_type
            elif isinstance(col0, ExprBase):
                pg_t = getattr(col0, "_pg_type", None)
    return Expr(SubqueryNode(payload=query, pg_type=pg_t), pg_type=pg_t)


def exists(query: ReadQuery[object]) -> Expr[bool]:
    """Build a typed `EXISTS (SELECT 1 ...)` predicate."""
    if not isinstance(query, ReadQuery):
        raise TypeError(
            f"exists() requires a Select, SetOp, or WithQuery, got {type(query).__name__}"
        )
    return Expr(ExistsNode(payload=query, negated=False), pg_type="bool")


def not_exists(query: ReadQuery[object]) -> Expr[bool]:
    """Build a typed `NOT EXISTS (SELECT 1 ...)` predicate."""
    if not isinstance(query, ReadQuery):
        raise TypeError(
            f"not_exists() requires a Select, SetOp, or WithQuery, got {type(query).__name__}"
        )
    return Expr(ExistsNode(payload=query, negated=True), pg_type="bool")


def in_subquery(expr: ExprBase, query: ReadQuery[object]) -> Expr[bool]:
    """Build a typed `expr IN (SELECT ...)` predicate."""
    if not isinstance(query, ReadQuery):
        raise TypeError(
            f"in_subquery() requires a Select, SetOp, or WithQuery, got {type(query).__name__}"
        )
    return Expr(InSubqueryNode(left=expr.node, payload=query, negated=False), pg_type="bool")


def not_in_subquery(expr: ExprBase, query: ReadQuery[object]) -> Expr[bool]:
    """Build a typed `expr NOT IN (SELECT ...)` predicate."""
    if not isinstance(query, ReadQuery):
        raise TypeError(
            f"not_in_subquery() requires a Select, SetOp, or WithQuery, got {type(query).__name__}"
        )
    return Expr(InSubqueryNode(left=expr.node, payload=query, negated=True), pg_type="bool")


def resolve_select_except_cols(source: object, cols: Sequence[object]) -> tuple[object, ...]:
    """Validate and return remaining table columns for `Select.select_except(*cols)`."""
    if source is None or not is_concrete_table(source):
        raise QueryBuildError("select_except() requires a Table or TypeTable source")
    src_tbl = unwrap_table_cls(source)
    all_cols = getattr(src_tbl, "__pg_columns__", {})
    excluded_names: set[str] = set()
    for c in cols:
        if not isinstance(c, ColBase):
            raise QueryBuildError(
                f"select_except() expects column references, got {type(c).__name__}"
            )
        c_tbl = getattr(c, "owner", None)
        if c_tbl is None or not issubclass(src_tbl, c_tbl):
            raise QueryBuildError(f"Column '{c.name}' does not belong to {src_tbl.__name__}")
        excluded_names.add(c.name)
    remaining = tuple(getattr(source, name) for name in all_cols if name not in excluded_names)
    if not remaining:
        raise QueryBuildError(f"select_except() excluded all columns of {src_tbl.__name__}")
    return remaining


def multi_arg_select_error(source: object, extra: tuple[object, ...]) -> QueryBuildError:
    all_args = (source, *extra)
    if all(isinstance(a, ColBase) for a in all_args):
        owners = {getattr(a, "owner", None) for a in all_args}
        if len(owners) == 1:
            owner = next(iter(owners))
            if owner is not None:
                cols = ", ".join(f"{owner.__name__}.{a.name}" for a in all_args)  # ty: ignore[missing-attribute]
                return QueryBuildError(
                    f"select() takes a single FROM source; "
                    f"use pg.select({owner.__name__}).columns({cols})"
                )
    return QueryBuildError(
        "select() takes a single FROM source; chain .columns(...) for table columns "
        "or use pg.select_expr(...) for scalar expressions"
    )


def validate_select_from_func_args(
    func_expr: object,
    alias: str,
    columns: Sequence[tuple[str, type[object] | str]],
    with_ordinality: bool,
) -> FuncSource:
    if not isinstance(func_expr, ExprBase) or not isinstance(func_expr.node, FuncNode):
        raise QueryBuildError(
            f"select_from_func() requires a pg.func(...) expression, got {func_expr!r}"
        )
    if not isinstance(alias, str) or not alias.strip():
        raise QueryBuildError("select_from_func() requires a non-empty alias")
    col_defs = tuple(
        (cname, ctype if isinstance(ctype, str) else resolve_pg_type(ctype).pg_type)
        for cname, ctype in columns
    )
    return FuncSource(
        func_expr=func_expr,
        alias_name=alias.strip(),
        column_defs=col_defs,
        with_ordinality=with_ordinality,
    )
