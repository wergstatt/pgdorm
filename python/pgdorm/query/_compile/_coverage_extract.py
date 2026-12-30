"""Entry points (`inspect_compiled_coverage`, `attach_compiled_probe`) for SQL AST coverage."""

from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Protocol, runtime_checkable

from pgdorm.query._ast import (
    Cte,
    Delete,
    Executable,
    Insert,
    InsertFromSelect,
    InsertMany,
    Merge,
    RecursiveCte,
    Returning,
    Select,
    SetOp,
    Update,
    UpdateMany,
    WithQuery,
    WriteWithQuery,
)
from pgdorm.query._compile._compile_cte import (
    collect_unbound_ctes,
    compile_set_op_body,
    render_cte_list,
)
from pgdorm.query._compile._compile_select import compile_select_body
from pgdorm.query._compile._compiled import CompiledQuery
from pgdorm.query._compile._coverage_dml import (
    emit_insert_probes,
    emit_update_delete_probes,
)
from pgdorm.query._compile._coverage_merge import emit_merge_probes
from pgdorm.query._compile._coverage_nullability import NullContext, infer_cte_not_null_cols
from pgdorm.query._compile._coverage_safety import check_probe_safety
from pgdorm.query._compile._coverage_select import ProbeCtePart
from pgdorm.query._compile._coverage_setop_cte import (
    _emit_query_probes,
    emit_with_and_body_probes,
)
from pgdorm.query._compile._coverage_types import PreparedProbe, ProbeBuilderState
from pgdorm.query._compile._prepare import BoundQuery, PreparedQuery
from pgdorm.query._compile._sql_fmt import format_cte_block
from pgdorm.query._compile._writer import SqlWriter


class _CompiledLike(Protocol):
    @property
    def stmt_ast(self) -> Executable[object] | None: ...
    @property
    def params(self) -> tuple[object, ...]: ...
    @property
    def param_names(self) -> tuple[str, ...]: ...
    @property
    def search_path(self) -> str | None: ...


@runtime_checkable
class _CoverageSpecProto(Protocol):
    @property
    def not_null_cols(
        self,
    ) -> Iterable[tuple[str, Iterable[str]]] | Mapping[str, Iterable[str]]: ...
    @property
    def range_cols(self) -> Iterable[tuple[str, Iterable[str]]] | Mapping[str, Iterable[str]]: ...
    @property
    def safe_functions(self) -> Iterable[tuple[str, str]]: ...
    @property
    def strict(self) -> bool: ...
    @property
    def shortcut_dml(self) -> bool: ...


@lru_cache(maxsize=64)
def _build_null_context_cached(
    raw_nn: tuple[tuple[str, tuple[str, ...]], ...],
    raw_rc: tuple[tuple[str, tuple[str, ...]], ...],
    raw_sf: tuple[tuple[str, object], ...],
    strict: bool,
) -> tuple[NullContext, frozenset[str], bool]:
    nn_map = {str(tbl): frozenset(cols) for tbl, cols in raw_nn}
    rc_map = {str(tbl): frozenset(cols) for tbl, cols in raw_rc}
    sf_set = frozenset(str(name).lower() for name, _ in raw_sf)
    return NullContext(not_null_cols=nn_map, range_cols=rc_map), sf_set, strict


def _try_cached_null_context(
    raw_nn: object, raw_rc: object, raw_sf: object, strict: bool
) -> tuple[NullContext, frozenset[str], bool] | None:
    if not (isinstance(raw_nn, tuple) and isinstance(raw_rc, tuple) and isinstance(raw_sf, tuple)):
        return None
    try:
        return _build_null_context_cached(raw_nn, raw_rc, raw_sf, strict)
    except TypeError:
        return None


def _build_null_context(spec: object) -> tuple[NullContext, frozenset[str], bool]:
    if isinstance(spec, Mapping):
        raw_nn = spec.get("not_null_cols", ()) or ()
        raw_rc = spec.get("range_cols", ()) or ()
        raw_sf = spec.get("safe_functions", ()) or ()
        strict = bool(spec.get("strict", False))
    elif isinstance(spec, _CoverageSpecProto):
        raw_nn = spec.not_null_cols
        raw_rc = spec.range_cols
        raw_sf = spec.safe_functions
        strict = spec.strict
        if (cached := _try_cached_null_context(raw_nn, raw_rc, raw_sf, strict)) is not None:
            return cached
    else:
        raw_nn, raw_rc, raw_sf, strict = (), (), (), False

    nn_items = raw_nn.items() if isinstance(raw_nn, Mapping) else raw_nn
    rc_items = raw_rc.items() if isinstance(raw_rc, Mapping) else raw_rc
    nn_map = {str(tbl): frozenset(cols) for tbl, cols in nn_items}
    rc_map = {str(tbl): frozenset(cols) for tbl, cols in rc_items}
    sf_set = frozenset(str(name).lower() for name, _ in raw_sf)
    return NullContext(not_null_cols=nn_map, range_cols=rc_map), sf_set, strict


def _assemble_probe_sql(
    user_cte_sql: str | None,
    parts: list[ProbeCtePart],
) -> str | None:
    if not parts:
        return None
    val_parts = [p for p in parts if p.branch_indices]
    if not val_parts:
        return None
    if user_cte_sql is None and len(parts) == 1:
        p0 = parts[0]
        body = p0.sql.replace(" AS b\n", "\n", 1)
        return "\n".join(line.removeprefix("  ") for line in body.splitlines())

    cte_blocks: list[str] = []
    if user_cte_sql is not None:
        cte_blocks.append(user_cte_sql)
    for p in parts:
        cte_blocks.append(format_cte_block(p.name, p.sql, already_indented=True))

    header = (
        ",\n".join(cte_blocks) if user_cte_sql is not None else "WITH " + ",\n".join(cte_blocks)
    )
    concat_expr = " || ".join(f"{p.name}.b" for p in val_parts)
    from_names = ", ".join(p.name for p in val_parts)
    return f"{header}\nSELECT {concat_expr}\nFROM {from_names}"


def _render_subquery_cb(writer: SqlWriter, query: Executable[object], exists_mode: bool) -> str:
    if isinstance(query, Select):
        return compile_select_body(writer, query, exists_mode=exists_mode)
    if isinstance(query, SetOp):
        return compile_set_op_body(writer, query, _render_subquery_cb)
    if isinstance(query, WithQuery):
        cte_sql = render_cte_list(writer, query.ctes, _render_subquery_cb)
        return f"{cte_sql}\n{_render_subquery_cb(writer, query.query, exists_mode)}"
    raise TypeError(f"Unsupported read subquery AST: {type(query).__name__}")


def _unwrap_stmt_and_returning(
    stmt: Executable[object] | PreparedQuery[object],
) -> tuple[Executable[object], tuple[object, ...]]:
    if isinstance(stmt, BoundQuery):
        return _unwrap_stmt_and_returning(stmt.prepared._stmt)
    if isinstance(stmt, PreparedQuery):
        return _unwrap_stmt_and_returning(stmt._stmt)
    if isinstance(stmt, Returning):
        return stmt.stmt, stmt.returning_items
    if isinstance(stmt, (WithQuery, WriteWithQuery)) and isinstance(stmt.query, Returning):
        return (
            WriteWithQuery(ctes=stmt.ctes, query=stmt.query.stmt),
            stmt.query.returning_items,
        )
    return stmt, ()


def _prepare_dml_ctes(
    dml_stmt: Executable[object],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
    parts: list[ProbeCtePart],
) -> tuple[Executable[object], str | None, NullContext]:
    explicit_ctes: list[Cte | RecursiveCte] = []
    body = dml_stmt
    if isinstance(dml_stmt, (WithQuery, WriteWithQuery)):
        explicit_ctes = [c for c in dml_stmt.ctes if isinstance(c, (Cte, RecursiveCte))]
        body = dml_stmt.query
    hoisted: list[Cte | RecursiveCte] = []
    collect_unbound_ctes(body, {c.name for c in explicit_ctes}, hoisted)
    all_ctes = [*hoisted, *explicit_ctes]
    if not all_ctes:
        return body, None, ctx
    user_cte_sql, cte_parts = emit_with_and_body_probes(
        WithQuery(ctes=tuple(all_ctes), query=Select(source=None)),
        state,
        writer,
        ctx,
        _render_subquery_cb,
    )
    parts.extend(cte_parts)
    cur_ctx = ctx
    for c in all_ctes:
        cur_ctx = cur_ctx.with_overrides(
            extra_not_null={f"cte:{c.name}": infer_cte_not_null_cols(c, cur_ctx)}
        )
    return body, user_cte_sql or render_cte_list(writer, all_ctes, _render_subquery_cb), cur_ctx


def _compile_dml_probe(
    inner_stmt: Executable[object],
    ret_items: tuple[object, ...],
    state: ProbeBuilderState,
    writer: SqlWriter,
    ctx: NullContext,
) -> PreparedProbe:
    parts_dml: list[ProbeCtePart] = []
    dml_body, user_cte_dml, dml_ctx = _prepare_dml_ctes(inner_stmt, state, writer, ctx, parts_dml)
    if isinstance(dml_body, (Update, Delete)):
        emit_update_delete_probes(
            dml_body, ret_items, state, writer, dml_ctx, parts_dml, _render_subquery_cb
        )
    elif isinstance(dml_body, (Insert, InsertMany, InsertFromSelect)):
        emit_insert_probes(
            dml_body, ret_items, state, writer, dml_ctx, parts_dml, _render_subquery_cb
        )
    elif isinstance(dml_body, Merge):
        emit_merge_probes(
            dml_body, ret_items, state, writer, dml_ctx, parts_dml, _render_subquery_cb
        )
    elif isinstance(dml_body, UpdateMany):
        return PreparedProbe()

    probe_sql = _assemble_probe_sql(user_cte_dml, parts_dml)
    timing = "before_main" if probe_sql is not None or state.branches else None
    unprobeable = "; ".join(state.unprobeable_notes) if state.unprobeable_notes else None
    return PreparedProbe(
        branches=tuple(state.branches),
        probe_sql=probe_sql,
        probe_params=tuple(writer.params),
        probe_param_types=tuple(writer.param_types),
        probe_param_oids=tuple(writer.param_oids),
        probe_timing=timing,
        unprobeable_reason=unprobeable,
    )


def _compile_probe_for_stmt(
    compiled: _CompiledLike,
    spec: object,
) -> PreparedProbe:
    stmt = compiled.stmt_ast
    ctx, safe_funcs, strict = _build_null_context(spec)
    skip_reason = check_probe_safety(stmt, safe_functions=safe_funcs)
    if skip_reason is not None:
        return PreparedProbe(unprobeable_reason=skip_reason)

    is_template = isinstance(compiled, CompiledQuery) and compiled.is_template
    bound_values = (
        {n: v for n, v in zip(compiled.param_names, compiled.params, strict=False) if n}
        if not is_template and any(compiled.param_names)
        else None
    )
    writer = SqlWriter(
        search_path=compiled.search_path,
        is_template=is_template,
        bound_values=bound_values,
        subquery_renderer=_render_subquery_cb,
    )
    writer.check_table_scope = False
    shortcut_dml = (
        bool(spec.get("shortcut_dml", False))
        if isinstance(spec, Mapping)
        else (spec.shortcut_dml if isinstance(spec, _CoverageSpecProto) else False)
    )
    state = ProbeBuilderState(
        search_path=compiled.search_path,
        strict=strict,
        safe_functions=safe_funcs,
        shortcut_dml=shortcut_dml,
        query_emitter=_emit_query_probes,
    )

    assert stmt is not None
    inner_stmt, ret_items = _unwrap_stmt_and_returning(stmt)
    is_read = isinstance(inner_stmt, (Select, SetOp)) or (
        isinstance(inner_stmt, WithQuery) and isinstance(inner_stmt.query, (Select, SetOp))
    )
    if is_read:
        user_cte_sql, parts = emit_with_and_body_probes(
            inner_stmt, state, writer, ctx, _render_subquery_cb
        )
        probe_sql = _assemble_probe_sql(user_cte_sql, parts)
        timing = "read_only" if probe_sql is not None else None
        unprobeable = "; ".join(state.unprobeable_notes) if state.unprobeable_notes else None
        return PreparedProbe(
            branches=tuple(state.branches),
            probe_sql=probe_sql,
            probe_params=tuple(writer.params),
            probe_param_types=tuple(writer.param_types),
            probe_param_oids=tuple(writer.param_oids),
            probe_timing=timing,
            unprobeable_reason=unprobeable,
        )
    return _compile_dml_probe(inner_stmt, ret_items, state, writer, ctx)


def inspect_compiled_coverage(compiled: _CompiledLike, spec: object) -> PreparedProbe:
    """Statically inspect SQL AST branch coverage and build shadow probe metadata."""
    return _compile_probe_for_stmt(compiled, spec)


def attach_compiled_probe[C: _CompiledLike](compiled: C, spec: object) -> tuple[C, PreparedProbe]:
    """Attach a compiled shadow probe to `compiled` without mutating the main SQL."""
    probe = _compile_probe_for_stmt(compiled, spec)
    return compiled, probe
