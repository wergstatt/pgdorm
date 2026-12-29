"""Canonical PostgreSQL 18/19 SQL expression & clause writer (`SqlWriter`)."""

import contextlib
from collections.abc import Callable, Mapping
from datetime import timedelta
from decimal import Decimal
from typing import Protocol

from pgdorm.enums import FrameBoundKind, FrameOffsetDir
from pgdorm.model import (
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
    EncodedJsonBytes,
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
    OldNewNode,
    OrderSpec,
    ParamNode,
    ParamRef,
    PgType,
    QueryBuildError,
    SlotBinder,
    SubqueryNode,
    SubscriptNode,
    Table,
    TableAlias,
    TableInfo,
    TableRowNode,
    TupleNode,
    TypeTable,
    TypeTableAlias,
    UnaryOpNode,
    UntypedParamRef,
    WindowFrame,
    WindowNode,
)
from pgdorm.query._clauses import qual_ident, quote_ident, quote_sql_str, raise_value_error
from pgdorm.query._compile._bind import coerce_bind_value

BINOP_PREC: dict[str, int] = {
    "OR": 10,
    "AND": 20,
    "=": 50,
    "<>": 50,
    "!=": 50,
    "<": 50,
    "<=": 50,
    ">": 50,
    ">=": 50,
    "||": 60,
    "->": 60,
    "->>": 60,
    "#?": 60,
    "?": 60,
    "?|": 60,
    "?&": 60,
    "+": 70,
    "-": 70,
    "*": 80,
    "/": 80,
    "%": 80,
    "^": 85,
}

_NON_ASSOC_BINOPS = frozenset({"=", "<>", "!=", "<", "<=", ">", ">="})
_ASSOC_BINOPS = frozenset({"||", "+", "*"})

FRAME_BOUND_SQL: dict[FrameBoundKind, str] = {
    FrameBoundKind.UNBOUNDED_PRECEDING: "UNBOUNDED PRECEDING",
    FrameBoundKind.CURRENT_ROW: "CURRENT ROW",
    FrameBoundKind.UNBOUNDED_FOLLOWING: "UNBOUNDED FOLLOWING",
}


def unwrap_expr_node(expr: object) -> ExprNode:
    """Unwrap an `ExprNode`, `ExprBase`, or `ParamRef` to its `ExprNode`."""
    if isinstance(expr, (ExprNode, ExprBase)):
        return expr.to_expr_node()
    if isinstance(expr, ParamRef):
        return ParamNode(name=expr.name, pg_type=expr.pg_type, binder=expr._slot_binder())
    if isinstance(expr, UntypedParamRef):
        return ParamNode(name=expr.name, pg_type="text")
    # coverage-boundary: callers pass typed Expr, ExprNode, or ParamRef
    raise TypeError(f"Expected Expr or ExprNode, got {type(expr).__name__}")  # pragma: no cover


def maybe_paren(sql: str, my_prec: int, parent_prec: int) -> str:
    """Parenthesize `sql` when its precedence is strictly lower than `parent_prec`."""
    return f"({sql})" if my_prec < parent_prec else sql


def format_inline_lit(value: object) -> str:
    """Format a Python scalar literal inline for DDL/policy SQL."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    if isinstance(value, EncodedJsonBytes):
        return f"{quote_sql_str(value.decode('utf-8'))}::jsonb"
    return quote_sql_str(str(value))


def indent_sql(sql: str, spaces: int = 2) -> str:
    """Indent every non-empty line of `sql` by `spaces` spaces."""
    pad = " " * spaces
    return "\n".join(f"{pad}{line}" if line else "" for line in sql.splitlines())


class _ExprWriterProto(Protocol):
    alias_remap: dict[str, str]

    def render_expr(
        self,
        expr: object,
        *,
        parent_prec: int = 0,
        use_cache: bool = False,
    ) -> str: ...


def _format_collation(collation: str) -> str:
    if len(collation) >= 2 and collation[0] == '"' and collation[-1] == '"':
        return collation
    if "." in collation:
        schema, name = collation.split(".", 1)
        return qual_ident(schema, name)
    return quote_ident(collation)


def _emit_filter(w: _ExprWriterProto, n: FilterNode) -> str:
    return f"{w.render_expr(n.agg)} FILTER (WHERE {w.render_expr(n.predicate)})"


def _emit_cast(w: _ExprWriterProto, n: CastNode) -> str:
    return f"cast({w.render_expr(n.expr)} AS {PgType.parse(n.pg_type).sql})"


def _emit_extract(w: _ExprWriterProto, n: ExtractNode) -> str:
    return f"extract({n.field.value} FROM {w.render_expr(n.expr)})"


def _emit_tuple(w: _ExprWriterProto, n: TupleNode) -> str:
    return f"({', '.join(w.render_expr(it) for it in n.items)})"


def _emit_table_row(w: _ExprWriterProto, n: TableRowNode) -> str:
    return quote_ident(w.alias_remap.get(n.table, n.table))


def _emit_excluded(_w: _ExprWriterProto, n: ExcludedNode) -> str:
    return f"EXCLUDED.{quote_ident(n.name)}"


def _emit_old_new(_w: _ExprWriterProto, n: OldNewNode) -> str:
    return f"{n.qualifier}.{quote_ident(n.name)}"


_SIMPLE_DISPATCH: dict[type[ExprNode], Callable[..., str]] = {
    FilterNode: _emit_filter,
    CastNode: _emit_cast,
    ExtractNode: _emit_extract,
    TupleNode: _emit_tuple,
    TableRowNode: _emit_table_row,
    ExcludedNode: _emit_excluded,
    OldNewNode: _emit_old_new,
}

_FIXED_NODE_PREC: dict[type[ExprNode], int] = {
    CompareNode: 50,
    InAnyNode: 50,
    ExistsNode: 50,
    InSubqueryNode: 50,
    BetweenNode: 45,
    LikeNode: 45,
    IsNullNode: 40,
    IsBoolNode: 40,
    IsDistinctNode: 40,
    AtTimeZoneNode: 65,
    CollateNode: 90,
}


def _node_prec(node: ExprNode) -> int:
    if (fixed := _FIXED_NODE_PREC.get(type(node))) is not None:
        return fixed
    if isinstance(node, BinaryOpNode):
        return BINOP_PREC.get(node.op, 60)
    if isinstance(node, BoolCombineNode):
        return BINOP_PREC.get(node.op.upper(), 20)
    if isinstance(node, UnaryOpNode):
        return 30 if node.op.upper() == "NOT" else 90
    return 100


def emit_simple_nodes(w: _ExprWriterProto, n: ExprNode) -> str | None:
    """Render single-expression leaf/wrapper AST nodes via static dispatch."""
    fn = _SIMPLE_DISPATCH.get(type(n))
    return fn(w, n) if fn is not None else None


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
        "param_raw_types",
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
        self.param_raw_types: list[str | None] = []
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
        if self.is_template and param_name:
            raw_pg = pg_type or "text"
            if raw_pg.startswith("custom:"):
                self.custom_tags.append(raw_pg)
            pg_info = PgType.parse(raw_pg)
            self.params.append(None)
            self.param_types.append(pg_info.sql)
            self.param_oids.append(pg_info.oid)
            self.param_names.append(param_name)
            self.param_raw_types.append(pg_type)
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
        self.param_raw_types.append(pg_type)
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
        self.param_raw_types.append(pg_info.canonical)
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
                return maybe_paren(cached, _node_prec(node), parent_prec)
        rendered = self._emit_node(node, parent_prec=0 if can_cache else parent_prec)
        if can_cache:
            with contextlib.suppress(TypeError):
                self.expr_cache[node] = rendered
            return maybe_paren(rendered, _node_prec(node), parent_prec)
        return rendered

    def _emit_node(self, node: ExprNode, *, parent_prec: int = 0) -> str:
        if (handler := _NODE_DISPATCH.get(type(node))) is not None:
            return handler(self, node, parent_prec)
        if (simple := emit_simple_nodes(self, node)) is not None:
            return simple
        raise TypeError(f"Unsupported ExprNode: {type(node).__name__}")

    def _emit_in_any(self, node: InAnyNode, parent_prec: int) -> str:
        op = "<> ALL" if node.negated else "= ANY"
        lhs = self.render_expr(node.left, parent_prec=51)
        rhs = self.render_expr(node.right)
        rhs_pg = node.right.node_pg_type()
        if rhs_pg is not None:
            pg_info = PgType.parse(rhs_pg)
            if pg_info.oid == 0 or rhs_pg.startswith("custom:"):
                rhs = f"cast({rhs} AS {pg_info.sql})"
        return maybe_paren(f"{lhs} {op}({rhs})", 50, parent_prec)

    def _emit_is_null(self, node: IsNullNode, parent_prec: int) -> str:
        kw = "IS NOT NULL" if node.negated else "IS NULL"
        return maybe_paren(f"{self.render_expr(node.expr, parent_prec=41)} {kw}", 40, parent_prec)

    def _emit_is_distinct(self, node: IsDistinctNode, parent_prec: int) -> str:
        kw = "IS NOT DISTINCT FROM" if node.negated else "IS DISTINCT FROM"
        lhs, rhs = (
            self.render_expr(node.left, parent_prec=41),
            self.render_expr(node.right, parent_prec=41),
        )
        return maybe_paren(f"{lhs} {kw} {rhs}", 40, parent_prec)

    def _emit_collate(self, node: CollateNode, parent_prec: int) -> str:
        inner = self.render_expr(node.expr, parent_prec=90)
        return maybe_paren(f"{inner} COLLATE {_format_collation(node.collation)}", 90, parent_prec)

    def _emit_at_tz(self, node: AtTimeZoneNode, parent_prec: int) -> str:
        lhs = self.render_expr(node.expr, parent_prec=85)
        rhs = self.render_expr(node.tz, parent_prec=85)
        return maybe_paren(f"{lhs} AT TIME ZONE {rhs}", 65, parent_prec)

    def _render_subquery_payload(self, payload: object, *, exists_mode: bool) -> str:
        if self.subquery_renderer is None:
            # coverage-boundary: unreachable; compiler always supplies renderer
            raise QueryBuildError(  # pragma: no cover
                "Subquery expression requires a query compiler renderer"
            )
        prev_qual = self.qualify_cols
        self.qualify_cols = True
        try:
            return self.subquery_renderer(self, payload, exists_mode)
        finally:
            self.qualify_cols = prev_qual

    def _emit_exists(self, node: ExistsNode, parent_prec: int) -> str:
        sub_sql = self._render_subquery_payload(node.payload, exists_mode=True)
        kw = "NOT EXISTS" if node.negated else "EXISTS"
        return maybe_paren(f"{kw} (\n{indent_sql(sub_sql)}\n)", 50, parent_prec)

    def _emit_in_subquery(self, node: InSubqueryNode, parent_prec: int) -> str:
        lhs = self.render_expr(node.left, parent_prec=51)
        sub_sql = self._render_subquery_payload(node.payload, exists_mode=False)
        kw = "NOT IN" if node.negated else "IN"
        return maybe_paren(f"{lhs} {kw} (\n{indent_sql(sub_sql)}\n)", 50, parent_prec)

    def _emit_subquery(self, node: SubqueryNode, _parent_prec: int) -> str:
        sub_sql = self._render_subquery_payload(node.payload, exists_mode=False)
        return f"(\n{indent_sql(sub_sql)}\n)"

    def _emit_col(self, node: ColNode, _parent_prec: int = 0) -> str:
        col_sql = quote_ident(node.name)
        tbl = node.table
        if tbl is not None:
            mapped = self.alias_remap.get(tbl, tbl)
            if self.qualify_cols or mapped != tbl:
                return f"{quote_ident(mapped)}.{col_sql}"
        return col_sql

    def _emit_lit(self, node: LitNode, _parent_prec: int = 0) -> str:
        if node.is_null_lit and node.value is None and node.pg_type is None:
            return "NULL"
        if node.is_inline or self.inline_literals:
            return format_inline_lit(node.value)
        return self.bind_value(node.value, node.pg_type)

    def _emit_param(self, node: ParamNode, _parent_prec: int = 0) -> str:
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
            inner = self.render_expr(node.operand, parent_prec=90)
            sql = f"-({inner})" if inner.startswith("-") else f"-{inner}"
            return maybe_paren(sql, 90, parent_prec)
        return maybe_paren(
            f"{node.op} {self.render_expr(node.operand, parent_prec=90)}", 90, parent_prec
        )

    def _emit_binary(self, node: BinaryOpNode, parent_prec: int) -> str:
        prec = BINOP_PREC.get(node.op, 60)
        needs_left_paren = node.op in _NON_ASSOC_BINOPS or (
            isinstance(node.left, BinaryOpNode)
            and BINOP_PREC.get(node.left.op, 60) == prec
            and (node.left.op != node.op or node.op not in _ASSOC_BINOPS)
        )
        left_prec = prec + 1 if needs_left_paren else prec
        lhs = self.render_expr(node.left, parent_prec=left_prec)
        rhs = self.render_expr(node.right, parent_prec=prec + 1)
        return maybe_paren(f"{lhs} {node.op} {rhs}", prec, parent_prec)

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
        return maybe_paren(f"{self.render_expr(node.expr, parent_prec=41)} {kw}", 40, parent_prec)

    def _join_orders(self, items: tuple[object, ...]) -> str:
        return ", ".join(self.write_order_spec(o) for o in items if isinstance(o, OrderSpec))

    def _emit_func(self, node: FuncNode, _parent_prec: int = 0) -> str:
        if node.niladic:
            return node.name.upper()
        if node.star:
            call = f"{node.name}(*)"
        else:
            distinct_s = "DISTINCT " if node.distinct else ""
            parts = [self.render_expr(a) for a in node.args]
            parts.extend(f"{quote_ident(k)} => {self.render_expr(v)}" for k, v in node.named_args)
            args_s = ", ".join(parts)
            order_s = f" ORDER BY {self._join_orders(node.order_by)}" if node.order_by else ""
            call = f"{node.name}({distinct_s}{args_s}{order_s})"
        if node.within_group:
            call += f" WITHIN GROUP (ORDER BY {self._join_orders(node.within_group)})"
        return call

    def _emit_subscript(self, node: SubscriptNode, _parent_prec: int = 0) -> str:
        base = self.render_expr(node.expr, parent_prec=95)
        if not isinstance(node.expr, ColNode) and not (base.startswith("(") and base.endswith(")")):
            base = f"({base})"
        if node.is_slice:
            lo = self.render_expr(node.index) if node.index is not None else ""
            hi = self.render_expr(node.upper) if node.upper is not None else ""
            return f"{base}[{lo}:{hi}]"
        assert node.index is not None
        return f"{base}[{self.render_expr(node.index)}]"

    def _emit_window(self, node: WindowNode, _parent_prec: int = 0) -> str:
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

    def _emit_case(self, node: CaseNode, _parent_prec: int = 0) -> str:
        parts = [
            "CASE",
            *(f"WHEN {self.render_expr(c)} THEN {self.render_expr(r)}" for c, r in node.whens),
        ]
        if node.else_expr is not None:
            parts.append(f"ELSE {self.render_expr(node.else_expr)}")
        return " ".join([*parts, "END"])

    def _emit_currval(self, node: CurrvalNode, _parent_prec: int = 0) -> str:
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


_NODE_DISPATCH: dict[type[ExprNode], Callable[..., str]] = {
    BinaryOpNode: SqlWriter._emit_binary,
    ColNode: SqlWriter._emit_col,
    LitNode: SqlWriter._emit_lit,
    ParamNode: SqlWriter._emit_param,
    UnaryOpNode: SqlWriter._emit_unary,
    BoolCombineNode: SqlWriter._emit_bool_combine,
    CompareNode: SqlWriter._emit_compare,
    InAnyNode: SqlWriter._emit_in_any,
    BetweenNode: SqlWriter._emit_between,
    LikeNode: SqlWriter._emit_like,
    IsNullNode: SqlWriter._emit_is_null,
    IsBoolNode: SqlWriter._emit_is_bool,
    IsDistinctNode: SqlWriter._emit_is_distinct,
    CollateNode: SqlWriter._emit_collate,
    AtTimeZoneNode: SqlWriter._emit_at_tz,
    FuncNode: SqlWriter._emit_func,
    WindowNode: SqlWriter._emit_window,
    CaseNode: SqlWriter._emit_case,
    CurrvalNode: SqlWriter._emit_currval,
    ExistsNode: SqlWriter._emit_exists,
    InSubqueryNode: SqlWriter._emit_in_subquery,
    SubqueryNode: SqlWriter._emit_subquery,
    SubscriptNode: SqlWriter._emit_subscript,
}
