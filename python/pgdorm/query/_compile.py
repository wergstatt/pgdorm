from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal, Protocol, overload, runtime_checkable

from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.enums import OnCommit, PoolMode, _require_enum
from pgdorm.model import AnyTable, ColBase, QueryBuildError, Table
from pgdorm.query._compile_compose import (
    compile_insert_source,
    compile_lateral_jsonb,
    compile_set_op,
    compile_with_query,
)
from pgdorm.query._compile_dml import (
    _compile_on_conflict,
    compile_delete,
    compile_insert,
    compile_insert_many,
    compile_merge,
    compile_update,
)
from pgdorm.query._compile_select import (
    compile_select,
    resolve_schema,
)
from pgdorm.query._compose import LateralJsonb, SetOp, SetOpBase, WithQuery, WriteWithQuery
from pgdorm.query._cte_hoist import collect_unbound_ctes
from pgdorm.query._cti import compile_insert_subtype
from pgdorm.query._dml import (
    Delete,
    Insert,
    InsertFromSelect,
    InsertMany,
    InsertSubtype,
    Update,
    _build_insert_many,
)
from pgdorm.query._insert_select import compile_insert_from_select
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
    _require_enum(pool_mode, PoolMode, param="pool_mode")
    if table.__pg_temp_mode__ is None:
        raise ValueError(f"{table.__name__} must be declared with `temp=True` to use stage()")
    if pool_mode is PoolMode.TRANSACTION and table.__pg_temp_mode__ is OnCommit.DELETE_ROWS:
        raise ValueError(
            f"{table.__name__} uses `on_commit=OnCommit.DELETE_ROWS`, which is incompatible with "
            "pool_mode=PoolMode.TRANSACTION (PgBouncer can swap backend connections between "
            "transactions). Declare the staging table with `on_commit=OnCommit.DROP` instead."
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
    pool_mode: PoolMode = PoolMode.DIRECT,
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
    pool_mode: PoolMode = PoolMode.DIRECT,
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
    pool_mode: PoolMode = PoolMode.DIRECT,
    index_on: Sequence[ColBase] = (),
    analyze: bool = True,
    by_name: bool = False,
    exclude: Sequence[ColBase | str] = (),
) -> list[RustCompiledQuery]:
    _validate_stage_args(table, pool_mode, by_name, exclude)
    init_key = (
        f"temp:{table.__pg_table__}" if table.__pg_temp_mode__ is OnCommit.DELETE_ROWS else None
    )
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


def hydration_target(stmt: Executable[object] | SetOpBase) -> HydrationTarget:
    """Pure function returning the hydration target class or `None`."""
    if isinstance(stmt, _BoundQueryProto):
        return stmt._bound_hydrate_cls
    if isinstance(stmt, Returning) and stmt._into is not None:
        return stmt._into
    target: Executable[object] | _TaggableMixin | SetOpBase = (
        stmt._stmt if isinstance(stmt, Returning) else stmt
    )
    out: HydrationTarget
    match target:
        case Select() if target._into is not None:
            out = target._into
        case Select(_source=TableSource(table=tbl), _projection=AllTableCols()):
            out = tbl
        case SetOpBase() if target._into is not None:
            out = target._into
        case SetOpBase():
            left_h = hydration_target(target._left)
            right_h = hydration_target(target._right)
            out = left_h if left_h is not None and left_h == right_h else None
        case WithQuery() | WriteWithQuery() if target._into is not None:
            out = target._into
        case WithQuery() | WriteWithQuery():
            out = hydration_target(target._main)
        case Select() | LateralJsonb():
            out = None
        case (
            Insert()
            | InsertFromSelect()
            | InsertMany()
            | InsertSubtype()
            | Update()
            | Delete()
            | Merge()
        ):
            out = target._table if target._hydrate_table else None
        case _:
            raise TypeError(f"Unsupported statement type: {type(target).__name__}")
    return out


def _table_all_cols(tbl: AnyTable) -> list[ColBase | None]:
    cols: list[ColBase | None] = [tbl.__pg_columns__[n] for n in tbl.__pg_column_order__]
    if tbl.__pg_optimistic_lock__:
        cols.append(None)
    return cols


def _selected_result_cols(
    stmt: Select[object], tbl: AnyTable, sel_cols: tuple[tuple[str | None, str], ...]
) -> list[ColBase | None]:
    by_tbl: dict[str, AnyTable] = {tbl.__pg_table__: tbl}
    for j in stmt._joins:
        if isinstance(j.target, TableSource):
            by_tbl[j.target.table.__pg_table__] = j.target.table
    return [
        by_tbl[t].__pg_columns__.get(cname)
        if t is not None and t in by_tbl
        else tbl.__pg_columns__.get(cname)
        for t, cname in sel_cols
    ]


def _dml_result_cols[T: Table](
    stmt: Insert[T]
    | InsertFromSelect[T]
    | InsertMany[T]
    | InsertSubtype[T]
    | Update[T]
    | Delete[T],
) -> list[ColBase | None] | None:
    if stmt._hydrate_table:
        return _table_all_cols(stmt._table)
    if stmt._returning:
        return [stmt._table.__pg_columns__.get(r.column) for r in stmt._returning]
    return None


def _result_formats_for_stmt(stmt: Executable[object] | _TaggableMixin) -> list[int] | None:
    cols: list[ColBase | None] | None = None
    match stmt:
        case Select(_source=TableSource(table=tbl), _projection=AllTableCols()):
            cols = _table_all_cols(tbl)
        case Select(_source=TableSource(table=tbl), _projection=SelectedCols(cols=sel_cols)):
            cols = _selected_result_cols(stmt, tbl, sel_cols)
        case Insert() | InsertFromSelect() | InsertMany() | InsertSubtype() | Update() | Delete():
            cols = _dml_result_cols(stmt)
        case _:
            return None
    if cols is not None and any(c is not None and _is_text_result_pg_type(c.pg_type) for c in cols):
        return [0 if c is not None and _is_text_result_pg_type(c.pg_type) else 1 for c in cols]
    return None


def _is_text_result_pg_type(pg_type: str) -> bool:
    return pg_type.startswith("custom:") or pg_type in {
        "tsvector",
        "tsquery",
        "jsonpath",
        "regconfig",
    }


def _attach_custom_result_formats(
    stmt: Executable[object] | _TaggableMixin,
    compiled: RustCompiledQuery,
) -> RustCompiledQuery:
    formats = _result_formats_for_stmt(stmt)
    if formats is not None:
        return compiled.with_result_formats(formats)
    return compiled


def _compile_raw(
    inner: Executable[object] | _TaggableMixin, sp: str | None, *, hoist_insert_source: bool = True
) -> RustCompiledQuery:
    out: RustCompiledQuery
    match inner:
        case Select():
            out = compile_select(inner, search_path=sp)
        case SetOp():
            out = compile_set_op(inner, search_path=sp)
        case WithQuery() | WriteWithQuery():
            out = compile_with_query(
                inner,
                search_path=sp,
                compile_body=lambda q: (
                    compile_set_op(q, search_path=sp)
                    if isinstance(q, SetOpBase)
                    else _compile_raw(
                        q._stmt if isinstance(q, Returning) else q,
                        sp,
                        hoist_insert_source=False,
                    )
                ),
            )
        case LateralJsonb():
            out = compile_lateral_jsonb(inner, search_path=sp)
        case Insert():
            out = compile_insert(inner, search_path=sp)
        case InsertFromSelect():
            out = compile_insert_from_select(
                inner,
                schema=resolve_schema(inner._table, sp),
                compile_source=lambda q: compile_insert_source(
                    q, search_path=sp, hoist=hoist_insert_source
                ),
                compile_on_conflict=_compile_on_conflict,
            )
        case InsertSubtype():
            out = compile_insert_subtype(inner, search_path=sp)
        case InsertMany():
            out = compile_insert_many(inner, search_path=sp)
        case Update():
            out = compile_update(inner, search_path=sp)
        case Delete():
            out = compile_delete(inner, search_path=sp)
        case Merge():
            out = compile_merge(inner, search_path=sp)
        case _:
            raise TypeError(f"Unsupported statement type: {type(inner).__name__}")
    return out


def _compile_inner(inner: Executable[object] | _TaggableMixin, sp: str | None) -> RustCompiledQuery:
    if isinstance(inner, (Select, SetOp, Update, Delete)) and (
        hoisted := collect_unbound_ctes(inner)
    ):
        untagged = replace(inner, _tag=None)
        wrapped: WithQuery[object] | WriteWithQuery[object] = (
            WithQuery(_ctes=hoisted, _main=untagged, _tag=inner._tag)
            if isinstance(untagged, (Select, SetOp))
            else WriteWithQuery(_ctes=hoisted, _main=untagged, _tag=inner._tag)
        )
        return _compile_raw(wrapped, sp)
    return _compile_raw(inner, sp)


def compile_statement(
    stmt: Executable[object], *, search_path: str | None = None
) -> RustCompiledQuery:
    if isinstance(stmt, _BoundQueryProto):
        return stmt._compile_bound(search_path=search_path)
    timeout_ms: int | None = getattr(stmt, "_timeout_ms", None)
    inner: Executable[object] | _TaggableMixin = stmt._stmt if isinstance(stmt, Returning) else stmt
    compiled = _attach_custom_result_formats(inner, _compile_inner(inner, search_path))
    return compiled.with_statement_timeout(timeout_ms) if timeout_ms is not None else compiled
