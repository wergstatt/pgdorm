from collections.abc import Callable, Sequence
from typing import assert_never

from pgdorm._pgdorm import RustCompiledQuery, RustPgType, qualify_table
from pgdorm.enums import CopyOnError, _require_enum
from pgdorm.model import ColBase, Table
from pgdorm.query._compile_select import (
    and_filter,
    compile_select,
    relation_filter,
    resolve_schema,
)
from pgdorm.query._compile_specs import (
    CteCompileSpec,
    CteCycleSpec,
    CteSearchSpec,
    LateralJsonbCompileSpec,
)
from pgdorm.query._compose import Cte, LateralJsonb, SetOpBase, WithQuery, WriteCte, WriteWithQuery
from pgdorm.query._cte_hoist import collect_unbound_ctes
from pgdorm.query._insert_select import InsertSourceQuery
from pgdorm.query._select import (
    AllTableCols,
    Executable,
    QueryRow,
    Select,
    SelectedCols,
    SelectedExprs,
    TableSource,
    quote_ident,
)


def compile_copy_to(
    source: type[Table] | Select[QueryRow],
    *,
    search_path: str | None = None,
) -> tuple[str, list[tuple[str, RustPgType]]]:
    match source:
        case Select():
            compiled = compile_select(source, search_path=search_path)
            if compiled.param_types:
                raise ValueError(
                    "copy_to_arrow requires a Table or parameter-free Select; "
                    "use db.arrow(stmt) for parameterized queries."
                )
            if not isinstance(source._source, TableSource):
                raise ValueError("copy_to_arrow requires a Table-backed Select")
            tbl = source._source.table
            match source._projection:
                case SelectedCols(cols=cols):
                    col_specs = [
                        (col_name, tbl.__pg_columns__[col_name].rust_pg_type)
                        for _, col_name in cols
                    ]
                case AllTableCols():
                    col_specs = [
                        (name, tbl.__pg_columns__[name].rust_pg_type)
                        for name in tbl.__pg_column_order__
                    ]
                case SelectedExprs():
                    raise ValueError(
                        "copy_to_arrow requires column projections; "
                        "use db.arrow(stmt) for expressions."
                    )
                case _:
                    assert_never(source._projection)
            sql_body = compiled.sql
            return f"COPY ({sql_body}) TO STDOUT (FORMAT binary)", col_specs
        case _:
            tbl = source
            schema = resolve_schema(tbl, search_path)
            q_table = qualify_table(schema, tbl.__pg_table__)
            col_specs = [
                (name, tbl.__pg_columns__[name].rust_pg_type) for name in tbl.__pg_column_order__
            ]
            cols_sql = ", ".join(quote_ident(n) for n, _ in col_specs)
            return f"COPY {q_table} ({cols_sql}) TO STDOUT (FORMAT binary)", col_specs


def compile_copy_from(
    table: type[Table],
    *,
    columns: Sequence[ColBase] | None = None,
    on_error: CopyOnError = CopyOnError.STOP,
    search_path: str | None = None,
) -> tuple[str, list[RustPgType], bool, bool]:
    _require_enum(on_error, CopyOnError, param="on_error")
    schema = resolve_schema(table, search_path)
    q_table = qualify_table(schema, table.__pg_table__)
    if columns is not None:
        col_objs = list(columns)
    else:
        col_objs = [
            table.__pg_columns__[name]
            for name in table.__pg_column_order__
            if table.__pg_columns__[name].generated is None
            and not table.__pg_columns__[name].identity
            and not table.__pg_columns__[name].server_managed
        ]
    if not col_objs:
        raise ValueError(f"No writable columns selected for COPY INTO {table.__name__}")
    cols_sql = ", ".join(quote_ident(c.name) for c in col_objs)
    col_types = [c.rust_pg_type for c in col_objs]
    match on_error:
        case CopyOnError.STOP:
            opts, is_text, is_sn = "FORMAT binary", False, False
        case CopyOnError.IGNORE:
            opts, is_text, is_sn = "FORMAT text, ON_ERROR ignore", True, False
        case CopyOnError.SET_NULL:
            opts, is_text, is_sn = "FORMAT text, ON_ERROR set_null", True, True
        case _:
            assert_never(on_error)
    return f"COPY {q_table} ({cols_sql}) FROM STDIN ({opts})", col_types, is_text, is_sn


def compile_set_op(stmt: SetOpBase, *, search_path: str | None) -> RustCompiledQuery:
    left_q = compile_subquery(stmt._left, search_path=search_path)
    right_q = compile_subquery(stmt._right, search_path=search_path)
    return RustCompiledQuery.compile_set_op(
        stmt._op,
        left_q,
        right_q,
        order_by=stmt._order_by or None,
        limit=stmt._limit,
        tag=stmt._tag,
    )


def compile_subquery(
    q: Select[object] | SetOpBase, *, search_path: str | None
) -> RustCompiledQuery:
    match q:
        case Select():
            return compile_select(q, search_path=search_path)
        case SetOpBase():
            return compile_set_op(q, search_path=search_path)
        case _:
            assert_never(q)


def _compile_cte_spec(
    c: Cte | WriteCte,
    *,
    search_path: str | None,
    compile_body: Callable[[Executable[object] | SetOpBase], RustCompiledQuery],
) -> CteCompileSpec:
    if isinstance(c, WriteCte):
        return CteCompileSpec(
            name=c.name,
            columns=list(c.columns),
            materialized=c.materialized,
            base=compile_body(c.base),
        )
    return CteCompileSpec(
        name=c.name,
        columns=list(c.columns),
        recursive=c.recursive,
        materialized=c.materialized,
        base=compile_subquery(c.base, search_path=search_path),
        recursive_step=(
            (c.recursive_step[0], compile_subquery(c.recursive_step[1], search_path=search_path))
            if c.recursive_step is not None
            else None
        ),
        search=(
            CteSearchSpec(order=c.search[0], by_columns=list(c.search[1]), set_column=c.search[2])
            if c.search is not None
            else None
        ),
        cycle=(
            CteCycleSpec(columns=list(c.cycle[0]), set_column=c.cycle[1], using_column=c.cycle[2])
            if c.cycle is not None
            else None
        ),
    )


def _collect_extra_ctes(
    stmt: WithQuery[object] | WriteWithQuery[object],
) -> tuple[Cte, ...]:
    explicit = frozenset(c.name for c in stmt._ctes)
    extra: list[Cte] = []
    seen_extra: set[str] = set()
    roots: list[object] = []
    for c in stmt._ctes:
        roots.append(c.base)
        if isinstance(c, Cte) and c.recursive_step is not None:
            roots.append(c.recursive_step[1])
    roots.append(stmt._main)
    for root in roots:
        for h in collect_unbound_ctes(root, bound=explicit):
            if h.name not in seen_extra:
                seen_extra.add(h.name)
                extra.append(h)
    return tuple(extra)


def compile_with_query[RetT](
    stmt: WithQuery[RetT] | WriteWithQuery[RetT],
    *,
    search_path: str | None,
    compile_body: Callable[[Executable[object] | SetOpBase], RustCompiledQuery] | None = None,
) -> RustCompiledQuery:
    extra = _collect_extra_ctes(stmt)
    body_fn = compile_body or (
        lambda q: (
            compile_subquery(q, search_path=search_path)
            if isinstance(q, (Select, SetOpBase))
            else (_ for _ in ()).throw(TypeError(f"Unsupported CTE body: {type(q).__name__}"))
        )
    )
    all_ctes: tuple[Cte | WriteCte, ...] = (*extra, *stmt._ctes)
    cte_specs = [
        _compile_cte_spec(c, search_path=search_path, compile_body=body_fn) for c in all_ctes
    ]
    return RustCompiledQuery.compile_with_ctes(cte_specs, body_fn(stmt._main), tag=stmt._tag)


def compile_insert_source(
    q: InsertSourceQuery, *, search_path: str | None, hoist: bool = True
) -> RustCompiledQuery:
    if isinstance(q, WithQuery):
        return compile_with_query(q, search_path=search_path)
    if hoist and (hoisted := collect_unbound_ctes(q)):
        return compile_with_query(WithQuery(_ctes=hoisted, _main=q), search_path=search_path)
    return compile_subquery(q, search_path=search_path)


def compile_lateral_jsonb(stmt: LateralJsonb, *, search_path: str | None) -> RustCompiledQuery:
    use_user_filters = stmt._unfiltered_reason is None
    eff_parent_filter = and_filter(
        relation_filter(stmt._parent, include_user_filters=use_user_filters),
        stmt._filter,
    )
    eff_child_filter = relation_filter(
        stmt._child, qualifier="_c", include_user_filters=use_user_filters
    )
    return RustCompiledQuery.compile_lateral_jsonb(
        LateralJsonbCompileSpec(
            parent_schema=resolve_schema(stmt._parent, search_path),
            parent_table=stmt._parent.__pg_table__,
            parent_cols=[c.name for c in stmt._parent_cols],
            parent_key=stmt._parent_key.name,
            child_schema=resolve_schema(stmt._child, search_path),
            child_table=stmt._child.__pg_table__,
            child_fk=stmt._child_fk.name,
            json_fields=list(stmt._json_fields),
            alias=stmt._alias,
            child_order_by=stmt._child_order_by or None,
            parent_filter=eff_parent_filter._rust if eff_parent_filter is not None else None,
            child_filter=eff_child_filter._rust if eff_child_filter is not None else None,
            order_by=stmt._order_by or None,
            limit=stmt._limit,
            tag=stmt._tag,
        )
    )
