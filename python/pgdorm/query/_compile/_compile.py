"""Statement compilation coordinator, hydration targets, and wire result formats."""

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import timedelta

from pgdorm._pgdorm import RustCompiledQuery, RustPgType
from pgdorm.enums import OnCommit, PoolMode, TableLockMode, _require_enum
from pgdorm.model import (
    ColBase,
    PgValue,
    QueryBuildError,
    StiVariantInfo,
    Table,
    func,
)
from pgdorm.query._ast import (
    Delete,
    Insert,
    InsertFromSelect,
    InsertMany,
    Merge,
    Select,
    SetOp,
    SetOpBase,
    Truncate,
    Update,
    WithQuery,
    WriteWithQuery,
    _build_insert_many,
    compile_insert_from_select,
    select_expr,
)
from pgdorm.query._clauses import (
    Executable,
    Returning,
    _TaggableMixin,
    build_insert_many_plan,
    ensure_writable,
    extract_plan_columns,
    extract_table_columns,
    reject_str_exclude,
    resolve_typed_insert_many,
    validate_temp_table_for_pool_mode,
)
from pgdorm.query._compile._compile_coverage import (
    extract_coverage_cols,
    extract_coverage_meta,
    extract_not_null_cols,
    extract_unprobeable_ack_reason,
    table_not_null_cols,
    table_range_cols,
)
from pgdorm.query._compile._compile_ctes import (
    collect_unbound_ctes,
    compile_insert_source,
    compile_set_op,
    compile_with_query,
)
from pgdorm.query._compile._compile_ddl import resolve_schema
from pgdorm.query._compile._compile_dml import (
    _compile_on_conflict,
    compile_delete,
    compile_insert,
    compile_insert_many,
    compile_merge,
    compile_truncate,
    compile_update,
)
from pgdorm.query._compile._compile_hydrate import (
    HydrationTarget,
    _result_formats_for_stmt,
    hydration_target,
)
from pgdorm.query._compile._compile_select import compile_select

__all__ = [
    "CompiledQuery",
    "HydrationTarget",
    "StageOptions",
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


@dataclass(frozen=True, kw_only=True, slots=True)
class StageOptions:
    """Options for `tx.stage(...)`, `pipe.stage(...)`, and `compile_stage_batch(...)`."""

    index_on: Sequence[ColBase] = ()
    analyze: bool = True
    by_name: bool = False
    exclude: Sequence[ColBase | str] = ()

    def __post_init__(self) -> None:
        if not self.by_name and self.exclude:
            raise QueryBuildError("StageOptions(exclude=...) requires by_name=True")
        reject_str_exclude(self.exclude, "stage")


_DEFAULT_STAGE_OPTIONS = StageOptions()


def _normalize_lock_timeout(timeout: float | timedelta) -> str:
    if isinstance(timeout, bool):
        raise TypeError(
            f"Transaction.lock(timeout=...) expects float seconds or timedelta, got {timeout!r}"
        )
    if isinstance(timeout, timedelta):
        secs = timeout.total_seconds()
    elif isinstance(timeout, (int, float)):
        secs = float(timeout)
    else:
        raise TypeError(
            "Transaction.lock(timeout=...) expects float seconds or timedelta, "
            f"got {type(timeout).__name__} ({timeout!r})"
        )
    if not math.isfinite(secs) or secs <= 0:
        raise QueryBuildError(
            f"Transaction.lock(timeout=...) must be a positive finite duration, got {timeout!r}"
        )
    ms = max(1, round(secs * 1000))
    return f"{ms}ms"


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
    timeout: float | timedelta | None = None,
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
    options: StageOptions = _DEFAULT_STAGE_OPTIONS,
    *,
    search_path: str | None = None,
    pool_mode: PoolMode = PoolMode.DIRECT,
) -> list[RustCompiledQuery]:
    if not isinstance(options, StageOptions):
        raise TypeError(
            f"compile_stage_batch(options=...) expects a StageOptions instance, "
            f"got {type(options).__name__}"
        )
    validate_temp_table_for_pool_mode(table, pool_mode, context="stage()", kind="staging")
    init_key = (
        f"temp:{table.__pg_table__}" if table.__pg_temp_mode__ is OnCommit.DELETE_ROWS else None
    )
    batch = RustCompiledQuery.compile_temp_ddl(table._to_ir_spec(), temp_init_key=init_key)
    if rows:
        batch.append(
            compile_statement(
                _build_insert_many(table, rows, by_name=options.by_name, exclude=options.exclude),
                search_path=search_path,
            )
        )
    if options.index_on:
        batch.append(_compile_stage_index(table, options.index_on, init_key))
    if options.analyze:
        batch.append(RustCompiledQuery.compile_temp_analyze(table.__pg_table__))
    return batch


@dataclass(frozen=True, kw_only=True, slots=True)
class CopyInPayload:
    """Validated columnar arrays ready for PostgreSQL binary/text `COPY FROM STDIN`."""

    schema: str | None
    table: str
    columns: list[str]
    column_types: list[RustPgType]
    column_arrays: list[list[PgValue]]


def prepare_copy_in[T: Table](
    table: type[T],
    rows: Sequence[object],
    *,
    by_name: bool = False,
    exclude: Sequence[ColBase | str] = (),
    search_path: str | None = None,
    pool_mode: PoolMode = PoolMode.DIRECT,
) -> CopyInPayload | None:
    """Validate and extract columnar arrays for `COPY FROM STDIN`; returns `None` when empty."""
    if table.__pg_abstract__:
        raise QueryBuildError(f"Cannot COPY into abstract table {table.__name__!r}")
    ensure_writable(table, "COPY into")
    if table.__pg_temp_mode__ is not None:
        validate_temp_table_for_pool_mode(table, pool_mode, context="copy_in()", kind="COPY")
    if by_name:
        reject_str_exclude(exclude, "copy_in")
    elif exclude:
        raise QueryBuildError("copy_in(exclude=...) requires by_name=True")
    if not rows:
        return None
    if by_name:
        plan = build_insert_many_plan(table, tuple(rows), exclude=exclude)
        cols, col_arrays, col_defaults = extract_plan_columns(table, plan)
    else:
        typed_rows = resolve_typed_insert_many(table, rows)
        cols, col_arrays, col_defaults = extract_table_columns(table, typed_rows)
    if col_defaults is not None:
        raise QueryBuildError(
            "copy_in() cannot mix omitted server-default values with explicit values in the same "
            "column across rows; pass uniform columns or use insert_many() instead."
        )
    if not cols:
        raise QueryBuildError(
            f"copy_in({table.__name__}, ...) requires at least one populated column; "
            "use insert_many() for all-default rows."
        )
    col_types = [table.__pg_columns__[name].rust_pg_type for name in cols]
    return CopyInPayload(
        schema=resolve_schema(table, search_path),
        table=table.__pg_table__,
        columns=cols,
        column_types=col_types,
        column_arrays=col_arrays,
    )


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
