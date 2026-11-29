from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, assert_never, overload, runtime_checkable

from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.model import ColBase, QueryBuildError, Table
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
from pgdorm.query._compose import LateralJsonb, SetOp, SetOpBase, WithQuery
from pgdorm.query._cti import compile_insert_subtype
from pgdorm.query._dml import (
    Delete,
    Insert,
    InsertMany,
    InsertSubtype,
    Update,
    _build_insert_many,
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

type HydrationTarget = type[object] | None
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


def _validate_stage_args(
    table: type[Table], pool_mode: PoolMode, by_name: bool, exclude: Sequence[ColBase | str]
) -> None:
    if table.__pg_temp_mode__ is None:
        raise ValueError(f"{table.__name__} must be declared with `temp=True` to use stage()")
    if pool_mode == "transaction" and table.__pg_temp_mode__ == "delete_rows":
        raise ValueError(
            f"{table.__name__} uses `on_commit='delete_rows'`, which is incompatible with "
            "pool_mode='transaction' (PgBouncer can swap backend connections between "
            "transactions). Declare the staging table with `on_commit='drop'` instead."
        )
    if not by_name and exclude:
        raise QueryBuildError("stage(exclude=...) requires by_name=True")
    if isinstance(exclude, str):
        raise QueryBuildError("stage(exclude=...) expects a sequence, not a bare str")


@overload
def compile_stage_batch[T: Table](
    table: type[T],
    rows: Sequence[T],
    *,
    search_path: str | None = None,
    pool_mode: PoolMode = "direct",
    index_on: Sequence[ColBase] = (),
    analyze: bool = True,
    by_name: Literal[False] = False,
) -> list[RustCompiledQuery]: ...


@overload
def compile_stage_batch[T: Table](
    table: type[T],
    rows: Sequence[object],
    *,
    search_path: str | None = None,
    pool_mode: PoolMode = "direct",
    index_on: Sequence[ColBase] = (),
    analyze: bool = True,
    by_name: bool,
    exclude: Sequence[ColBase | str] = (),
) -> list[RustCompiledQuery]: ...


def compile_stage_batch[T: Table](
    table: type[T],
    rows: Sequence[object],
    *,
    search_path: str | None = None,
    pool_mode: PoolMode = "direct",
    index_on: Sequence[ColBase] = (),
    analyze: bool = True,
    by_name: bool = False,
    exclude: Sequence[ColBase | str] = (),
) -> list[RustCompiledQuery]:
    _validate_stage_args(table, pool_mode, by_name, exclude)
    init_key = f"temp:{table.__pg_table__}" if table.__pg_temp_mode__ == "delete_rows" else None
    batch = RustCompiledQuery.compile_temp_ddl(table._to_ir_spec(), temp_init_key=init_key)
    if rows:
        stmt = _build_insert_many(table, rows, by_name=by_name, exclude=exclude)
        batch.append(compile_statement(stmt, search_path=search_path))
    if index_on:
        col_names = [c.name for c in index_on]
        idx_name = f"idx_{table.__pg_table__}_{'_'.join(col_names)}"
        idx_key = f"temp_idx:{table.__pg_table__}:{idx_name}" if init_key is not None else None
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
    return RustCompiledQuery.compile_set_op(
        stmt._op,
        left_q,
        right_q,
        order_by=stmt._order_by or None,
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
    cte_specs: list[_CteWireSpec] = [
        (
            c.name,
            list(c.columns),
            c.recursive,
            c.materialized,
            _compile_subquery(c.base, search_path=search_path),
            (c.recursive_step[0], _compile_subquery(c.recursive_step[1], search_path=search_path))
            if c.recursive_step is not None
            else None,
            (c.search[0], list(c.search[1]), c.search[2]) if c.search is not None else None,
            (list(c.cycle[0]), c.cycle[1], c.cycle[2]) if c.cycle is not None else None,
        )
        for c in stmt._ctes
    ]
    return RustCompiledQuery.compile_with_ctes(
        cte_specs, _compile_subquery(stmt._main, search_path=search_path), tag=stmt._tag
    )


def _compile_lateral_jsonb(stmt: LateralJsonb, *, search_path: str | None) -> RustCompiledQuery:
    use_user_filters = stmt._unfiltered_reason is None
    eff_parent_filter = and_filter(
        relation_filter(stmt._parent, include_user_filters=use_user_filters),
        stmt._filter,
    )
    eff_child_filter = relation_filter(
        stmt._child, qualifier="_c", include_user_filters=use_user_filters
    )
    return RustCompiledQuery.compile_lateral_jsonb(
        {
            "parent_schema": resolve_schema(stmt._parent, search_path),
            "parent_table": stmt._parent.__pg_table__,
            "parent_cols": [c.name for c in stmt._parent_cols],
            "parent_key": stmt._parent_key.name,
            "child_schema": resolve_schema(stmt._child, search_path),
            "child_table": stmt._child.__pg_table__,
            "child_fk": stmt._child_fk.name,
            "json_fields": list(stmt._json_fields),
            "alias": stmt._alias,
            "child_order_by": stmt._child_order_by or None,
            "parent_filter": eff_parent_filter._rust if eff_parent_filter is not None else None,
            "child_filter": eff_child_filter._rust if eff_child_filter is not None else None,
            "order_by": stmt._order_by or None,
            "limit": stmt._limit,
            "tag": stmt._tag,
        }
    )


def hydration_target(stmt: Executable[object] | SetOpBase) -> HydrationTarget:
    """Pure function returning the hydration target class or `None`."""
    if isinstance(stmt, _BoundQueryProto):
        return stmt._bound_hydrate_cls
    if isinstance(stmt, Returning) and stmt._into is not None:
        return stmt._into
    target: Executable[object] | _TaggableMixin | SetOpBase = (
        stmt._stmt if isinstance(stmt, Returning) else stmt
    )
    match target:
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


def _compile_inner(inner: Executable[object] | _TaggableMixin, sp: str | None) -> RustCompiledQuery:
    match inner:
        case Select():
            return compile_select(inner, search_path=sp)
        case SetOp():
            return _compile_set_op(inner, search_path=sp)
        case WithQuery():
            return _compile_with_query(inner, search_path=sp)
        case LateralJsonb():
            return _compile_lateral_jsonb(inner, search_path=sp)
        case Insert():
            return compile_insert(inner, search_path=sp)
        case InsertSubtype():
            return compile_insert_subtype(inner, search_path=sp)
        case InsertMany():
            return compile_insert_many(inner, search_path=sp)
        case Update():
            return compile_update(inner, search_path=sp)
        case Delete():
            return compile_delete(inner, search_path=sp)
        case Merge():
            return compile_merge(inner, search_path=sp)
        case _:
            raise TypeError(f"Unsupported statement type: {type(inner).__name__}")


def compile_statement(
    stmt: Executable[object], *, search_path: str | None = None
) -> RustCompiledQuery:
    if isinstance(stmt, _BoundQueryProto):
        return stmt._compile_bound(search_path=search_path)
    timeout_ms: int | None = getattr(stmt, "_timeout_ms", None)
    inner: Executable[object] | _TaggableMixin = stmt._stmt if isinstance(stmt, Returning) else stmt
    compiled = _attach_custom_result_formats(inner, _compile_inner(inner, search_path))
    return compiled.with_statement_timeout(timeout_ms) if timeout_ms is not None else compiled
