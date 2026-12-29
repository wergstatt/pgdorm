"""`Select` join dispatch, `FuncSelect`, and constructors (`lateral`, `exists`, `subquery`)."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import overload

from pgdorm._compat import frozendict
from pgdorm.enums import JoinKind
from pgdorm.model import (
    AnyShape,
    BoolPredicate,
    ColBase,
    ColNode,
    ExistsNode,
    Expr,
    ExprBase,
    FuncNode,
    InSubqueryNode,
    NamedExpr,
    PgType,
    QueryBuildError,
    ShapeInfo,
    SubqueryNode,
    TableInfo,
    UnsetType,
    coerce_bool_predicate,
    is_concrete_shape,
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
    SelectSource,
    UnnestSource,
    WriteCte,
    _pg_types_compatible,
    as_select_like,
    is_concrete_table,
    unwrap_table_cls,
)
from pgdorm.query._clauses import (
    JoinLintError,
    extract_row_model_field_specs,
    resolve_model_field_key,
    validate_into_model_cls,
    wrap_flat_into_target,
)

type LateralSubquery = LateralSource
type ResultRow = tuple[object, ...]
type QueryRow = object
type HydrationTarget = object
type TableRef = AnyTableLike
type CteTarget = AnyCte


@dataclass(frozen=True, kw_only=True, slots=True)
class JoinBuildState:
    """Snapshot of current SELECT FROM/JOIN state passed to `build_join_spec`."""

    source: SelectSource | None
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
    return src._make_col(name, py_type)


@overload
def lateral[T](query: ReadQuery[T], shape: AnyShape, /) -> LateralSource: ...


@overload
def lateral[T](query: ReadQuery[T], *, alias: str) -> LateralSource: ...


def lateral[T](
    query: ReadQuery[T],
    shape: AnyShape | None = None,
    *,
    alias: str | None = None,
) -> LateralSource:
    """Wrap a correlated subquery as a typed `LATERAL (...) AS alias` source."""
    from pgdorm.query._ast._setop_cte import (  # noqa: PLC0415
        _shape_cte_meta,
        infer_projected_meta_with_nulls,
        validate_shape_against_query,
    )

    if shape is not None:
        if not isinstance(query, ReadQuery):
            raise TypeError(
                f"lateral() requires a Select, SetOp, or WithQuery, got {type(query).__name__}"
            )
        if alias is not None:
            raise QueryBuildError(
                "lateral() with a pgd.Shape cannot specify alias=; use Shape.alias(...) to rename"
            )
        s_info = validate_shape_against_query(shape, query, source_label="LATERAL")
        proj, col_defs, proj_nulls = _shape_cte_meta(s_info)
        return LateralSource(
            query=query,
            alias_name=s_info.name,
            shape=shape,
            _projected_cols=proj,
            _projected_col_defs=col_defs,
            _projected_nulls=proj_nulls,
        )
    if not isinstance(alias, str) or not alias.strip():
        raise QueryBuildError("lateral() requires a pgd.Shape or non-empty alias=")
    proj, col_defs, proj_nulls = (
        infer_projected_meta_with_nulls(query)
        if isinstance(query, ReadQuery)
        else (frozendict(), frozendict(), frozendict())
    )
    return LateralSource(
        query=query,
        alias_name=alias.strip(),
        _projected_cols=proj,
        _projected_col_defs=col_defs,
        _projected_nulls=proj_nulls,
    )


def subquery[T](query: ReadQuery[tuple[T]], *, pg_type: str | None = None) -> Expr[T | None]:
    """Wrap a scalar subquery `(SELECT ...)` as an `Expr`."""
    if not isinstance(query, ReadQuery):
        raise TypeError(
            f"pg.subquery() requires a Select, SetOp, or WithQuery, got {type(query).__name__}"
        )
    pg_t: str | None = pg_type
    if pg_t is None and (sel := as_select_like(query)) is not None:
        explicit = sel.explicit_columns
        if len(explicit) == 1:
            col0 = explicit[0]
            if isinstance(col0, ColBase):
                pg_t = col0.pg_type
            elif isinstance(col0, ExprBase):
                pg_t = col0._pg_type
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


def resolve_select_except_cols(
    source: SelectSource | None, cols: Sequence[object]
) -> tuple[object, ...]:
    """Validate and return remaining table columns for `Select.select_except(*cols)`."""
    if source is None or not is_concrete_table(source):
        raise QueryBuildError("select_except() requires a Table or TypeTable source")
    src_tbl = unwrap_table_cls(source)
    src_cols = TableInfo.of(source).columns
    excluded_names: set[str] = set()
    for c in cols:
        if not isinstance(c, ColBase):
            raise QueryBuildError(
                f"select_except() expects column references, got {type(c).__name__}"
            )
        if c.owner is None or not issubclass(src_tbl, c.owner):
            raise QueryBuildError(f"Column '{c.name}' does not belong to {src_tbl.__name__}")
        excluded_names.add(c.name)
    remaining = tuple(col for name, col in src_cols.items() if name not in excluded_names)
    if not remaining:
        raise QueryBuildError(f"select_except() excluded all columns of {src_tbl.__name__}")
    return remaining


def multi_arg_select_error(first: object, extra: tuple[object, ...]) -> QueryBuildError:
    all_args = (first, *extra)
    if all(isinstance(a, ColBase) for a in all_args):
        col_args = [a for a in all_args if isinstance(a, ColBase)]
        owners = {a.owner for a in col_args}
        if len(owners) == 1 and (owner := next(iter(owners))) is not None:
            cols = ", ".join(f"{owner.__name__}.{a.name}" for a in col_args)
            return QueryBuildError(
                f"select() takes a single FROM source; "
                f"use pg.select({owner.__name__}).columns({cols})"
            )
    return QueryBuildError(
        "select() takes a single FROM source; chain .columns(...) for table columns "
        "or use pg.select_expr(...) for scalar expressions"
    )


def _resolve_func_shape_defs(
    func_expr: ExprBase,
    shape: AnyShape,
    *,
    with_ordinality: bool,
) -> tuple[str, tuple[tuple[str, str], ...], frozendict[str, ColBase]]:
    s_info = ShapeInfo.of(shape)
    cls_label = s_info.shape_cls.__name__ if s_info.shape_cls is not None else s_info.name
    col_order = list(s_info.column_order)
    if with_ordinality and (ord_col := s_info.columns.get("ord")) is not None:
        if col_order[-1] != "ord" or len(col_order) < 2:
            raise QueryBuildError(
                f"select_from_func(..., {cls_label}, with_ordinality=True): 'ord' must follow "
                "at least one function output column as the trailing column"
            )
        ord_norm = PgType.parse(ord_col.pg_type).canonical
        if not _pg_types_compatible(ord_norm, "int8") or ord_col.nullable:
            raise QueryBuildError(
                f"select_from_func(..., {cls_label}, with_ordinality=True): 'ord' must be "
                f"non-nullable Col[int] (int8), got {ord_col.pg_type} (nullable={ord_col.nullable})"
            )
        col_order.pop()
    if func_expr._pg_type is not None:
        fn_norm = PgType.parse(func_expr._pg_type).canonical
        if len(col_order) != 1:
            raise QueryBuildError(
                f"{cls_label} declares {len(col_order)} output column(s), "
                f"but function returns scalar {func_expr._pg_type}"
            )
        c0 = s_info.columns[col_order[0]]
        c0_norm = PgType.parse(c0.pg_type).canonical
        if not _pg_types_compatible(fn_norm, c0_norm):
            raise QueryBuildError(
                f"{cls_label} does not match function {s_info.name!r}: "
                f"{c0.name}: {c0.pg_type}, but the function returns {func_expr._pg_type}"
            )
    col_defs = tuple((cname, s_info.columns[cname].pg_type) for cname in col_order)
    return s_info.name, col_defs, frozendict(s_info.columns)


def resolve_func_source_into(
    src: FuncSource, model_cls_obj: object
) -> tuple[tuple[NamedExpr[object], ...], object]:
    """Resolve `.into(RowModel)` for an unprojected `FuncSource` query."""
    cls = validate_into_model_cls(model_cls_obj)
    field_specs = extract_row_model_field_specs(cls)
    def_types = dict(src.column_defs)
    if src.with_ordinality:
        def_types.setdefault("ord", "int8")
    keys = tuple(resolve_model_field_key(fs, def_types) or fs.primary_key for fs in field_specs)
    cols = tuple(
        NamedExpr(
            ColNode(table=src.alias_name, name=k, pg_type=def_types.get(k, "text")),
            name=k,
            pg_type=def_types.get(k, "text"),
            source_col=src._projected_col_defs.get(k),
        )
        for k in keys
    )
    col_map: dict[str, ColBase | None] = {k: src._projected_col_defs.get(k) for k in keys}
    return cols, wrap_flat_into_target(cls, col_map)


def validate_select_from_func_args(
    func_expr: object,
    alias: str | UnsetType,
    columns: Sequence[tuple[str, type[object] | str]],
    with_ordinality: bool,
    *,
    shape: AnyShape | type | None = None,
) -> FuncSource:
    if not isinstance(func_expr, ExprBase) or not isinstance(func_expr.node, FuncNode):
        raise QueryBuildError(
            f"select_from_func() requires a pg.func(...) expression, got {func_expr!r}"
        )
    if shape is not None:
        if not is_concrete_shape(shape):
            raise QueryBuildError(
                f"select_from_func() expects a concrete pgd.Shape subclass or alias, got {shape!r}"
            )
        if not isinstance(alias, UnsetType) or columns:
            raise QueryBuildError(
                "select_from_func() with a pgd.Shape cannot specify alias= or columns=; "
                "use Shape.alias(...) to rename"
            )
        alias_name, col_defs, proj_defs = _resolve_func_shape_defs(
            func_expr, shape, with_ordinality=with_ordinality
        )
        return FuncSource(
            func_expr=func_expr,
            alias_name=alias_name,
            column_defs=col_defs,
            with_ordinality=with_ordinality,
            shape=shape,
            _projected_col_defs=proj_defs,
        )
    eff_alias: object = "f" if isinstance(alias, UnsetType) else alias
    if not isinstance(eff_alias, str) or not eff_alias.strip():
        raise QueryBuildError("select_from_func() requires a non-empty alias")
    col_defs = tuple(
        (cname, ctype if isinstance(ctype, str) else resolve_pg_type(ctype).pg_type)
        for cname, ctype in columns
    )
    return FuncSource(
        func_expr=func_expr,
        alias_name=eff_alias.strip(),
        column_defs=col_defs,
        with_ordinality=with_ordinality,
    )
