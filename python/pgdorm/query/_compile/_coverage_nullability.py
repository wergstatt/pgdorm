"""3VL nullability inference over algebraic `ExprNode` trees for SQL branch coverage."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace

from pgdorm.enums import GroupByKind, JoinKind, LateralJoinKind
from pgdorm.model import (
    AliasedExpr,
    AtTimeZoneNode,
    BetweenNode,
    BinaryOpNode,
    BoolCombineNode,
    CaseNode,
    CastNode,
    ColBase,
    CollateNode,
    ColNode,
    CompareNode,
    CurrvalNode,
    ExcludedNode,
    ExistsNode,
    ExprBase,
    ExprNode,
    ExtractNode,
    FilterNode,
    FuncNode,
    InAnyNode,
    InSubqueryNode,
    IsBoolNode,
    IsDistinctNode,
    IsNullNode,
    LikeNode,
    LitNode,
    NamedExpr,
    OldNewNode,
    ParamNode,
    SubqueryNode,
    SubscriptNode,
    TableRowNode,
    TupleNode,
    UnaryOpNode,
    WindowNode,
    lookup_builtin_func,
)
from pgdorm.query._ast import (
    Cte,
    CteRef,
    RecursiveCte,
    Select,
    SetOp,
    source_alias_name,
)
from pgdorm.query._clauses import GroupByItem

_JSON_NULLABLE_OPS = frozenset({"->", "->>", "#>", "#>>"})


@dataclass(frozen=True, kw_only=True, slots=True)
class NullContext:
    """Immutable 3VL nullability environment for one query scope."""

    not_null_cols: dict[str, frozenset[str]] = field(default_factory=dict)
    range_cols: dict[str, frozenset[str]] = field(default_factory=dict)
    default_table: str | None = None
    nullified_tables: frozenset[str] = frozenset()
    nullified_cols: frozenset[tuple[str | None, str]] = frozenset()
    excluded_table: str | None = None

    def with_nullified_tables(self, extra: frozenset[str]) -> NullContext:
        if not extra:
            return self
        return replace(self, nullified_tables=self.nullified_tables | extra)

    def with_nullified_cols(self, extra: frozenset[tuple[str | None, str]]) -> NullContext:
        if not extra:
            return self
        return replace(self, nullified_cols=self.nullified_cols | extra)

    def with_overrides(
        self,
        *,
        default_table: str | None = None,
        extra_not_null: dict[str, frozenset[str]] | None = None,
        excluded_table: str | None = None,
    ) -> NullContext:
        nn = {**self.not_null_cols, **extra_not_null} if extra_not_null else self.not_null_cols
        return replace(
            self,
            not_null_cols=nn,
            default_table=default_table if default_table is not None else self.default_table,
            excluded_table=excluded_table if excluded_table is not None else self.excluded_table,
        )


def _is_range_expr(node: ExprNode, ctx: NullContext) -> bool:
    if isinstance(node, ColNode):
        if node.pg_type and node.pg_type.lower().endswith("range"):
            return True
        tbl = node.table or ctx.default_table
        if tbl and node.name in ctx.range_cols.get(tbl, frozenset()):
            return True
    if isinstance(node, CastNode):
        return node.pg_type.lower().endswith("range")
    return False


def _col_is_non_null(node: ColNode, ctx: NullContext) -> bool:
    tbl = node.table or ctx.default_table
    if tbl is not None and tbl in ctx.nullified_tables:
        return False
    if (tbl, node.name) in ctx.nullified_cols or (None, node.name) in ctx.nullified_cols:
        return False
    if tbl is not None:
        return node.name in ctx.not_null_cols.get(tbl, frozenset())
    return any(node.name in cols for cols in ctx.not_null_cols.values())


def _excluded_is_non_null(node: ExcludedNode, ctx: NullContext) -> bool:
    return bool(ctx.excluded_table) and node.name in ctx.not_null_cols.get(
        ctx.excluded_table or "", frozenset()
    )


def _old_new_is_non_null(node: OldNewNode, ctx: NullContext) -> bool:
    return ctx.default_table is not None and node.name in ctx.not_null_cols.get(
        ctx.default_table, frozenset()
    )


def _lit_is_non_null(node: LitNode, _ctx: NullContext) -> bool:
    return node.value is not None and not node.is_null_lit


def _always_true(_node: ExprNode, _ctx: NullContext) -> bool:
    return True


def _always_false(_node: ExprNode, _ctx: NullContext) -> bool:
    return False


def _all_children_non_null(node: ExprNode, ctx: NullContext) -> bool:
    return all(is_non_null_expr(child, ctx) for child in node.children())


def _binary_is_non_null(node: BinaryOpNode, ctx: NullContext) -> bool:
    return (
        node.op not in _JSON_NULLABLE_OPS
        and is_non_null_expr(node.left, ctx)
        and is_non_null_expr(node.right, ctx)
    )


def _func_is_non_null(node: FuncNode, ctx: NullContext) -> bool:
    bare = node.name.rsplit(".", 1)[-1].lower()
    if bare in ("lower", "upper") and len(node.args) == 1 and _is_range_expr(node.args[0], ctx):
        return False
    if bare == "nullif":
        return False
    builtin = lookup_builtin_func(bare)
    if builtin is None:
        return False
    nb = builtin.nullability
    res = False
    if nb == "never_null":
        res = True
    elif nb == "first_arg_nullable":
        res = bool(node.args) and is_non_null_expr(node.args[0], ctx)
    elif nb == "all_args_nullable":
        res = any(is_non_null_expr(a, ctx) for a in node.args)
    elif nb == "strict_any_arg_null":
        res = all(is_non_null_expr(a, ctx) for a in node.args)
    return res


def _window_is_non_null(node: WindowNode, ctx: NullContext) -> bool:
    return isinstance(node.expr, FuncNode) and _func_is_non_null(node.expr, ctx)


def _case_is_non_null(node: CaseNode, ctx: NullContext) -> bool:
    return (
        node.else_expr is not None
        and is_non_null_expr(node.else_expr, ctx)
        and all(is_non_null_expr(r, ctx) for _, r in node.whens)
    )


_NON_NULL_DISPATCH: dict[type[ExprNode], Callable[..., bool]] = {
    ColNode: _col_is_non_null,
    ExcludedNode: _excluded_is_non_null,
    OldNewNode: _old_new_is_non_null,
    LitNode: _lit_is_non_null,
    ParamNode: _always_true,
    IsNullNode: _always_true,
    IsBoolNode: _always_true,
    IsDistinctNode: _always_true,
    ExistsNode: _always_true,
    SubqueryNode: _always_false,
    SubscriptNode: _always_false,
    InSubqueryNode: _always_false,
    FilterNode: _always_false,
    TupleNode: _always_false,
    TableRowNode: _always_false,
    CurrvalNode: _always_false,
    UnaryOpNode: _all_children_non_null,
    CastNode: _all_children_non_null,
    CollateNode: _all_children_non_null,
    ExtractNode: _all_children_non_null,
    AtTimeZoneNode: _all_children_non_null,
    CompareNode: _all_children_non_null,
    InAnyNode: _all_children_non_null,
    BetweenNode: _all_children_non_null,
    LikeNode: _all_children_non_null,
    BoolCombineNode: _all_children_non_null,
    BinaryOpNode: _binary_is_non_null,
    FuncNode: _func_is_non_null,
    WindowNode: _window_is_non_null,
    CaseNode: _case_is_non_null,
}


def is_non_null_expr(node: ExprNode, ctx: NullContext) -> bool:
    """Return True iff `node` is provably never SQL NULL under `ctx`."""
    handler = _NON_NULL_DISPATCH.get(type(node))
    return handler(node, ctx) if handler is not None else False


def is_2vl_predicate(node: ExprNode, ctx: NullContext) -> bool:
    """Return True iff boolean predicate `node` can never evaluate to SQL UNKNOWN (NULL)."""
    return is_non_null_expr(node, ctx)


def compute_join_nullified_tables(stmt: Select[object]) -> frozenset[str]:
    """Compute aliases whose columns can be NULL-extended by LEFT/RIGHT/FULL outer joins."""
    if stmt.source is None:
        return frozenset()
    seen_left: set[str] = {source_alias_name(stmt.source)}
    nullified: set[str] = set()
    for j in stmt.joins:
        r_alias = source_alias_name(j.target)
        if j.kind is JoinKind.LEFT:
            nullified.add(r_alias)
        elif j.kind is JoinKind.RIGHT:
            nullified.update(seen_left)
        elif j.kind is JoinKind.FULL:
            nullified.update(seen_left)
            nullified.add(r_alias)
        seen_left.add(r_alias)
    for lat in stmt.laterals:
        if lat.kind is LateralJoinKind.LEFT:
            nullified.add(lat.source.alias_name)
        seen_left.add(lat.source.alias_name)
    for af in stmt.asof_joins:
        if af.kind is LateralJoinKind.LEFT:
            nullified.add(source_alias_name(af.target))
        seen_left.add(source_alias_name(af.target))
    for kn in stmt.knn_joins:
        if kn.kind is LateralJoinKind.LEFT:
            nullified.add(source_alias_name(kn.target))
        seen_left.add(source_alias_name(kn.target))
    return frozenset(nullified)


def _col_key_of(expr: object) -> tuple[str | None, str] | None:
    node = expr.node if isinstance(expr, ExprBase) else expr
    if isinstance(node, ColNode):
        return (node.table, node.name)
    return None


def _grouping_item_nulls(item: object) -> set[tuple[str | None, str]]:
    if not isinstance(item, GroupByItem):
        return set()
    if item.kind in (GroupByKind.ROLLUP, GroupByKind.CUBE):
        return {ck for e in item.exprs if (ck := _col_key_of(e)) is not None}
    if item.kind is GroupByKind.GROUPING_SETS:
        if not item.sets:
            return set()
        key_sets = [{ck for e in gs if (ck := _col_key_of(e)) is not None} for gs in item.sets]
        return set().union(*key_sets) - set.intersection(*key_sets)
    return set()  # pragma: no cover  # defensive: closed GroupByKind enum


def compute_grouping_nullified_cols(stmt: Select[object]) -> frozenset[tuple[str | None, str]]:
    """Return columns that ROLLUP/CUBE/GROUPING SETS can nullify in subtotal/grand-total rows."""
    nullified: set[tuple[str | None, str]] = set()
    for item in stmt.group_by_items:
        nullified.update(_grouping_item_nulls(item))
    return frozenset(nullified)


def _infer_recursive_not_null_cols(target: RecursiveCte, base_ctx: NullContext) -> frozenset[str]:
    cur_nn = _infer_query_not_null_cols(target.base, base_ctx, target.columns)
    while True:
        step_ctx = base_ctx.with_overrides(
            extra_not_null={target.name: cur_nn, f"cte:{target.name}": cur_nn}
        )
        next_nn = cur_nn & _infer_query_not_null_cols(target.step, step_ctx, target.columns)
        if next_nn == cur_nn:
            break
        cur_nn = next_nn
    nn = set(cur_nn)
    if target.cycle is not None:
        nn.add(target.cycle.set_col)
        nn.add(target.cycle.using_col)
    if target.search is not None:
        nn.add(target.search.set_col)
    return frozenset(nn)


def infer_cte_not_null_cols(
    cte: Cte | RecursiveCte | CteRef, base_ctx: NullContext
) -> frozenset[str]:
    """Infer output column names of a CTE that are provably NOT NULL (handles shadowing)."""
    if isinstance(cte, CteRef):
        return base_ctx.not_null_cols.get(
            f"cte:{cte.name}", base_ctx.not_null_cols.get(cte.name, frozenset())
        )
    if isinstance(cte, Cte):
        return _infer_query_not_null_cols(cte.query, base_ctx, cte.columns)
    if isinstance(cte, RecursiveCte):
        return _infer_recursive_not_null_cols(cte, base_ctx)
    return frozenset()


def _projected_col_name(item: object, idx: int, explicit_names: tuple[str, ...]) -> str | None:
    if idx < len(explicit_names):
        return explicit_names[idx]
    if isinstance(item, (ColBase, AliasedExpr, NamedExpr)):
        return item.name or None
    return None


def _infer_query_not_null_cols(
    query: object, base_ctx: NullContext, explicit_names: tuple[str, ...]
) -> frozenset[str]:
    if isinstance(query, SetOp):
        return _infer_query_not_null_cols(query.left, base_ctx, explicit_names) & (
            _infer_query_not_null_cols(query.right, base_ctx, explicit_names)
        )
    if not isinstance(query, Select):
        return frozenset()  # pragma: no cover  # defensive: non-Select CTE query fallback
    src_alias = source_alias_name(query.source) if query.source is not None else None
    join_nulls = compute_join_nullified_tables(query)
    grp_nulls = compute_grouping_nullified_cols(query)
    cte_nn = {
        s.name: base_ctx.not_null_cols.get(f"cte:{s.name}", frozenset())
        for s in (query.source, *(j.target for j in query.joins))
        if isinstance(s, (Cte, RecursiveCte, CteRef))
    }
    local_ctx = (
        base_ctx.with_overrides(default_table=src_alias, extra_not_null=cte_nn or None)
        .with_nullified_tables(join_nulls)
        .with_nullified_cols(grp_nulls)
    )
    if not query.explicit_columns:
        if not src_alias or src_alias in join_nulls:
            return frozenset()
        base_cols = local_ctx.not_null_cols.get(src_alias, frozenset())
        return base_cols - {c for _, c in grp_nulls}
    nn = {
        out_name
        for idx, item in enumerate(query.explicit_columns)
        if (out_name := _projected_col_name(item, idx, explicit_names)) is not None
        and isinstance(item, ExprBase)
        and is_non_null_expr(item.node, local_ctx)
    }
    return frozenset(nn)


__all__ = [
    "NullContext",
    "compute_grouping_nullified_cols",
    "compute_join_nullified_tables",
    "infer_cte_not_null_cols",
    "is_2vl_predicate",
    "is_non_null_expr",
]
