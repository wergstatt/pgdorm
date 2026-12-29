"""Canonical PostgreSQL 18/19 DML SQL writer (`SqlWriter`) over the unified `ExprNode` renderer."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

from pgdorm.model import (
    ExistsNode,
    ExprBase,
    ExprNode,
    ExprRenderCtx,
    InSubqueryNode,
    LitNode,
    OrderSpec,
    ParamNode,
    ParamRefBase,
    PgType,
    QueryBuildError,
    RenderMode,
    SlotBinder,
    SubqueryNode,
    Table,
    TableAlias,
    TableInfo,
    TypeTable,
    TypeTableAlias,
    WindowFrame,
    format_lit_node,
    format_order_spec,
    format_window_frame,
    indent_sql,
    render_expr_node,
    unwrap_expr_node,
)
from pgdorm.query._ast import Executable
from pgdorm.query._clauses import qual_ident, quote_ident, raise_value_error
from pgdorm.query._compile._bind import coerce_bind_value

type StmtRenderer = Callable[[SqlWriter, Executable[object], bool], str]

_POLICY_PARAM_ERROR = "parameter slots ($N) are not valid in RLS policy expressions"

_DML_MODE = RenderMode(quote_ident=quote_ident)
_DML_INLINE_MODE = replace(_DML_MODE, inline_literals=True)
_DML_NO_PARAM_MODE = replace(_DML_MODE, param_error=_POLICY_PARAM_ERROR)
_DML_POLICY_SUBQ_MODE = replace(_DML_INLINE_MODE, param_error=_POLICY_PARAM_ERROR)

_MODE_TABLE: dict[tuple[bool, bool], RenderMode] = {
    (False, False): _DML_MODE,
    (True, False): _DML_INLINE_MODE,
    (False, True): _DML_NO_PARAM_MODE,
    (True, True): _DML_POLICY_SUBQ_MODE,
}


def format_inline_lit(value: object, pg_type: str | None = None) -> str:
    """Format a Python scalar literal inline using the unified PostgreSQL literal formatter."""
    return format_lit_node(LitNode(value=value, pg_type=pg_type))


class SqlWriter(ExprRenderCtx):
    """Deterministic PG 18/19 SQL writer with bind-parameter tracking and slot reuse."""

    __slots__ = (
        "allow_seq_scan",
        "bound_values",
        "check_table_scope",
        "custom_tags",
        "forbid_params",
        "inline_literals",
        "is_template",
        "param_binders",
        "param_names",
        "param_oids",
        "param_raw_types",
        "param_types",
        "params",
        "requires_pg19",
        "subquery_renderer",
        "unfiltered",
    )

    def __init__(
        self,
        *,
        search_path: str | None = None,
        qualify_cols: bool = False,
        is_template: bool = False,
        bound_values: Mapping[str, object] | None = None,
        alias_remap: Mapping[str, str] | None = None,
        subquery_renderer: StmtRenderer | None = None,
        inline_literals: bool = False,
        forbid_params: bool = False,
    ) -> None:
        super().__init__(
            mode=_MODE_TABLE[(inline_literals, forbid_params)],
            qualify_cols=qualify_cols,
            alias_remap=alias_remap,
            search_path=search_path,
        )
        self.is_template = is_template
        self.bound_values = bound_values
        self.subquery_renderer = subquery_renderer
        self.inline_literals = inline_literals
        self.forbid_params = forbid_params
        self.check_table_scope = not forbid_params
        self.params: list[object] = []
        self.param_types: list[str] = []
        self.param_oids: list[int] = []
        self.param_names: list[str] = []
        self.param_raw_types: list[str | None] = []
        self.param_binders: list[SlotBinder | None] = []
        self.custom_tags: list[str] = []
        self.requires_pg19 = False
        self.allow_seq_scan = False
        self.unfiltered = False

    def push_table_scope(self, entries: Mapping[str, str | None]) -> dict[str, str | None] | None:
        """Layer `entries` onto visible-table scope when table-scope validation is enabled."""
        if not self.check_table_scope:
            return self.table_scope
        return super().push_table_scope(entries)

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
            return format_inline_lit(value, pg_type)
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

    def emit_literal(self, node: LitNode) -> str:
        """Format `node` inline when `inline_literals=True`, else bind as `$N`."""
        if self.inline_literals:
            return format_lit_node(node)
        return self.bind_value(node.value, node.pg_type)

    def emit_param(self, node: ParamNode) -> str:
        """Bind a named parameter slot `$N` (or reject when `forbid_params=True`)."""
        if self.forbid_params:
            raise_value_error(_POLICY_PARAM_ERROR)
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

    def render_subquery(
        self,
        node: ExistsNode | InSubqueryNode | SubqueryNode,
        *,
        exists_mode: bool,
    ) -> str:
        """Render a correlated or scalar subquery payload indented for DML SQL."""
        if self.subquery_renderer is None:
            # coverage-boundary: unreachable; compiler always supplies renderer
            raise QueryBuildError(  # pragma: no cover
                "Subquery expression requires a query compiler renderer"
            )
        payload = node.payload
        assert isinstance(payload, Executable)
        prev_qual = self.qualify_cols
        self.qualify_cols = True
        try:
            sub_sql = self.subquery_renderer(self, payload, exists_mode)
        finally:
            self.qualify_cols = prev_qual
        return f"\n{indent_sql(sub_sql)}\n"

    def render_expr(
        self,
        expr: object,
        *,
        parent_prec: int = 0,
        use_cache: bool = False,
    ) -> str:
        """Render an `ExprBase`, `ColBase`, `AliasedExpr`, or raw `ExprNode` into canonical SQL."""
        if isinstance(expr, ExprNode):
            node = expr
        elif isinstance(expr, (ExprBase, ParamRefBase)):
            node = unwrap_expr_node(expr)
        else:
            # coverage-boundary: callers pass typed Expr, ExprNode, or ParamRef
            raise TypeError(  # pragma: no cover
                f"Expected Expr or ExprNode, got {type(expr).__name__}"
            )
        return render_expr_node(self, node, parent_prec, use_cache=use_cache)

    def render_conjunction(self, parts: Sequence[str | ExprBase | ExprNode]) -> str:
        """Render and AND-join predicates, parenthesizing lower-precedence expressions."""
        prec = 20 if len(parts) > 1 else 0
        return " AND ".join(
            p if isinstance(p, str) else self.render_expr(p, parent_prec=prec) for p in parts
        )

    def write_window_frame(self, frame: WindowFrame) -> str:
        """Render a typed `WindowFrame` into canonical SQL."""
        return format_window_frame(self, frame)

    def write_order_spec(self, spec: OrderSpec, *, use_cache: bool = False) -> str:
        """Render an `OrderSpec` (`expr ASC|DESC [NULLS FIRST|LAST]`)."""
        return format_order_spec(self, spec, use_cache=use_cache)
