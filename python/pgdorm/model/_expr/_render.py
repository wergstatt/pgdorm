"""Unified precedence-aware PostgreSQL `ExprNode` SQL renderer for DDL, RLS policies, and DML."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import timedelta
from decimal import Decimal
from typing import Protocol, runtime_checkable

from pgdorm.enums import FrameBoundKind, FrameOffsetDir
from pgdorm.model._expr._ast import (
    AtTimeZoneNode,
    BetweenNode,
    BinaryOpNode,
    BoolCombineNode,
    CaseNode,
    CastNode,
    CollateNode,
    ColNode,
    CompareNode,
    CurrvalNode,
    ExcludedNode,
    ExistsNode,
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
    OldNewNode,
    OrderSpec,
    ParamNode,
    PolicySubqueryCheck,
    SubqueryNode,
    SubscriptNode,
    SupportsExprNode,
    TupleNode,
    UnaryOpNode,
    WindowNode,
)
from pgdorm.model._expr._errors import QueryBuildError
from pgdorm.model._expr._idents import maybe_quote_ident, quote_ident, quote_literal
from pgdorm.model._expr._lit_fmt import format_lit_node
from pgdorm.model._expr._op_specs import BINOP_PREC, NON_ASSOC_BINOPS, Prec
from pgdorm.model._expr._pg_values import PgType
from pgdorm.model._expr._setting import ParamRefBase, WindowFrame

FRAME_BOUND_SQL: dict[FrameBoundKind, str] = {
    FrameBoundKind.UNBOUNDED_PRECEDING: "UNBOUNDED PRECEDING",
    FrameBoundKind.CURRENT_ROW: "CURRENT ROW",
    FrameBoundKind.UNBOUNDED_FOLLOWING: "UNBOUNDED FOLLOWING",
}

_COMMON_NON_DDL_FORBIDDEN: dict[type[ExprNode], str] = {
    ExcludedNode: "DDL/policy expressions cannot reference EXCLUDED columns",
    WindowNode: "DDL/policy expressions cannot contain window and aggregate clauses",
    FilterNode: "DDL/policy expressions cannot contain window and aggregate clauses",
    OldNewNode: "DDL/policy expressions cannot reference OLD/NEW rows",
    CurrvalNode: "DDL/policy expressions cannot call currval()",
}

_DDL_FORBIDDEN: dict[type[ExprNode], str] = {
    **_COMMON_NON_DDL_FORBIDDEN,
    ExistsNode: "subqueries are not valid in DDL expressions",
    InSubqueryNode: "subqueries are not valid in DDL expressions",
    SubqueryNode: "subqueries are not valid in DDL expressions",
}

_EMPTY_FORBIDDEN: Mapping[type[ExprNode], str] = {}
_UNWRAPPED_BOOL_TERMS = (ColNode, LitNode, FuncNode, ExistsNode, InSubqueryNode)
# PostgreSQL parser keywords that have callable pg_catalog functions only when double-quoted.
_QUOTED_FUNC_KEYWORDS: frozenset[str] = frozenset({"normalize", "position", "xmlexists"})

_FIXED_NODE_PREC: dict[type[ExprNode], int] = {
    CompareNode: Prec.COMPARE,
    InAnyNode: Prec.COMPARE,
    ExistsNode: Prec.COMPARE,
    InSubqueryNode: Prec.COMPARE,
    BetweenNode: Prec.BETWEEN_LIKE,
    LikeNode: Prec.BETWEEN_LIKE,
    IsNullNode: Prec.IS,
    IsBoolNode: Prec.IS,
    IsDistinctNode: Prec.IS,
    AtTimeZoneNode: Prec.AT_TIME_ZONE,
    CollateNode: Prec.COLLATE,
}


@dataclass(frozen=True, kw_only=True, slots=True)
class RenderMode:
    """Policy object selecting DDL, RLS policy, or DML rules for `ExprNode` rendering."""

    forbidden: Mapping[type[ExprNode], str] = field(default_factory=lambda: _EMPTY_FORBIDDEN)
    param_error: str = ""
    inline_literals: bool = False
    quote_ident: Callable[[str], str] = maybe_quote_ident
    ddl_style: bool = False
    wrap_current_setting: bool = False


DDL_MODE = RenderMode(
    forbidden=_DDL_FORBIDDEN,
    param_error="DDL/policy expressions cannot contain parameter slots ($N)",
    inline_literals=True,
    quote_ident=maybe_quote_ident,
    ddl_style=True,
)

POLICY_MODE = replace(
    DDL_MODE,
    forbidden=_COMMON_NON_DDL_FORBIDDEN,
    param_error="parameter slots ($N) are not valid in RLS policy expressions",
    wrap_current_setting=True,
)


def maybe_paren(sql: str, my_prec: int, parent_prec: int) -> str:
    """Parenthesize `sql` when its precedence is strictly lower than `parent_prec`."""
    return f"({sql})" if my_prec < parent_prec else sql


def indent_sql(sql: str, spaces: int = 2) -> str:
    """Indent every non-empty line of `sql` by `spaces` spaces."""
    pad = " " * spaces
    return "\n".join(f"{pad}{line}" if line else "" for line in sql.splitlines())


def format_collation(collation: str, *, quote_fn: Callable[[str], str] = quote_ident) -> str:
    """Format a PostgreSQL collation name, preserving already-quoted ICU tags."""
    if len(collation) >= 2 and collation[0] == '"' and collation[-1] == '"':
        return collation
    return ".".join(quote_fn(part) for part in collation.split("."))


def node_prec(node: ExprNode) -> int:
    """Return the PostgreSQL operator precedence level of `node`."""
    if (fixed := _FIXED_NODE_PREC.get(type(node))) is not None:
        return fixed
    if isinstance(node, BinaryOpNode):
        return BINOP_PREC.get(node.op, Prec.OTHER)
    if isinstance(node, BoolCombineNode):
        return BINOP_PREC.get(node.op.upper(), Prec.AND)
    if isinstance(node, UnaryOpNode):
        return Prec.NOT if node.op.upper() == "NOT" else Prec.COLLATE
    return Prec.ATOM


def unwrap_expr_node(expr: SupportsExprNode | ParamRefBase) -> ExprNode:
    """Unwrap an `ExprNode`, `ExprBase`, or `ParamRef` to its `ExprNode`."""
    if isinstance(expr, ExprNode):
        return expr
    if isinstance(expr, ParamRefBase):
        name, pg_type, binder = expr._param_spec()
        return ParamNode(name=name, pg_type=pg_type, binder=binder)
    return expr.to_expr_node()


_POLICY_SUBQUERY_COMPILER: (
    Callable[[object], tuple[str, tuple[PolicySubqueryCheck, ...]]] | None
) = None


def register_policy_subquery_compiler(
    compiler: Callable[[object], tuple[str, tuple[PolicySubqueryCheck, ...]]],
) -> None:
    """Register the `query` layer callback that compiles `Select` subqueries inside RLS policies."""
    global _POLICY_SUBQUERY_COMPILER  # noqa: PLW0603
    _POLICY_SUBQUERY_COMPILER = compiler


@runtime_checkable
class _PolicySqlCompilable(Protocol):
    def _compile_policy_sql(self) -> tuple[str, Iterable[PolicySubqueryCheck]]: ...


def _compile_subquery_for_policy(payload: object) -> tuple[str, tuple[PolicySubqueryCheck, ...]]:
    if isinstance(payload, _PolicySqlCompilable):
        sql, checks = payload._compile_policy_sql()
        return str(sql), tuple(checks)
    if _POLICY_SUBQUERY_COMPILER is not None:
        return _POLICY_SUBQUERY_COMPILER(payload)
    # coverage-boundary: unreachable; policy compiler registered at import
    raise ValueError("Policy subquery is missing compiled policy SQL")  # pragma: no cover


class ExprRenderCtx:
    """Rendering state shared across DDL, RLS policy, and DML (`SqlWriter`) expression emission."""

    __slots__ = (
        "alias_remap",
        "expr_cache",
        "in_initplan",
        "mode",
        "qualify_cols",
        "reuse_exprs",
        "search_path",
        "table_scope",
    )

    def __init__(
        self,
        *,
        mode: RenderMode,
        qualify_cols: bool = False,
        alias_remap: Mapping[str, str] | None = None,
        search_path: str | None = None,
        table_scope: Mapping[str, str | None] | None = None,
    ) -> None:
        self.mode = mode
        self.qualify_cols = qualify_cols
        self.alias_remap: dict[str, str] = dict(alias_remap) if alias_remap else {}
        self.search_path = search_path
        self.table_scope: dict[str, str | None] | None = (
            dict(table_scope) if table_scope is not None else None
        )
        self.expr_cache: dict[ExprNode, str] = {}
        self.reuse_exprs = False
        self.in_initplan = False

    def push_table_scope(self, entries: Mapping[str, str | None]) -> dict[str, str | None] | None:
        """Layer `entries` onto the active visible-table scope and return the previous scope."""
        prev = self.table_scope
        self.table_scope = {**prev, **entries} if prev is not None else dict(entries)
        return prev

    def emit_literal(self, node: LitNode) -> str:
        """Render a non-inline `LitNode` (inline SQL by default; overridden for `$N` binding)."""
        return format_lit_node(node)

    def emit_param(self, node: ParamNode) -> str:
        """Render a `ParamNode` (forbidden by default; overridden by `SqlWriter`)."""
        _ = node
        raise ValueError(self.mode.param_error)

    def render_subquery(
        self,
        node: ExistsNode | InSubqueryNode | SubqueryNode,
        *,
        exists_mode: bool,
    ) -> str:
        """Render a subquery payload (policy SQL by default; overridden by `SqlWriter`)."""
        _ = exists_mode
        if node.policy_sql is not None:
            return node.policy_sql
        return _compile_subquery_for_policy(node.payload)[0]

    def render_expr(
        self,
        expr: SupportsExprNode | ParamRefBase,
        *,
        parent_prec: int = 0,
        use_cache: bool = False,
    ) -> str:
        """Render an expression wrapper or `ExprNode` in this rendering context."""
        return render_expr_node(self, unwrap_expr_node(expr), parent_prec, use_cache=use_cache)


def _format_frame_bound(ctx: ExprRenderCtx, bound: object) -> str:
    if isinstance(bound, FrameBoundKind):
        return FRAME_BOUND_SQL[bound]
    if not isinstance(bound, tuple) or len(bound) != 2:
        raise QueryBuildError(f"Invalid window frame bound: {bound!r}")
    offset, direction = bound
    dir_kw = "PRECEDING" if direction is FrameOffsetDir.PRECEDING else "FOLLOWING"
    if isinstance(offset, int) and not isinstance(offset, bool):
        return f"{offset} {dir_kw}"
    for typ, pg_t in ((timedelta, "interval"), (Decimal, "numeric"), (float, "float8")):
        if isinstance(offset, typ):
            return f"{ctx.emit_literal(LitNode(value=offset, pg_type=pg_t))} {dir_kw}"
    return f"{offset} {dir_kw}"


def format_window_frame(ctx: ExprRenderCtx, frame: WindowFrame) -> str:
    """Render a typed `WindowFrame` into canonical PostgreSQL SQL."""
    unit_kw = frame.units.value.upper()
    start_sql = _format_frame_bound(ctx, frame.start)
    if frame.end is None:
        return f"{unit_kw} {start_sql}"
    return f"{unit_kw} BETWEEN {start_sql} AND {_format_frame_bound(ctx, frame.end)}"


def format_order_spec(ctx: ExprRenderCtx, spec: OrderSpec, *, use_cache: bool = False) -> str:
    """Render an `OrderSpec` (`expr ASC|DESC [NULLS FIRST|LAST]`)."""
    expr_sql = ctx.render_expr(spec.expr, use_cache=use_cache)
    direction = "DESC" if spec.descending else "ASC"
    nulls = " NULLS FIRST" if spec.nulls_first else (" NULLS LAST" if spec.nulls_last else "")
    return f"{expr_sql} {direction}{nulls}"


def _join_orders(ctx: ExprRenderCtx, items: tuple[OrderSpec, ...]) -> str:
    return ", ".join(format_order_spec(ctx, o) for o in items)


def _check_col_scope(ctx: ExprRenderCtx, node: ColNode, tbl: str, mapped: str) -> None:
    scope = ctx.table_scope
    if scope is None:
        return
    if mapped not in scope:
        raise QueryBuildError(
            f"Column '{tbl}.{node.name}' belongs to a table that is not part of this statement. "
            "Join the table, or use pgd.exists(...)."
        )
    visible_schema = scope[mapped]
    if node.schema is not None and visible_schema != node.schema:
        vis_desc = f"{visible_schema}.{mapped}" if visible_schema else mapped
        raise QueryBuildError(
            f"Column '{node.schema}.{tbl}.{node.name}' is hidden by '{vis_desc}'. "
            "Use Table.alias(...) for one of the two."
        )


def _emit_col(ctx: ExprRenderCtx, node: ColNode, _parent_prec: int) -> str:
    ident = ctx.mode.quote_ident
    col_sql = ident(node.name)
    tbl = node.table
    if tbl is not None:
        mapped = ctx.alias_remap.get(tbl, tbl) if ctx.alias_remap else tbl
        _check_col_scope(ctx, node, tbl, mapped)
        if ctx.qualify_cols or mapped != tbl:
            return f"{ident(mapped)}.{col_sql}"
    return col_sql


def _emit_lit(ctx: ExprRenderCtx, node: LitNode, _parent_prec: int) -> str:
    if node.is_null_lit and node.value is None and node.pg_type is None:
        return "NULL"
    if node.is_inline:
        return format_lit_node(node)
    return ctx.emit_literal(node)


def _emit_param(ctx: ExprRenderCtx, node: ParamNode, _parent_prec: int) -> str:
    return ctx.emit_param(node)


def _emit_unary(ctx: ExprRenderCtx, node: UnaryOpNode, parent_prec: int) -> str:
    op = node.op.upper()
    if op == "NOT":
        if ctx.mode.ddl_style:
            inner = render_expr_node(ctx, node.operand, Prec.NOT)
            sql = (
                f"NOT {inner}"
                if inner.startswith("(") and inner.endswith(")")
                else f"NOT ({inner})"
            )
        else:
            sql = f"NOT ({render_expr_node(ctx, node.operand)})"
        return maybe_paren(sql, Prec.NOT, parent_prec)
    if op == "-":
        inner = render_expr_node(ctx, node.operand, Prec.COLLATE)
        sql = f"-({inner})" if inner.startswith("-") else f"-{inner}"
        return maybe_paren(sql, Prec.COLLATE, parent_prec)
    return maybe_paren(
        f"{node.op} {render_expr_node(ctx, node.operand, Prec.COLLATE)}",
        Prec.COLLATE,
        parent_prec,
    )


_LIKE_OP_MAP: dict[tuple[bool, bool], str] = {
    (False, False): "~~",
    (False, True): "!~~",
    (True, False): "~~*",
    (True, True): "!~~*",
}


def _fmt_op(ctx: ExprRenderCtx, op: str, op_schema: str | None) -> str:
    return f"OPERATOR({ctx.mode.quote_ident(op_schema)}.{op})" if op_schema else op


def _emit_binary(ctx: ExprRenderCtx, node: BinaryOpNode, parent_prec: int) -> str:
    prec = Prec.OTHER if node.op_schema else BINOP_PREC.get(node.op, Prec.OTHER)
    left_prec = prec + 1 if node.op in NON_ASSOC_BINOPS else prec
    lhs = render_expr_node(ctx, node.left, left_prec)
    rhs = render_expr_node(ctx, node.right, prec + 1)
    return maybe_paren(f"{lhs} {_fmt_op(ctx, node.op, node.op_schema)} {rhs}", prec, parent_prec)


def _wrap_bool_term(item: ExprNode, sql: str) -> str:
    if isinstance(item, _UNWRAPPED_BOOL_TERMS) or (sql.startswith("(") and sql.endswith(")")):
        return sql
    return f"({sql})"


def _emit_bool_combine(ctx: ExprRenderCtx, node: BoolCombineNode, parent_prec: int) -> str:
    op = node.op.upper()
    prec = BINOP_PREC.get(op, Prec.AND)
    if ctx.mode.ddl_style:
        parts = [_wrap_bool_term(it, render_expr_node(ctx, it, prec)) for it in node.items]
    else:
        parts = [render_expr_node(ctx, it, prec) for it in node.items]
    return maybe_paren(f" {op} ".join(parts), prec, parent_prec)


def _emit_compare(ctx: ExprRenderCtx, node: CompareNode, parent_prec: int) -> str:
    op = "<>" if node.op == "!=" else node.op
    prec = Prec.OTHER if node.op_schema else Prec.COMPARE
    lhs = render_expr_node(ctx, node.left, prec + 1)
    rhs = render_expr_node(ctx, node.right, prec + 1)
    return maybe_paren(f"{lhs} {_fmt_op(ctx, op, node.op_schema)} {rhs}", prec, parent_prec)


def _emit_tuple_in_any(ctx: ExprRenderCtx, node: InAnyNode, parent_prec: int) -> str:
    assert isinstance(node.left, TupleNode) and isinstance(node.right, TupleNode)
    arr_parts: list[str] = []
    for arr_node in node.right.items:
        arr_sql = render_expr_node(ctx, arr_node)
        if not ctx.mode.inline_literals and (arr_pg := arr_node.node_pg_type()) is not None:
            arr_sql = f"cast({arr_sql} AS {PgType.parse(arr_pg).sql})"
        arr_parts.append(arr_sql)
    unnest_sql = f"unnest({', '.join(arr_parts)})"
    if not node.negated and not node.item_op_schemas:
        lhs_sql = render_expr_node(ctx, node.left, Prec.COMPARE + 1)
        sql = " ".join((lhs_sql, "IN (SELECT * FROM", f"{unnest_sql})"))
        return maybe_paren(sql, Prec.COMPARE, parent_prec)
    cols_s = ", ".join(f"_c{i}" for i in range(len(node.left.items)))
    conds: list[str] = []
    for idx, lhs_item in enumerate(node.left.items):
        sch = node.item_op_schemas[idx] if idx < len(node.item_op_schemas) else None
        prec_i = Prec.OTHER if sch else Prec.COMPARE
        lhs_i = render_expr_node(ctx, lhs_item, prec_i + 1)
        conds.append(f"{lhs_i} {_fmt_op(ctx, '=', sch)} _pgd_tup._c{idx}")
    kw = "NOT EXISTS" if node.negated else "EXISTS"
    sub = " ".join(
        ("SELECT 1 FROM", unnest_sql, f"AS _pgd_tup({cols_s})", "WHERE", " AND ".join(conds))
    )
    return maybe_paren(f"{kw} ({sub})", Prec.COMPARE, parent_prec)


def _emit_in_any(ctx: ExprRenderCtx, node: InAnyNode, parent_prec: int) -> str:
    if isinstance(node.left, TupleNode) and isinstance(node.right, TupleNode):
        return _emit_tuple_in_any(ctx, node, parent_prec)
    mode = ctx.mode
    base_op = "<>" if node.negated else "="
    quant = "ALL" if node.negated else "ANY"
    op = f"{_fmt_op(ctx, base_op, node.op_schema)} {quant}"
    prec = Prec.OTHER if node.op_schema else Prec.COMPARE
    lhs = render_expr_node(ctx, node.left, prec + 1)
    rhs = render_expr_node(ctx, node.right)
    if not mode.inline_literals and (rhs_pg := node.right.node_pg_type()) is not None:
        pg_info = PgType.parse(rhs_pg)
        if pg_info.oid == 0 or rhs_pg.startswith("custom:"):
            rhs = f"cast({rhs} AS {pg_info.sql})"
    sp = " " if mode.ddl_style else ""
    return maybe_paren(f"{lhs} {op}{sp}({rhs})", prec, parent_prec)


def _emit_between(ctx: ExprRenderCtx, node: BetweenNode, parent_prec: int) -> str:
    if node.op_schema:
        ex = render_expr_node(ctx, node.expr, Prec.OTHER + 1)
        lo = render_expr_node(ctx, node.low, Prec.OTHER + 1)
        hi = render_expr_node(ctx, node.high, Prec.OTHER + 1)
        ge = _fmt_op(ctx, ">=", node.op_schema)
        le = _fmt_op(ctx, "<=", node.op_schema)
        inner = f"{ex} {ge} {lo} AND {ex} {le} {hi}"
        if node.negated:
            return maybe_paren(f"NOT ({inner})", Prec.NOT, parent_prec)
        return maybe_paren(inner, Prec.AND, parent_prec)
    kw = "NOT BETWEEN" if node.negated else "BETWEEN"
    ex = render_expr_node(ctx, node.expr, Prec.COMPARE)
    lo = render_expr_node(ctx, node.low, Prec.COMPARE)
    hi = render_expr_node(ctx, node.high, Prec.COMPARE)
    return maybe_paren(f"{ex} {kw} {lo} AND {hi}", Prec.BETWEEN_LIKE, parent_prec)


def _emit_like(ctx: ExprRenderCtx, node: LikeNode, parent_prec: int) -> str:
    if node.op_schema:
        op = _fmt_op(ctx, _LIKE_OP_MAP[(node.ilike, node.negated)], node.op_schema)
        lhs = render_expr_node(ctx, node.expr, Prec.OTHER)
        pat = render_expr_node(ctx, node.pattern, Prec.OTHER + 1)
        if node.escape is not None:
            pat = f"like_escape({pat}, {render_expr_node(ctx, node.escape)})"
        return maybe_paren(f"{lhs} {op} {pat}", Prec.OTHER, parent_prec)
    base = "ILIKE" if node.ilike else "LIKE"
    kw = f"NOT {base}" if node.negated else base
    lhs = render_expr_node(ctx, node.expr, Prec.COMPARE)
    pat = render_expr_node(ctx, node.pattern, Prec.COMPARE)
    sql = f"{lhs} {kw} {pat}"
    if node.escape is not None:
        sql += f" ESCAPE {render_expr_node(ctx, node.escape, Prec.COMPARE)}"
    return maybe_paren(sql, Prec.BETWEEN_LIKE, parent_prec)


def _emit_is_null(ctx: ExprRenderCtx, node: IsNullNode, parent_prec: int) -> str:
    kw = "IS NOT NULL" if node.negated else "IS NULL"
    return maybe_paren(
        f"{render_expr_node(ctx, node.expr, Prec.IS + 1)} {kw}", Prec.IS, parent_prec
    )


def _emit_is_bool(ctx: ExprRenderCtx, node: IsBoolNode, parent_prec: int) -> str:
    val_kw = "TRUE" if node.value else "FALSE"
    kw = f"IS NOT {val_kw}" if node.negated else f"IS {val_kw}"
    return maybe_paren(
        f"{render_expr_node(ctx, node.expr, Prec.IS + 1)} {kw}", Prec.IS, parent_prec
    )


def _emit_is_distinct(ctx: ExprRenderCtx, node: IsDistinctNode, parent_prec: int) -> str:
    kw = "IS NOT DISTINCT FROM" if node.negated else "IS DISTINCT FROM"
    lhs = render_expr_node(ctx, node.left, Prec.IS + 1)
    rhs = render_expr_node(ctx, node.right, Prec.IS + 1)
    return maybe_paren(f"{lhs} {kw} {rhs}", Prec.IS, parent_prec)


def _has_agg_window_clause(node: FuncNode) -> bool:
    return bool(
        node.is_aggregate
        or node.is_window
        or node.distinct
        or node.order_by
        or node.within_group
        or node.star
    )


def _emit_func(ctx: ExprRenderCtx, node: FuncNode, _parent_prec: int) -> str:
    mode = ctx.mode
    if mode.ddl_style and _has_agg_window_clause(node):
        raise ValueError("DDL/policy expressions cannot contain window and aggregate clauses")
    if node.niladic:
        return node.name if mode.ddl_style else node.name.upper()
    fn_name = f'"{node.name}"' if node.name.lower() in _QUOTED_FUNC_KEYWORDS else node.name
    if node.star:
        call = f"{fn_name}(*)"
    else:
        ident = mode.quote_ident
        distinct_s = "DISTINCT " if node.distinct else ""
        parts = [render_expr_node(ctx, a) for a in node.args]
        parts.extend(f"{ident(k)} => {render_expr_node(ctx, v)}" for k, v in node.named_args)
        order_s = f" ORDER BY {_join_orders(ctx, node.order_by)}" if node.order_by else ""
        call = f"{fn_name}({distinct_s}{', '.join(parts)}{order_s})"
    if node.within_group:
        call += f" WITHIN GROUP (ORDER BY {_join_orders(ctx, node.within_group)})"
    return call


def _emit_subscript(ctx: ExprRenderCtx, node: SubscriptNode, _parent_prec: int) -> str:
    base = render_expr_node(ctx, node.expr, Prec.SUBSCRIPT)
    if not isinstance(node.expr, ColNode) and not (base.startswith("(") and base.endswith(")")):
        base = f"({base})"
    if node.is_slice:
        lo = render_expr_node(ctx, node.index) if node.index is not None else ""
        hi = render_expr_node(ctx, node.upper) if node.upper is not None else ""
        return f"{base}[{lo}:{hi}]"
    assert node.index is not None
    return f"{base}[{render_expr_node(ctx, node.index)}]"


def _emit_filter(ctx: ExprRenderCtx, node: FilterNode, _parent_prec: int) -> str:
    return (
        f"{render_expr_node(ctx, node.agg)} FILTER (WHERE {render_expr_node(ctx, node.predicate)})"
    )


def _emit_window(ctx: ExprRenderCtx, node: WindowNode, _parent_prec: int) -> str:
    clauses: list[str] = []
    if node.partition_by:
        clauses.append(
            f"PARTITION BY {', '.join(render_expr_node(ctx, p) for p in node.partition_by)}"
        )
    if node.order_by:
        clauses.append(f"ORDER BY {_join_orders(ctx, node.order_by)}")
    if isinstance(node.frame, WindowFrame):
        clauses.append(format_window_frame(ctx, node.frame))
    return f"{render_expr_node(ctx, node.expr)} OVER ({' '.join(clauses)})"


def _emit_cast(ctx: ExprRenderCtx, node: CastNode, _parent_prec: int) -> str:
    return f"cast({render_expr_node(ctx, node.expr)} AS {PgType.parse(node.pg_type).sql})"


def _emit_extract(ctx: ExprRenderCtx, node: ExtractNode, _parent_prec: int) -> str:
    return f"extract({node.field.value} FROM {render_expr_node(ctx, node.expr)})"


def _emit_case(ctx: ExprRenderCtx, node: CaseNode, _parent_prec: int) -> str:
    parts = [
        "CASE",
        *(
            f"WHEN {render_expr_node(ctx, c)} THEN {render_expr_node(ctx, r)}"
            for c, r in node.whens
        ),
    ]
    if node.else_expr is not None:
        parts.append(f"ELSE {render_expr_node(ctx, node.else_expr)}")
    return " ".join([*parts, "END"])


def _emit_tuple(ctx: ExprRenderCtx, node: TupleNode, _parent_prec: int) -> str:
    return f"({', '.join(render_expr_node(ctx, it) for it in node.items)})"


def _emit_collate(ctx: ExprRenderCtx, node: CollateNode, parent_prec: int) -> str:
    inner = render_expr_node(ctx, node.expr, Prec.COLLATE)
    q_fn = quote_ident if ctx.mode.ddl_style else ctx.mode.quote_ident
    coll = format_collation(node.collation, quote_fn=q_fn)
    return maybe_paren(f"{inner} COLLATE {coll}", Prec.COLLATE, parent_prec)


def _emit_at_tz(ctx: ExprRenderCtx, node: AtTimeZoneNode, parent_prec: int) -> str:
    lhs = render_expr_node(ctx, node.expr, Prec.EXP)
    rhs = render_expr_node(ctx, node.tz, Prec.EXP)
    return maybe_paren(f"{lhs} AT TIME ZONE {rhs}", Prec.AT_TIME_ZONE, parent_prec)


def _emit_excluded(ctx: ExprRenderCtx, node: ExcludedNode, _parent_prec: int) -> str:
    return f"EXCLUDED.{ctx.mode.quote_ident(node.name)}"


def _emit_old_new(ctx: ExprRenderCtx, node: OldNewNode, _parent_prec: int) -> str:
    return f"{node.qualifier}.{ctx.mode.quote_ident(node.name)}"


def _emit_currval(ctx: ExprRenderCtx, node: CurrvalNode, _parent_prec: int) -> str:
    schema = node.schema or ctx.search_path or "public"
    seq_arg = quote_literal(f"{schema}.{node.table}")
    return f"currval(pg_get_serial_sequence({seq_arg}, {quote_literal(node.column)}))"


def _emit_exists(ctx: ExprRenderCtx, node: ExistsNode, parent_prec: int) -> str:
    sub_sql = ctx.render_subquery(node, exists_mode=True)
    kw = "NOT EXISTS" if node.negated else "EXISTS"
    return maybe_paren(f"{kw} ({sub_sql})", Prec.COMPARE, parent_prec)


def _emit_in_subquery(ctx: ExprRenderCtx, node: InSubqueryNode, parent_prec: int) -> str:
    lhs = render_expr_node(ctx, node.left, Prec.COMPARE + 1)
    sub_sql = ctx.render_subquery(node, exists_mode=False)
    kw = "NOT IN" if node.negated else "IN"
    return maybe_paren(f"{lhs} {kw} ({sub_sql})", Prec.COMPARE, parent_prec)


def _emit_subquery(ctx: ExprRenderCtx, node: SubqueryNode, _parent_prec: int) -> str:
    return f"({ctx.render_subquery(node, exists_mode=False)})"


_EXPR_DISPATCH: dict[type[ExprNode], Callable[..., str]] = {
    ColNode: _emit_col,
    LitNode: _emit_lit,
    ParamNode: _emit_param,
    UnaryOpNode: _emit_unary,
    BinaryOpNode: _emit_binary,
    BoolCombineNode: _emit_bool_combine,
    CompareNode: _emit_compare,
    InAnyNode: _emit_in_any,
    BetweenNode: _emit_between,
    LikeNode: _emit_like,
    IsNullNode: _emit_is_null,
    IsBoolNode: _emit_is_bool,
    IsDistinctNode: _emit_is_distinct,
    FuncNode: _emit_func,
    SubscriptNode: _emit_subscript,
    FilterNode: _emit_filter,
    WindowNode: _emit_window,
    CastNode: _emit_cast,
    ExtractNode: _emit_extract,
    CaseNode: _emit_case,
    TupleNode: _emit_tuple,
    CollateNode: _emit_collate,
    AtTimeZoneNode: _emit_at_tz,
    ExcludedNode: _emit_excluded,
    OldNewNode: _emit_old_new,
    CurrvalNode: _emit_currval,
    ExistsNode: _emit_exists,
    InSubqueryNode: _emit_in_subquery,
    SubqueryNode: _emit_subquery,
}


def _is_current_setting_expr(node: ExprNode) -> bool:
    if isinstance(node, FuncNode):
        if node.name == "current_setting":
            return True
        if node.name == "nullif" and len(node.args) == 2:
            return _is_current_setting_expr(node.args[0])
    if isinstance(node, CastNode):
        return _is_current_setting_expr(node.expr)
    return False


def _render_initplan(ctx: ExprRenderCtx, node: ExprNode) -> str:
    ctx.in_initplan = True
    try:
        inner = render_expr_node(ctx, node, 0)
    finally:
        ctx.in_initplan = False
    return f"(SELECT {inner})"


def _render_cached(ctx: ExprRenderCtx, node: ExprNode, parent_prec: int) -> str:
    try:
        cached = ctx.expr_cache.get(node)
    except TypeError as exc:
        raise QueryBuildError(
            "Expression contains an unhashable literal value and cannot be reused across "
            "SELECT / GROUP BY / ORDER BY / DISTINCT ON; bind it via a typed parameter or alias."
        ) from exc
    if cached is not None:
        return maybe_paren(cached, node_prec(node), parent_prec)
    rendered = render_expr_node(ctx, node, 0, _skip_cache=True)
    ctx.expr_cache[node] = rendered
    return maybe_paren(rendered, node_prec(node), parent_prec)


def render_expr_node(
    ctx: ExprRenderCtx,
    node: ExprNode,
    parent_prec: int = 0,
    *,
    use_cache: bool = False,
    _skip_cache: bool = False,
) -> str:
    """Render an `ExprNode` tree into canonical PostgreSQL SQL under `ctx.mode`."""
    if (
        not _skip_cache
        and (use_cache or ctx.reuse_exprs)
        and not isinstance(node, (ColNode, LitNode, ParamNode))
    ):
        return _render_cached(ctx, node, parent_prec)
    mode = ctx.mode
    nt = type(node)
    if mode.forbidden and (msg := mode.forbidden.get(nt)) is not None:
        raise ValueError(msg)
    if mode.wrap_current_setting and not ctx.in_initplan and _is_current_setting_expr(node):
        return _render_initplan(ctx, node)
    emitter = _EXPR_DISPATCH.get(nt)
    if emitter is None:
        raise TypeError(f"Unsupported ExprNode: {nt.__name__}")
    return emitter(ctx, node, parent_prec)


_DDL_CTX = ExprRenderCtx(mode=DDL_MODE)


def to_ddl_sql(node: ExprNode) -> str:
    """Compile an `ExprNode` to deterministic unqualified PostgreSQL DDL SQL."""
    return _DDL_CTX.render_expr(node)


def to_policy_sql(node: ExprNode) -> str:
    """Compile an `ExprNode` to deterministic PostgreSQL RLS policy SQL."""
    return ExprRenderCtx(mode=POLICY_MODE).render_expr(node)


def _walk_nodes(node: ExprNode) -> list[ExprNode]:
    out: list[ExprNode] = []
    stack: list[ExprNode] = [node]
    while stack:
        cur = stack.pop()
        out.append(cur)
        children = cur.children()
        if children:
            stack.extend(reversed(children))
    return out


def policy_subqueries(node: ExprNode) -> tuple[PolicySubqueryCheck, ...]:
    checks: list[PolicySubqueryCheck] = []
    for sub in _walk_nodes(node):
        if isinstance(sub, (ExistsNode, InSubqueryNode, SubqueryNode)):
            if sub.policy_checks:
                checks.extend(sub.policy_checks)
            elif sub.payload is not None:
                checks.extend(_compile_subquery_for_policy(sub.payload)[1])
    return tuple(checks)


def collect_subquery_nodes(
    node: ExprNode,
) -> tuple[ExistsNode | InSubqueryNode | SubqueryNode, ...]:
    """Collect distinct `ExistsNode`/`InSubqueryNode`/`SubqueryNode` nodes in pre-order."""
    out: list[ExistsNode | InSubqueryNode | SubqueryNode] = []
    for sub in _walk_nodes(node):
        if isinstance(sub, (ExistsNode, InSubqueryNode, SubqueryNode)) and sub not in out:
            out.append(sub)
    return tuple(out)


def contains_aggregate(node: ExprNode) -> bool:
    return any(
        (isinstance(n, FuncNode) and n.is_aggregate) or isinstance(n, FilterNode)
        for n in _walk_nodes(node)
    )


def contains_window(node: ExprNode) -> bool:
    return any(
        isinstance(n, WindowNode) or (isinstance(n, FuncNode) and n.is_window)
        for n in _walk_nodes(node)
    )


def referenced_col_names(node: ExprNode) -> frozenset[str]:
    return frozenset(n.name for n in _walk_nodes(node) if isinstance(n, ColNode))
