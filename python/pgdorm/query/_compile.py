"""Statement compilation coordinator, hydration targets, and wire result formats."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Literal, assert_never, overload

from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.enums import OnCommit, PoolMode, TableLockMode, _require_enum
from pgdorm.model import (
    AnyTable,
    ColBase,
    PgValue,
    QueryBuildError,
    StiVariantInfo,
    Table,
    func,
)
from pgdorm.query._by_name import reject_str_exclude
from pgdorm.query._compile_coverage import (
    extract_coverage_cols,
    extract_coverage_meta,
    extract_not_null_cols,
    extract_unprobeable_ack_reason,
    table_not_null_cols,
    table_range_cols,
)
from pgdorm.query._compile_ctes import (
    collect_unbound_ctes,
    compile_insert_source,
    compile_set_op,
    compile_with_query,
)
from pgdorm.query._compile_dml import (
    _compile_on_conflict,
    compile_delete,
    compile_insert,
    compile_insert_many,
    compile_merge,
    compile_truncate,
    compile_update,
)
from pgdorm.query._compile_select import (
    compile_select,
    resolve_schema,
)
from pgdorm.query._compose import (
    SetOp,
    SetOpBase,
    WithQuery,
    WriteWithQuery,
)
from pgdorm.query._dml import (
    Delete,
    Insert,
    InsertMany,
    Merge,
    Truncate,
    Update,
    _build_insert_many,
)
from pgdorm.query._insert_select import (
    InsertFromSelect,
    compile_insert_from_select,
)
from pgdorm.query._joins import TableSource
from pgdorm.query._select import (
    AllTableCols,
    Select,
    SelectedCols,
    exprs_projected_col_pairs,
    select_expr,
    select_tables_map,
)
from pgdorm.query._select_cols import (
    Executable,
    Returning,
    ReturningRefBase,
    SelectedExprs,
    _ReturningMixin,
    _TaggableMixin,
    build_tuple_hydration_target,
    validate_temp_table_for_pool_mode,
    wrap_into_if_flat,
)

__all__ = [
    "CompiledQuery",
    "HydrationTarget",
    "compile",
    "compile_lock_table_batch",
    "compile_stage_batch",
    "compile_statement",
    "extract_coverage_cols",
    "extract_coverage_meta",
    "extract_not_null_cols",
    "extract_unprobeable_ack_reason",
    "hydration_target",
    "table_not_null_cols",
    "table_range_cols",
]

_TEXT_RESULT_PG_TYPES: frozenset[str] = frozenset({"tsvector", "tsquery", "jsonpath", "regconfig"})

_SENTINEL = object()

type HydrationTarget = type[object] | None


@dataclass(frozen=True, kw_only=True, slots=True)
class CompiledQuery:
    sql: str
    shape_hash: int
    param_types: tuple[str, ...]
    cacheable: bool
    requires_pg19: bool
    op_tag: str | None = None
    params: tuple[PgValue, ...] = ()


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
        # typing-boundary: RustCompiledQuery.params yields PgValue scalars/collections
        params=q.params,  # ty: ignore[invalid-argument-type]
        cacheable=q.cacheable,
        requires_pg19=q.requires_pg19,
        op_tag=q.op_tag,
    )


def _validate_stage_args(
    table: type[Table], pool_mode: PoolMode, by_name: bool, exclude: Sequence[ColBase | str]
) -> None:
    validate_temp_table_for_pool_mode(table, pool_mode, context="stage()", kind="staging")
    if not by_name and exclude:
        raise QueryBuildError("stage(exclude=...) requires by_name=True")
    reject_str_exclude(exclude, "stage")


def _normalize_lock_timeout(timeout: str | timedelta) -> str:
    if isinstance(timeout, timedelta):
        ms = int(timeout.total_seconds() * 1000)
        if ms <= 0:
            raise QueryBuildError("Transaction.lock(timeout=...) must be > 0ms")
        return f"{ms}ms"
    text = timeout.strip()
    if not text:
        raise QueryBuildError(
            "Transaction.lock(timeout=...) must be a non-empty PostgreSQL duration"
        )
    return text


def _resolve_lock_targets(
    tables: Sequence[type[Table]], search_path: str | None
) -> list[tuple[str | None, str]]:
    if not tables:
        raise QueryBuildError("Transaction.lock() requires at least one pg.Table class")
    targets: list[tuple[str | None, str]] = []
    for tbl in tables:
        if not (isinstance(tbl, type) and issubclass(tbl, Table)) or tbl.__pg_abstract__:
            raise TypeError(f"Transaction.lock() expects concrete pg.Table classes, got {tbl!r}")
        root = (
            tbl.__pg_inheritance__.root
            if isinstance(tbl.__pg_inheritance__, StiVariantInfo)
            else tbl
        )
        targets.append((resolve_schema(root, search_path), root.__pg_table__))
    return targets


def compile_lock_table_batch(
    tables: Sequence[type[Table]],
    *,
    mode: TableLockMode,
    timeout: str | timedelta | None = None,
    nowait: bool = False,
    reason: str | None = None,
    search_path: str | None = None,
) -> list[RustCompiledQuery]:
    """Validate and compile 1-RTT `set_config('lock_timeout', ..., true)` + `LOCK TABLE`."""
    _require_enum(mode, TableLockMode, param="mode")
    targets = _resolve_lock_targets(tables, search_path)
    if timeout is not None and nowait:
        raise QueryBuildError("Transaction.lock() cannot combine timeout= with nowait=True")
    if timeout is None and not nowait:
        raise QueryBuildError(
            "Transaction.lock() requires either timeout=... or nowait=True "
            "(unbounded lock waits are disallowed)"
        )
    if mode is TableLockMode.ACCESS_EXCLUSIVE and (reason is None or not reason.strip()):
        raise QueryBuildError(
            "TableLockMode.ACCESS_EXCLUSIVE requires a non-empty reason=... explaining why "
            "blocking all readers and writers is necessary"
        )
    lock_q = RustCompiledQuery.compile_lock_table(targets, mode, nowait=nowait)
    if timeout is None:
        return [lock_q]
    set_q = compile_statement(
        select_expr(func("set_config", "lock_timeout", _normalize_lock_timeout(timeout), True)),
        search_path=search_path,
    )
    return [set_q, lock_q]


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


def _compile_stage_index(
    table: type[Table], index_on: Sequence[ColBase], init_key: str | None
) -> RustCompiledQuery:
    col_names = [c.name for c in index_on]
    idx_name = f"idx_{table.__pg_table__}_{'_'.join(col_names)}"
    idx_key = f"temp_idx:{table.__pg_table__}:{idx_name}" if init_key is not None else None
    return RustCompiledQuery.compile_temp_index(
        table.__pg_table__, idx_name, col_names, temp_init_key=idx_key
    )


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
        batch.append(
            compile_statement(
                _build_insert_many(table, rows, by_name=by_name, exclude=exclude),
                search_path=search_path,
            )
        )
    if index_on:
        batch.append(_compile_stage_index(table, index_on, init_key))
    if analyze:
        batch.append(RustCompiledQuery.compile_temp_analyze(table.__pg_table__))
    return batch


_DML_CLASSES = (Insert, InsertFromSelect, InsertMany, Update, Delete, Merge)


def _same_hydration_target(left: HydrationTarget, right: HydrationTarget) -> bool:
    if left is None or right is None:
        return False
    if left == right:
        return True
    for attr in ("__pg_tuple_post__", "__pg_into_plan__"):
        lv = getattr(left, attr, None)
        if lv is not None and lv == getattr(right, attr, None):
            return True
    return False


def _select_projected_col_pairs(stmt: Select[object]) -> list[tuple[str | None, ColBase | None]]:
    tbl = stmt._source.table if isinstance(stmt._source, TableSource) else None
    match stmt._projection:
        case AllTableCols():
            return (
                [(n, tbl.__pg_columns__[n]) for n in tbl.__pg_column_order__]
                if tbl is not None
                else []
            )
        case SelectedCols(cols=sel_cols, col_descs=descs):
            return [(cname, col) for (_, cname), col in zip(sel_cols, descs, strict=True)]
        case SelectedExprs() as proj:
            return exprs_projected_col_pairs(stmt._source, stmt._joins, tbl, proj)
        case _:
            assert_never(stmt._projection)


def _returning_col_name(ref: ReturningRefBase) -> str | None:
    if ref.output_alias is not None:
        return ref.output_alias
    if ref.kind == "expr":
        return None
    if ref.kind == "merge_action":
        return "merge_action"
    return ref.column


def _dml_returning_col_pairs(
    stmt: _ReturningMixin[Table],
) -> list[tuple[str | None, ColBase | None]]:
    if not stmt._returning_cols:
        return []
    return [
        (_returning_col_name(ref), col)
        for ref, col in zip(stmt._returning, stmt._returning_cols, strict=True)
    ]


def _stmt_projected_col_pairs(
    target: Executable[object] | _TaggableMixin | SetOpBase,
) -> list[tuple[str | None, ColBase | None]]:
    match target:
        case Returning(_stmt=inner):
            return _stmt_projected_col_pairs(inner)
        case WithQuery(_main=main) | WriteWithQuery(_main=main):
            return _stmt_projected_col_pairs(main)
        case SetOpBase(_left=left):
            return _stmt_projected_col_pairs(left)
        case Select():
            return _select_projected_col_pairs(target)
        case _ if isinstance(target, _DML_CLASSES):
            return _dml_returning_col_pairs(target)
        case _:  # pragma: no cover - unreachable for supported statements
            return []


def _wrap_into_if_flat(
    into_cls: type[object], source_stmt: Executable[object] | _TaggableMixin | SetOpBase
) -> type[object]:
    if hasattr(into_cls, "__pg_nested_plan__"):
        return into_cls
    col_map: dict[str, ColBase | None] = {
        name: col for name, col in _stmt_projected_col_pairs(source_stmt) if name is not None
    }
    return wrap_into_if_flat(into_cls, col_map)


def _tuple_hydration_target(
    target: Executable[object] | _TaggableMixin | SetOpBase,
) -> HydrationTarget:
    pairs = _stmt_projected_col_pairs(target)
    if not pairs:
        return None
    return build_tuple_hydration_target([col for _, col in pairs])


def hydration_target(stmt: Executable[object] | SetOpBase) -> HydrationTarget:
    """Pure function returning the hydration target class or `None`."""
    bound_cls: object = getattr(stmt, "_bound_hydrate_cls", _SENTINEL)
    if bound_cls is None or isinstance(bound_cls, type):
        return bound_cls
    if isinstance(stmt, Returning):
        if stmt._into is not None:
            return _wrap_into_if_flat(stmt._into, stmt._stmt)
        target: Executable[object] | _TaggableMixin | SetOpBase = stmt._stmt
    else:
        target = stmt
    if isinstance(into := getattr(target, "_into", None), type):
        return _wrap_into_if_flat(into, target)
    out: HydrationTarget
    match target:
        case Select(_source=TableSource(table=tbl), _projection=AllTableCols()):
            out = tbl
        case SetOpBase(_left=left, _right=right):
            left_h = hydration_target(left)
            out = left_h if _same_hydration_target(left_h, hydration_target(right)) else None
        case WithQuery(_main=main) | WriteWithQuery(_main=main):
            out = hydration_target(main)
        case Select():
            out = _tuple_hydration_target(target)
        case _ if isinstance(target, _DML_CLASSES):
            out = target._table if target._hydrate_table else _tuple_hydration_target(target)
        case Truncate():
            out = None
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
    by_tbl = select_tables_map(stmt._source, stmt._joins, tbl)
    return [
        (by_tbl.get(t, tbl) if t is not None else tbl).__pg_columns__.get(cname)
        for t, cname in sel_cols
    ]


def _is_text_result_pg_type(pg_type: str) -> bool:
    return pg_type.startswith("custom:") or pg_type.rstrip("[]") in _TEXT_RESULT_PG_TYPES


def _result_pg_types_for_stmt(
    stmt: Executable[object] | _TaggableMixin | SetOpBase,
) -> list[str | None] | None:
    out: list[str | None] | None
    match stmt:
        case Returning(_stmt=inner):
            out = _result_pg_types_for_stmt(inner)
        case WithQuery(_main=main) | WriteWithQuery(_main=main):
            out = _result_pg_types_for_stmt(main)
        case SetOpBase(_left=left):
            out = _result_pg_types_for_stmt(left)
        case Select(_source=TableSource(table=tbl), _projection=AllTableCols()):
            out = [c.pg_type if c is not None else None for c in _table_all_cols(tbl)]
        case Select(_source=TableSource(table=tbl), _projection=SelectedCols(cols=sel_cols)):
            out = [
                c.pg_type if c is not None else None
                for c in _selected_result_cols(stmt, tbl, sel_cols)
            ]
        case Select(_projection=SelectedCols(pg_types=pg_types)):
            out = list(pg_types)
        case Select(_projection=SelectedExprs(meta=meta)) if meta:
            out = [pg_ty for _, pg_ty in meta]
        case Insert() | InsertFromSelect() | InsertMany() | Update() | Delete() | Merge():
            out = _dml_result_pg_types(stmt)
        case _:
            out = None
    return out


def _dml_result_pg_types[T: Table](stmt: _ReturningMixin[T]) -> list[str | None] | None:
    if stmt._hydrate_table:
        return [c.pg_type if c is not None else None for c in _table_all_cols(stmt._table)]
    if not stmt._returning:
        return None
    cols = stmt._table.__pg_columns__
    return [
        r.pg_type
        if r.kind in ("expr", "source_col")
        else (
            "text"
            if r.kind == "merge_action"
            else (c.pg_type if (c := cols.get(r.column)) else None)
        )
        for r in stmt._returning
    ]


def _result_formats_for_stmt(stmt: Executable[object] | _TaggableMixin) -> list[int] | None:
    pg_types = _result_pg_types_for_stmt(stmt)
    if pg_types is not None and any(t is not None and _is_text_result_pg_type(t) for t in pg_types):
        return [0 if t is not None and _is_text_result_pg_type(t) else 1 for t in pg_types]
    return None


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
        case Insert():
            out = compile_insert(inner, search_path=sp)
        case InsertFromSelect():
            out = compile_insert_from_select(
                inner,
                schema=resolve_schema(inner._table, sp),
                compile_source=lambda q: compile_insert_source(
                    q, search_path=sp, hoist=hoist_insert_source
                ),
                compile_on_conflict=lambda tbl, spec: _compile_on_conflict(
                    tbl, spec, search_path=sp
                ),
            )
        case InsertMany():
            out = compile_insert_many(inner, search_path=sp)
        case Update():
            out = compile_update(inner, search_path=sp)
        case Delete():
            out = compile_delete(inner, search_path=sp)
        case Truncate():
            out = compile_truncate(inner, search_path=sp)
        case Merge():
            out = compile_merge(inner, search_path=sp)
        case _:
            raise TypeError(f"Unsupported statement type: {type(inner).__name__}")
    return out


def _compile_inner(inner: Executable[object] | _TaggableMixin, sp: str | None) -> RustCompiledQuery:
    if isinstance(inner, (Select, SetOp, Update, Delete, Merge)) and (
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
    # perf: direct getattr avoids @runtime_checkable Protocol MRO walk on every compile
    compile_bound = getattr(stmt, "_compile_bound", None)
    if compile_bound is not None:
        return compile_bound(search_path=search_path)
    timeout_ms: int | None = getattr(stmt, "_timeout_ms", None)
    inner: Executable[object] | _TaggableMixin = stmt._stmt if isinstance(stmt, Returning) else stmt
    compiled = _compile_inner(inner, search_path)
    if (formats := _result_formats_for_stmt(inner)) is not None:
        compiled = compiled.with_result_formats(formats)
    return compiled.with_statement_timeout(timeout_ms) if timeout_ms is not None else compiled
