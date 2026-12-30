"""Canonical PostgreSQL 18/19 DML SQL writer (`SqlWriter`) over the unified `ExprNode` renderer."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Self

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
from pgdorm.query._clauses import (
    qual_ident,
    quote_ident,
    raise_value_error,
    validate_non_negative_bigint,
)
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


class _ParamSink:
    """Shared append-only parameter accumulator across `SqlWriter` and forked probe writers."""

    __slots__ = (
        "custom_tags",
        "param_binders",
        "param_names",
        "param_oids",
        "param_raw_types",
        "param_types",
        "params",
        "requires_pg19",
    )

    def __init__(self) -> None:
        self.params: list[object] = []
        self.param_types: list[str] = []
        self.param_oids: list[int] = []
        self.param_names: list[str] = []
        self.param_raw_types: list[str | None] = []
        self.param_binders: list[SlotBinder | None] = []
        self.custom_tags: list[str] = []
        self.requires_pg19 = False


class _KeepScope:
    __slots__ = ()


_KEEP_SCOPE = _KeepScope()


class _WriterScope:
    """Slotted lexical scope guard restoring `SqlWriter` formatting flags on exit."""

    __slots__ = (
        "_prev_cache",
        "_prev_flags",
        "_prev_remap",
        "_prev_table_scope",
        "_reset_cache",
        "_restore_table_scope",
        "_w",
    )

    def __init__(
        self,
        writer: SqlWriter,
        prev_remap: dict[str, str] | None,
        *,
        reset_cache: bool,
        restore_table_scope: bool,
    ) -> None:
        self._w = writer
        self._prev_flags = (
            writer.qualify_cols,
            writer.allow_seq_scan,
            writer.unfiltered,
            writer.is_template,
            writer.reuse_exprs,
        )
        self._prev_cache = writer.expr_cache
        self._prev_remap = prev_remap
        self._prev_table_scope = writer.table_scope
        self._reset_cache = reset_cache
        self._restore_table_scope = restore_table_scope

    def __enter__(self) -> SqlWriter:
        return self._w

    def __exit__(self, *_: object) -> None:
        w = self._w
        (
            w.qualify_cols,
            w.allow_seq_scan,
            w.unfiltered,
            w.is_template,
            w.reuse_exprs,
        ) = self._prev_flags
        if self._reset_cache:
            w.expr_cache = self._prev_cache
        if self._prev_remap is not None:
            w.alias_remap = self._prev_remap
        if self._restore_table_scope:
            w.table_scope = self._prev_table_scope


class SqlWriter(ExprRenderCtx):
    """Deterministic PG 18/19 SQL writer with bind-parameter tracking and slot reuse."""

    __slots__ = (
        "_sink",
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
        "strip_row_locks",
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
        self.allow_seq_scan = False
        self.unfiltered = False
        self.strip_row_locks = False
        self._attach_sink(_ParamSink())

    def _attach_sink(self, sink: _ParamSink) -> None:
        self._sink = sink
        self.params, self.param_types, self.param_oids = (
            sink.params,
            sink.param_types,
            sink.param_oids,
        )
        self.param_names, self.param_raw_types, self.param_binders, self.custom_tags = (
            sink.param_names,
            sink.param_raw_types,
            sink.param_binders,
            sink.custom_tags,
        )

    @property
    def requires_pg19(self) -> bool:
        return self._sink.requires_pg19

    @requires_pg19.setter
    def requires_pg19(self, value: bool) -> None:
        self._sink.requires_pg19 = value

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def _compute_next_remap(
        self, alias_remap: Mapping[str, str] | None, *, replace_remap: bool
    ) -> dict[str, str] | None:
        if replace_remap:
            if not alias_remap and not self.alias_remap:
                return None
            return dict(alias_remap) if alias_remap else {}
        return {**self.alias_remap, **alias_remap} if alias_remap else None

    def _compute_next_table_scope(
        self, table_scope: Mapping[str, str | None] | _KeepScope | None
    ) -> tuple[bool, dict[str, str | None] | None]:
        if isinstance(table_scope, _KeepScope):
            return False, None
        if table_scope is None:
            return (self.table_scope is not None), None
        if not self.check_table_scope:
            return False, None
        if self.table_scope is None:
            return True, table_scope if isinstance(table_scope, dict) else dict(table_scope)
        return True, {**self.table_scope, **table_scope}

    def scope(
        self,
        *,
        qualify_cols: bool | None = None,
        alias_remap: Mapping[str, str] | None = None,
        replace_remap: bool = False,
        table_scope: Mapping[str, str | None] | _KeepScope | None = _KEEP_SCOPE,
        reset_cache: bool = False,
        allow_seq_scan: bool | None = None,
        unfiltered: bool | None = None,
        is_template: bool | None = None,
    ) -> _WriterScope | SqlWriter:
        """Enter a lexical formatting scope, returning `self` with zero allocation on no-op."""
        next_flags = (
            self.qualify_cols if qualify_cols is None else qualify_cols,
            self.allow_seq_scan if allow_seq_scan is None else allow_seq_scan,
            self.unfiltered if unfiltered is None else unfiltered,
            self.is_template if is_template is None else is_template,
        )
        cur_flags = (self.qualify_cols, self.allow_seq_scan, self.unfiltered, self.is_template)
        next_remap = self._compute_next_remap(alias_remap, replace_remap=replace_remap)
        has_ts, next_ts = self._compute_next_table_scope(table_scope)
        if not reset_cache and next_remap is None and not has_ts and next_flags == cur_flags:
            return self
        guard = _WriterScope(
            self,
            self.alias_remap if next_remap is not None else None,
            reset_cache=reset_cache,
            restore_table_scope=has_ts,
        )
        self.qualify_cols, self.allow_seq_scan, self.unfiltered, self.is_template = next_flags
        if next_remap is not None:
            self.alias_remap = next_remap
        if has_ts:
            self.table_scope = next_ts
        if reset_cache:
            self.expr_cache = {}
        return guard

    def fork(
        self,
        *,
        qualify_cols: bool | None = None,
        alias_remap: Mapping[str, str] | None = None,
    ) -> SqlWriter:
        """Return a child `SqlWriter` sharing this writer's `_ParamSink` across all 8 fields."""
        child = SqlWriter(
            search_path=self.search_path,
            qualify_cols=self.qualify_cols if qualify_cols is None else qualify_cols,
            is_template=self.is_template,
            bound_values=self.bound_values,
            alias_remap=self.alias_remap if alias_remap is None else alias_remap,
            subquery_renderer=self.subquery_renderer,
            inline_literals=self.inline_literals,
            forbid_params=self.forbid_params,
        )
        child._attach_sink(self._sink)
        child.check_table_scope = self.check_table_scope
        child.table_scope = dict(self.table_scope) if self.table_scope is not None else None
        child.allow_seq_scan = self.allow_seq_scan
        child.unfiltered = self.unfiltered
        child.strip_row_locks = self.strip_row_locks
        return child

    def _record_param(
        self,
        value: object,
        pg_info: PgType,
        custom_tag: str | None,
        param_name: str,
        raw_type: str | None,
        binder: SlotBinder | None,
    ) -> str:
        if custom_tag is not None:
            self.custom_tags.append(custom_tag)
        self.params.append(value)
        self.param_types.append(pg_info.sql)
        self.param_oids.append(pg_info.oid)
        self.param_names.append(param_name)
        self.param_raw_types.append(raw_type)
        self.param_binders.append(binder)
        return f"${len(self.params)}"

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
            tag = raw_pg if raw_pg.startswith("custom:") else None
            return self._record_param(None, PgType.parse(raw_pg), tag, param_name, pg_type, binder)
        actual = binder.bind(value) if binder is not None else value
        coerced, pg_info, custom_tag = coerce_bind_value(actual, pg_type, context=context)
        return self._record_param(coerced, pg_info, custom_tag, param_name, pg_type, binder)

    def bind_prevalidated(
        self, value: object, pg_info: PgType, *, custom_tag: str | None = None
    ) -> str:
        """Bind an already-validated value with pre-parsed `PgType` in O(1)."""
        return self._record_param(value, pg_info, custom_tag, "", pg_info.canonical, None)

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
            with self.scope(is_template=True):
                return self.bind_value(None, node.pg_type, param_name=node.name, binder=binder)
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
        with self.scope(qualify_cols=True):
            sub_sql = self.subquery_renderer(self, payload, exists_mode)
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

    def bind_limit_or_offset(self, val: object, *, label: str) -> str:
        """Render an integer or prepared `ParamRef` for `LIMIT` / `OFFSET`."""
        if isinstance(val, int):
            return self.bind_value(val, "int8")
        if isinstance(val, ParamRefBase):
            fn = _bind_limit_bigint if label == "limit()" else _bind_offset_bigint
            return self.emit_param(
                ParamNode(
                    name=val.name,
                    pg_type="int8",
                    binder=SlotBinder(fn=fn, reject_none=True),
                )
            )
        raise QueryBuildError(f"{label} requires a non-negative integer or param, got {val!r}")


def _bind_limit_bigint(value: object) -> int:
    return validate_non_negative_bigint(value, label="limit()")


def _bind_offset_bigint(value: object) -> int:
    return validate_non_negative_bigint(value, label="offset()")
