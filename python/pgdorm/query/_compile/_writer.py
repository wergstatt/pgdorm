"""Canonical PostgreSQL 18/19 SQL expression & clause writer (`SqlWriter`)."""

import contextlib
from collections.abc import Callable, Mapping
from datetime import timedelta
from decimal import Decimal

from pgdorm.enums import FrameBoundKind, FrameOffsetDir
from pgdorm.model import (
    BetweenNode,
    BinaryOpNode,
    BoolCombineNode,
    CaseNode,
    CastNode,
    ColNode,
    CompareNode,
    CurrvalNode,
    ExistsNode,
    ExprNode,
    FuncNode,
    InAnyNode,
    InSubqueryNode,
    IsBoolNode,
    IsDistinctNode,
    IsNullNode,
    LikeNode,
    LitNode,
    OrderSpec,
    ParamNode,
    PgType,
    QueryBuildError,
    SlotBinder,
    SubqueryNode,
    Table,
    TableAlias,
    TableInfo,
    TypeTable,
    TypeTableAlias,
    UnaryOpNode,
    WindowFrame,
    WindowNode,
)
from pgdorm.query._clauses import qual_ident, quote_ident, quote_sql_str, raise_value_error
from pgdorm.query._compile._bind import coerce_bind_value
from pgdorm.query._compile._writer_helpers import (
    BINOP_PREC,
    FRAME_BOUND_SQL,
    emit_simple_nodes,
    format_inline_lit,
    indent_sql,
    maybe_paren,
    unwrap_expr_node,
)


class SqlWriter:
    """Deterministic PG 18/19 SQL writer with bind-parameter tracking and slot reuse."""

    __slots__ = (
        "alias_remap",
        "bound_values",
        "custom_tags",
        "expr_cache",
        "forbid_params",
        "inline_literals",
        "is_template",
        "param_binders",
        "param_names",
        "param_oids",
        "param_types",
        "params",
        "qualify_cols",
        "requires_pg19",
        "reuse_exprs",
        "search_path",
        "subquery_renderer",
    )

    def __init__(
        self,
        *,
        search_path: str | None = None,
        qualify_cols: bool = False,
        is_template: bool = False,
        bound_values: Mapping[str, object] | None = None,
        alias_remap: Mapping[str, str] | None = None,
        subquery_renderer: Callable[[SqlWriter, object, bool], str] | None = None,
        inline_literals: bool = False,
        forbid_params: bool = False,
    ) -> None:
        self.search_path = search_path
        self.qualify_cols = qualify_cols
        self.is_template = is_template
        self.bound_values = bound_values
        self.alias_remap: dict[str, str] = dict(alias_remap) if alias_remap else {}
        self.subquery_renderer = subquery_renderer
        self.inline_literals = inline_literals
        self.forbid_params = forbid_params
        self.params: list[object] = []
        self.param_types: list[str] = []
        self.param_oids: list[int] = []
        self.param_names: list[str] = []
        self.param_binders: list[SlotBinder | None] = []
        self.custom_tags: list[str] = []
        self.expr_cache: dict[object, str] = {}
        self.reuse_exprs = False
        self.requires_pg19 = False

    def bind_value(
        self,
        value: object,
        pg_type: str | None,
        *,
        context: str | None = None,
        param_name: str = "",
        binder: SlotBinder | None = None,
    ) -> str:
        """Bind a value (or template slot) and return its `$N` placeholder."""
        if self.inline_literals and not param_name:
            return format_inline_lit(value)
        if self.is_template:
            raw_pg = pg_type or "text"
            if raw_pg.startswith("custom:"):
                self.custom_tags.append(raw_pg)
            pg_info = PgType.parse(raw_pg)
            self.params.append(None)
            self.param_types.append(pg_info.sql)
            self.param_oids.append(pg_info.oid)
            self.param_names.append(param_name)
            self.param_binders.append(binder)
            return f"${len(self.params)}"
        actual = binder.bind(value) if binder is not None else value
        coerced, pg_info, custom_tag = coerce_bind_value(actual, pg_type, context=context)
        if custom_tag is not None:
            self.custom_tags.append(custom_tag)
        self.params.append(coerced)
        self.param_types.append(pg_info.sql)
        self.param_oids.append(pg_info.oid)
        self.param_names.append(param_name)
        self.param_binders.append(binder)
        return f"${len(self.params)}"

    def bind_prevalidated(
        self, value: object, pg_info: PgType, *, custom_tag: str | None = None
    ) -> str:
        """Bind an already-validated value with pre-parsed `PgType` in O(1)."""
        if custom_tag is not None:
            self.custom_tags.append(custom_tag)
        self.params.append(value)
        self.param_types.append(pg_info.sql)
        self.param_oids.append(pg_info.oid)
        self.param_names.append("")
        self.param_binders.append(None)
        return f"${len(self.params)}"

    def format_table_ref(self, tbl: type[Table | TypeTable] | TableAlias | TypeTableAlias) -> str:
        """Format `[schema.]table [AS alias]` respecting `temp=`, schema, and `search_path`."""
        alias_name: str | None = None
        if isinstance(tbl, (TableAlias, TypeTableAlias)):
            alias_name = tbl.__pg_alias__
            base = tbl.__pg_table_cls__
        else:
            base = tbl
        meta = TableInfo.of(base)
        tname = meta.table or base.__name__.lower()
        schema = "pg_temp" if meta.temp_mode is not None else (meta.schema or self.search_path)
        sql = qual_ident(schema, tname)
        return f"{sql} AS {quote_ident(alias_name)}" if alias_name else sql

    def render_expr(
        self,
        expr: object,
        *,
        parent_prec: int = 0,
        right_side: bool = False,
        use_cache: bool = False,
    ) -> str:
        """Render an `ExprBase`, `ColBase`, `AliasedExpr`, or raw `ExprNode` into canonical SQL."""
        node = unwrap_expr_node(expr)
        can_cache = (use_cache or self.reuse_exprs) and not isinstance(
            node, (ColNode, LitNode, ParamNode)
        )
        if can_cache:
            try:
                cached = self.expr_cache.get(node)
            except TypeError:
                cached = None
                can_cache = False
            if cached is not None:
                return cached
        rendered = self._emit_node(node, parent_prec=parent_prec, right_side=right_side)
        if can_cache:
            with contextlib.suppress(TypeError):
                self.expr_cache[node] = rendered
        return rendered

    def _emit_node(self, node: ExprNode, *, parent_prec: int = 0, right_side: bool = False) -> str:
        if isinstance(node, BinaryOpNode):
            return self._emit_binary(node, parent_prec, right_side)
        if (handler := _NODE_DISPATCH.get(type(node))) is not None:
            return handler(self, node, parent_prec)
        if (simple := emit_simple_nodes(self, node)) is not None:
            return simple
        return self._emit_subquery_node(node, parent_prec)

    def _emit_in_any(self, node: InAnyNode, _parent_prec: int) -> str:
        op = "<> ALL" if node.negated else "= ANY"
        lhs = self.render_expr(node.left, parent_prec=50)
        rhs = self.render_expr(node.right)
        rhs_pg = (
            node.right.pg_type
            if isinstance(node.right, (ColNode, LitNode, ParamNode, CastNode, SubqueryNode))
            else None
        )
        if isinstance(rhs_pg, str):
            pg_info = PgType.parse(rhs_pg)
            if pg_info.oid == 0 or rhs_pg.startswith("custom:"):
                rhs = f"cast({rhs} AS {pg_info.sql})"
        return f"{lhs} {op}({rhs})"

    def _emit_is_null(self, node: IsNullNode, parent_prec: int) -> str:
        kw = "IS NOT NULL" if node.negated else "IS NULL"
        return maybe_paren(f"{self.render_expr(node.expr, parent_prec=40)} {kw}", 40, parent_prec)

    def _emit_is_distinct(self, node: IsDistinctNode, parent_prec: int) -> str:
        kw = "IS NOT DISTINCT FROM" if node.negated else "IS DISTINCT FROM"
        lhs, rhs = (
            self.render_expr(node.left, parent_prec=40),
            self.render_expr(node.right, parent_prec=40),
        )
        return maybe_paren(f"{lhs} {kw} {rhs}", 40, parent_prec)

    def _emit_subquery_node(self, node: ExprNode, parent_prec: int) -> str:
        if self.subquery_renderer is None:
            raise QueryBuildError("Subquery expression requires a query compiler renderer")
        prev_qual = self.qualify_cols
        self.qualify_cols = True
        try:
            if isinstance(node, ExistsNode):
                sub_sql = self.subquery_renderer(self, node.payload, True)
                kw = "NOT EXISTS" if node.negated else "EXISTS"
                return maybe_paren(f"{kw} (\n{indent_sql(sub_sql)}\n)", 50, parent_prec)
            if isinstance(node, InSubqueryNode):
                self.qualify_cols = prev_qual
                lhs = self.render_expr(node.left, parent_prec=50)
                self.qualify_cols = True
                sub_sql = self.subquery_renderer(self, node.payload, False)
                kw = "NOT IN" if node.negated else "IN"
                return maybe_paren(f"{lhs} {kw} (\n{indent_sql(sub_sql)}\n)", 50, parent_prec)
            if isinstance(node, SubqueryNode):
                sub_sql = self.subquery_renderer(self, node.payload, False)
                return f"(\n{indent_sql(sub_sql)}\n)"
        finally:
            self.qualify_cols = prev_qual
        raise TypeError(f"Unsupported ExprNode: {type(node).__name__}")

    def _emit_col(self, node: ColNode) -> str:
        col_sql = quote_ident(node.name)
        tbl = node.table
        if tbl is not None:
            mapped = self.alias_remap.get(tbl, tbl)
            if self.qualify_cols or mapped != tbl:
                return f"{quote_ident(mapped)}.{col_sql}"
        return col_sql

    def _emit_lit(self, node: LitNode) -> str:
        if node.is_null_lit and node.value is None and node.pg_type is None:
            return "NULL"
        if node.is_inline or self.inline_literals:
            return format_inline_lit(node.value)
        return self.bind_value(node.value, node.pg_type)

    def _emit_param(self, node: ParamNode) -> str:
        if self.forbid_params:
            raise_value_error("parameter slots ($N) are not valid in RLS policy expressions")
        binder = node.binder if isinstance(node.binder, SlotBinder) else None
        if self.is_template or self.bound_values is None:
            prev = self.is_template
            self.is_template = True
            try:
                return self.bind_value(None, node.pg_type, param_name=node.name, binder=binder)
            finally:
                self.is_template = prev
        if node.name not in self.bound_values:
            raise QueryBuildError(f"missing bind parameter {node.name!r}")
        val = self.bound_values[node.name]
        return self.bind_value(val, node.pg_type, param_name=node.name, binder=binder)

    def _emit_unary(self, node: UnaryOpNode, parent_prec: int) -> str:
        op = node.op.upper()
        if op == "NOT":
            return maybe_paren(f"NOT ({self.render_expr(node.operand)})", 30, parent_prec)
        if op == "-":
            if isinstance(node.operand, UnaryOpNode) and node.operand.op == "-":
                return f"-({self.render_expr(node.operand)})"
            return maybe_paren(
                f"-{self.render_expr(node.operand, parent_prec=90)}", 90, parent_prec
            )
        return f"{node.op} {self.render_expr(node.operand, parent_prec=90)}"

    def _emit_binary(self, node: BinaryOpNode, parent_prec: int, right_side: bool) -> str:
        prec = BINOP_PREC.get(node.op, 60)
        lhs = self.render_expr(node.left, parent_prec=prec, right_side=False)
        rhs = self.render_expr(node.right, parent_prec=prec, right_side=True)
        raw = f"{lhs} {node.op} {rhs}"
        is_non_assoc = right_side and prec == parent_prec and node.op in ("-", "/", "%")
        if prec < parent_prec or is_non_assoc:
            return f"({raw})"
        return raw

    def _emit_bool_combine(self, node: BoolCombineNode, parent_prec: int) -> str:
        op = node.op.upper()
        prec = BINOP_PREC.get(op, 20)
        return maybe_paren(
            f" {op} ".join(self.render_expr(it, parent_prec=prec) for it in node.items),
            prec,
            parent_prec,
        )

    def _emit_compare(self, node: CompareNode, parent_prec: int) -> str:
        op = "<>" if node.op == "!=" else node.op
        lhs, rhs = (
            self.render_expr(node.left, parent_prec=51),
            self.render_expr(node.right, parent_prec=51),
        )
        return maybe_paren(f"{lhs} {op} {rhs}", 50, parent_prec)

    def _emit_between(self, node: BetweenNode, parent_prec: int) -> str:
        kw = "NOT BETWEEN" if node.negated else "BETWEEN"
        e, lo, hi = (self.render_expr(x, parent_prec=50) for x in (node.expr, node.low, node.high))
        return maybe_paren(f"{e} {kw} {lo} AND {hi}", 45, parent_prec)

    def _emit_like(self, node: LikeNode, parent_prec: int) -> str:
        base = "ILIKE" if node.ilike else "LIKE"
        kw = f"NOT {base}" if node.negated else base
        lhs, pat = (
            self.render_expr(node.expr, parent_prec=50),
            self.render_expr(node.pattern, parent_prec=50),
        )
        sql = f"{lhs} {kw} {pat}"
        if node.escape is not None:
            sql += f" ESCAPE {self.render_expr(node.escape, parent_prec=50)}"
        return maybe_paren(sql, 45, parent_prec)

    def _emit_is_bool(self, node: IsBoolNode, parent_prec: int) -> str:
        val_kw = "TRUE" if node.value else "FALSE"
        kw = f"IS NOT {val_kw}" if node.negated else f"IS {val_kw}"
        return maybe_paren(f"{self.render_expr(node.expr, parent_prec=40)} {kw}", 40, parent_prec)

    def _join_orders(self, items: tuple[object, ...]) -> str:
        return ", ".join(self.write_order_spec(o) for o in items if isinstance(o, OrderSpec))

    def _emit_func(self, node: FuncNode) -> str:
        if node.niladic:
            return node.name.upper()
        if node.star:
            call = f"{node.name}(*)"
        else:
            distinct_s = "DISTINCT " if node.distinct else ""
            args_s = ", ".join(self.render_expr(a) for a in node.args)
            order_s = f" ORDER BY {self._join_orders(node.order_by)}" if node.order_by else ""
            call = f"{node.name}({distinct_s}{args_s}{order_s})"
        if node.within_group:
            call += f" WITHIN GROUP (ORDER BY {self._join_orders(node.within_group)})"
        return call

    def _emit_window(self, node: WindowNode) -> str:
        clauses: list[str] = []
        if node.partition_by:
            clauses.append(
                f"PARTITION BY {', '.join(self.render_expr(p) for p in node.partition_by)}"
            )
        if node.order_by:
            clauses.append(f"ORDER BY {self._join_orders(node.order_by)}")
        if isinstance(node.frame, WindowFrame):
            clauses.append(self.write_window_frame(node.frame))
        return f"{self.render_expr(node.expr)} OVER ({' '.join(clauses)})"

    def _emit_case(self, node: CaseNode) -> str:
        parts = [
            "CASE",
            *(f"WHEN {self.render_expr(c)} THEN {self.render_expr(r)}" for c, r in node.whens),
        ]
        if node.else_expr is not None:
            parts.append(f"ELSE {self.render_expr(node.else_expr)}")
        return " ".join([*parts, "END"])

    def _emit_currval(self, node: CurrvalNode) -> str:
        schema = node.schema or self.search_path or "public"
        seq_arg = quote_sql_str(f"{schema}.{node.table}")
        return f"currval(pg_get_serial_sequence({seq_arg}, {quote_sql_str(node.column)}))"

    def _format_frame_bound(self, bound: object) -> str:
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
                return f"{self.bind_value(offset, pg_t)} {dir_kw}"
        return f"{offset} {dir_kw}"

    def write_window_frame(self, frame: WindowFrame) -> str:
        """Render a typed `WindowFrame` into canonical SQL."""
        unit_kw, start_sql = frame.units.value.upper(), self._format_frame_bound(frame.start)
        if frame.end is None:
            return f"{unit_kw} {start_sql}"
        return f"{unit_kw} BETWEEN {start_sql} AND {self._format_frame_bound(frame.end)}"

    def write_order_spec(self, spec: OrderSpec, *, use_cache: bool = False) -> str:
        """Render an `OrderSpec` (`expr ASC|DESC [NULLS FIRST|LAST]`)."""
        expr_sql = self.render_expr(spec.expr, use_cache=use_cache)
        direction = "DESC" if spec.descending else "ASC"
        nulls = " NULLS FIRST" if spec.nulls_first else (" NULLS LAST" if spec.nulls_last else "")
        return f"{expr_sql} {direction}{nulls}"


type _NodeHandler = Callable[[SqlWriter, ExprNode, int], str]

_NODE_DISPATCH: dict[type[ExprNode], _NodeHandler] = {
    ColNode: lambda w, n, _p: w._emit_col(n),  # ty: ignore[invalid-argument-type]
    LitNode: lambda w, n, _p: w._emit_lit(n),  # ty: ignore[invalid-argument-type]
    ParamNode: lambda w, n, _p: w._emit_param(n),  # ty: ignore[invalid-argument-type]
    UnaryOpNode: lambda w, n, p: w._emit_unary(n, p),  # ty: ignore[invalid-argument-type]
    BoolCombineNode: lambda w, n, p: w._emit_bool_combine(n, p),  # ty: ignore[invalid-argument-type]
    CompareNode: lambda w, n, p: w._emit_compare(n, p),  # ty: ignore[invalid-argument-type]
    InAnyNode: lambda w, n, p: w._emit_in_any(n, p),  # ty: ignore[invalid-argument-type]
    BetweenNode: lambda w, n, p: w._emit_between(n, p),  # ty: ignore[invalid-argument-type]
    LikeNode: lambda w, n, p: w._emit_like(n, p),  # ty: ignore[invalid-argument-type]
    IsNullNode: lambda w, n, p: w._emit_is_null(n, p),  # ty: ignore[invalid-argument-type]
    IsBoolNode: lambda w, n, p: w._emit_is_bool(n, p),  # ty: ignore[invalid-argument-type]
    IsDistinctNode: lambda w, n, p: w._emit_is_distinct(n, p),  # ty: ignore[invalid-argument-type]
    FuncNode: lambda w, n, _p: w._emit_func(n),  # ty: ignore[invalid-argument-type]
    WindowNode: lambda w, n, _p: w._emit_window(n),  # ty: ignore[invalid-argument-type]
    CaseNode: lambda w, n, _p: w._emit_case(n),  # ty: ignore[invalid-argument-type]
    CurrvalNode: lambda w, n, _p: w._emit_currval(n),  # ty: ignore[invalid-argument-type]
}
