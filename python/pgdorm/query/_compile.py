from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, assert_never, runtime_checkable

from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.model import ColBase, Table
from pgdorm.query._compile_dml import (
    compile_delete,
    compile_insert,
    compile_insert_many,
    compile_merge,
    compile_update,
)
from pgdorm.query._compile_select import (
    PoolMode,
    and_filter,
    compile_select,
    relation_filter,
    resolve_schema,
)
from pgdorm.query._compose import LateralJsonb, NestedRecords, SetOp, SetOpBase, WithQuery
from pgdorm.query._cti import compile_insert_subtype
from pgdorm.query._dml import (
    Delete,
    Insert,
    InsertMany,
    InsertSubtype,
    Update,
    insert_many,
)
from pgdorm.query._joins import TableSource
from pgdorm.query._merge import Merge
from pgdorm.query._select import (
    AllTableCols,
    Executable,
    Returning,
    Select,
    SelectedCols,
    _TaggableMixin,
)

type HydrationTarget = type[object] | tuple[type[Table], type[Table]] | None
type _CteWireSpec = tuple[
    str,
    list[str],
    bool,
    bool | None,
    RustCompiledQuery,
    tuple[bool, RustCompiledQuery] | None,
    tuple[str, list[str], str] | None,
    tuple[list[str], str, str] | None,
]


@dataclass(frozen=True, kw_only=True, slots=True)
class CompiledQuery:
    sql: str
    shape_hash: int
    param_types: tuple[str, ...]
    cacheable: bool
    requires_pg19: bool
    op_tag: str | None = None


@runtime_checkable
class _BoundQueryProto(Protocol):
    def _compile_bound(self, *, search_path: str | None) -> RustCompiledQuery: ...
    @property
    def _bound_hydrate_cls(self) -> HydrationTarget: ...


def compile(
    stmt: Executable[object],
    *,
    search_path: str | None = None,
) -> CompiledQuery:
    """Dry-run compile a typed pgdorm statement without touching PostgreSQL."""
    q = compile_statement(stmt, search_path=search_path)
    return CompiledQuery(
        sql=q.sql,
        shape_hash=q.shape_hash,
        param_types=tuple(q.param_types),
        cacheable=q.cacheable,
        requires_pg19=q.requires_pg19,
        op_tag=q.op_tag,
    )


def compile_stage_batch[T: Table](
    table: type[T],
    rows: Sequence[T],
    *,
    search_path: str | None = None,
    pool_mode: PoolMode = "direct",
    index_on: Sequence[ColBase] = (),
    analyze: bool = True,
) -> list[RustCompiledQuery]:
    if table.__pg_temp_mode__ is None:
        raise ValueError(f"{table.__name__} must be declared with `temp=True` to use stage()")
    if pool_mode == "transaction" and table.__pg_temp_mode__ == "delete_rows":
        raise ValueError(
            f"{table.__name__} uses `on_commit='delete_rows'`, which is incompatible with "
            "pool_mode='transaction' (PgBouncer can swap backend connections between "
            "transactions). Declare the staging table with `on_commit='drop'` instead."
        )
    init_key = f"temp:{table.__pg_table__}" if table.__pg_temp_mode__ == "delete_rows" else None
    batch = RustCompiledQuery.compile_temp_ddl(table._to_ir_spec(), temp_init_key=init_key)
    if rows:
        batch.append(compile_statement(insert_many(table, rows), search_path=search_path))
    if index_on:
        col_names = [c.name for c in index_on]
        idx_name = f"idx_{table.__pg_table__}_{'_'.join(col_names)}"
        idx_key = (
            f"temp_idx:{table.__pg_table__}:{idx_name}"
            if table.__pg_temp_mode__ == "delete_rows"
            else None
        )
        batch.append(
            RustCompiledQuery.compile_temp_index(
                table.__pg_table__, idx_name, col_names, temp_init_key=idx_key
            )
        )
    if analyze:
        batch.append(RustCompiledQuery.compile_temp_analyze(table.__pg_table__))
    return batch


def _compile_set_op(stmt: SetOpBase, *, search_path: str | None) -> RustCompiledQuery:
    left_q = _compile_subquery(stmt._left, search_path=search_path)
    right_q = _compile_subquery(stmt._right, search_path=search_path)
    order_spec = (
        [(o.table, o.column, o.descending, o.nulls_last) for o in stmt._order_by]
        if stmt._order_by
        else None
    )
    return RustCompiledQuery.compile_set_op(
        stmt._op,
        left_q,
        right_q,
        order_by=order_spec,
        limit=stmt._limit,
        tag=stmt._tag,
    )


def _compile_subquery(
    q: Select[object] | SetOpBase, *, search_path: str | None
) -> RustCompiledQuery:
    match q:
        case Select():
            return compile_select(q, search_path=search_path)
        case SetOpBase():
            return _compile_set_op(q, search_path=search_path)
        case _:
            assert_never(q)


def _compile_with_query[RetT](
    stmt: WithQuery[RetT], *, search_path: str | None
) -> RustCompiledQuery:
    cte_specs: list[_CteWireSpec] = []
    for c in stmt._ctes:
        base_q = _compile_subquery(c.base, search_path=search_path)
        rec_step = (
            (c.recursive_step[0], _compile_subquery(c.recursive_step[1], search_path=search_path))
            if c.recursive_step is not None
            else None
        )
        search_spec = (
            (c.search[0], list(c.search[1]), c.search[2]) if c.search is not None else None
        )
        cycle_spec = (list(c.cycle[0]), c.cycle[1], c.cycle[2]) if c.cycle is not None else None
        cte_specs.append(
            (
                c.name,
                list(c.columns),
                c.recursive,
                c.materialized,
                base_q,
                rec_step,
                search_spec,
                cycle_spec,
            )
        )
    main_q = _compile_subquery(stmt._main, search_path=search_path)
    return RustCompiledQuery.compile_with_ctes(cte_specs, main_q, tag=stmt._tag)


def _compile_lateral_jsonb(stmt: LateralJsonb, *, search_path: str | None) -> RustCompiledQuery:
    p_schema = resolve_schema(stmt._parent, search_path)
    c_schema = resolve_schema(stmt._child, search_path)
    child_order = (
        [(o.table, o.column, o.descending, o.nulls_last) for o in stmt._child_order_by]
        if stmt._child_order_by
        else None
    )
    order_by = (
        [(o.table, o.column, o.descending, o.nulls_last) for o in stmt._order_by]
        if stmt._order_by
        else None
    )
    use_user_filters = stmt._unfiltered_reason is None
    eff_parent_filter = and_filter(
        relation_filter(stmt._parent, include_user_filters=use_user_filters),
        stmt._filter,
    )
    eff_child_filter = relation_filter(
        stmt._child, qualifier="_c", include_user_filters=use_user_filters
    )
    return RustCompiledQuery.compile_lateral_jsonb(
        p_schema,
        stmt._parent.__pg_table__,
        [c.name for c in stmt._parent_cols],
        stmt._parent_key.name,
        c_schema,
        stmt._child.__pg_table__,
        stmt._child_fk.name,
        list(stmt._json_fields),
        stmt._alias,
        child_order_by=child_order,
        parent_filter=eff_parent_filter._rust if eff_parent_filter is not None else None,
        child_filter=eff_child_filter._rust if eff_child_filter is not None else None,
        order_by=order_by,
        limit=stmt._limit,
        tag=stmt._tag,
    )


def _compile_nested_records[ParentT: Table, ChildT: Table](
    stmt: NestedRecords[ParentT, ChildT], *, search_path: str | None
) -> RustCompiledQuery:
    p_schema = resolve_schema(stmt._parent, search_path)
    c_schema = resolve_schema(stmt._child, search_path)
    parent_cols = list(stmt._parent.__pg_column_order__)
    if stmt._parent.__pg_optimistic_lock__:
        parent_cols.append("xmin")
    child_cols = list(stmt._child.__pg_column_order__)
    if stmt._child.__pg_optimistic_lock__:
        child_cols.append("xmin")
    child_order = (
        [(o.table, o.column, o.descending, o.nulls_last) for o in stmt._child_order_by]
        if stmt._child_order_by
        else None
    )
    order_by = (
        [(o.table, o.column, o.descending, o.nulls_last) for o in stmt._order_by]
        if stmt._order_by
        else None
    )
    use_user_filters = stmt._unfiltered_reason is None
    eff_parent_filter = and_filter(
        relation_filter(stmt._parent, include_user_filters=use_user_filters),
        stmt._filter,
    )
    eff_child_filter = relation_filter(
        stmt._child, qualifier="_c", include_user_filters=use_user_filters
    )
    return RustCompiledQuery.compile_nested_records(
        p_schema,
        stmt._parent.__pg_table__,
        parent_cols,
        stmt._parent_key.name,
        c_schema,
        stmt._child.__pg_table__,
        child_cols,
        stmt._child_fk.name,
        stmt._alias,
        child_order_by=child_order,
        parent_filter=eff_parent_filter._rust if eff_parent_filter is not None else None,
        child_filter=eff_child_filter._rust if eff_child_filter is not None else None,
        order_by=order_by,
        limit=stmt._limit,
        tag=stmt._tag,
    )


def hydration_target(stmt: Executable[object] | SetOpBase) -> HydrationTarget:
    """Pure function returning the hydration target class (or `(Parent, Child)` pair) or `None`."""
    if isinstance(stmt, _BoundQueryProto):
        return stmt._bound_hydrate_cls
    if isinstance(stmt, Returning) and stmt._into is not None:
        return stmt._into
    target: Executable[object] | _TaggableMixin | SetOpBase = (
        stmt._stmt if isinstance(stmt, Returning) else stmt
    )
    match target:
        case NestedRecords():
            return (target._parent, target._child)
        case Select() if target._into is not None:
            return target._into
        case Select(_source=TableSource(table=tbl), _projection=AllTableCols()):
            return tbl
        case SetOpBase() if target._into is not None:
            return target._into
        case SetOpBase():
            left_h = hydration_target(target._left)
            right_h = hydration_target(target._right)
            return left_h if left_h is not None and left_h == right_h else None
        case WithQuery() if target._into is not None:
            return target._into
        case WithQuery():
            return hydration_target(target._main)
        case Select() | LateralJsonb():
            return None
        case Insert() | InsertMany() | InsertSubtype() | Update() | Delete() | Merge():
            return target._table if target._hydrate_table else None
        case _:
            raise TypeError(f"Unsupported statement type: {type(target).__name__}")


def _result_formats_for_stmt(stmt: Executable[object] | _TaggableMixin) -> list[int] | None:
    cols: list[ColBase | None] | None = None
    match stmt:
        case Select(_source=TableSource(table=tbl), _projection=AllTableCols()):
            cols = [tbl.__pg_columns__[n] for n in tbl.__pg_column_order__]
            if tbl.__pg_optimistic_lock__:
                cols.append(None)
        case Select(_source=TableSource(table=tbl), _projection=SelectedCols(cols=sel_cols)):
            by_tbl: dict[str, type[Table]] = {tbl.__pg_table__: tbl}
            for j in stmt._joins:
                if isinstance(j.target, TableSource):
                    by_tbl[j.target.table.__pg_table__] = j.target.table
            cols = [
                by_tbl[t].__pg_columns__.get(cname)
                if t is not None and t in by_tbl
                else tbl.__pg_columns__.get(cname)
                for t, cname in sel_cols
            ]
        case Insert() | InsertMany() | InsertSubtype() | Update() | Delete():
            if stmt._hydrate_table:
                cols = [stmt._table.__pg_columns__[n] for n in stmt._table.__pg_column_order__]
                if stmt._table.__pg_optimistic_lock__:
                    cols.append(None)
            elif stmt._returning:
                cols = [stmt._table.__pg_columns__.get(r.column) for r in stmt._returning]
        case _:
            return None
    if cols is not None and any(c is not None and c.pg_type.startswith("custom:") for c in cols):
        return [0 if c is not None and c.pg_type.startswith("custom:") else 1 for c in cols]
    return None


def _attach_custom_result_formats(
    stmt: Executable[object] | _TaggableMixin,
    compiled: RustCompiledQuery,
) -> RustCompiledQuery:
    formats = _result_formats_for_stmt(stmt)
    if formats is not None:
        return compiled.with_result_formats(formats)
    return compiled


def compile_statement(
    stmt: Executable[object],
    *,
    search_path: str | None = None,
) -> RustCompiledQuery:
    if isinstance(stmt, _BoundQueryProto):
        return stmt._compile_bound(search_path=search_path)
    timeout_ms: int | None = getattr(stmt, "_timeout_ms", None)
    inner: Executable[object] | _TaggableMixin = stmt._stmt if isinstance(stmt, Returning) else stmt
    match inner:
        case Select():
            compiled = compile_select(inner, search_path=search_path)
        case SetOp():
            compiled = _compile_set_op(inner, search_path=search_path)
        case WithQuery():
            compiled = _compile_with_query(inner, search_path=search_path)
        case LateralJsonb():
            compiled = _compile_lateral_jsonb(inner, search_path=search_path)
        case NestedRecords():
            compiled = _compile_nested_records(inner, search_path=search_path)
        case Insert():
            compiled = compile_insert(inner, search_path=search_path)
        case InsertSubtype():
            compiled = compile_insert_subtype(inner, search_path=search_path)
        case InsertMany():
            compiled = compile_insert_many(inner, search_path=search_path)
        case Update():
            compiled = compile_update(inner, search_path=search_path)
        case Delete():
            compiled = compile_delete(inner, search_path=search_path)
        case Merge():
            compiled = compile_merge(inner, search_path=search_path)
        case _:
            raise TypeError(f"Unsupported statement type: {type(inner).__name__}")
    compiled = _attach_custom_result_formats(inner, compiled)
    if timeout_ms is not None:
        compiled = compiled.with_statement_timeout(timeout_ms)
    return compiled
