"""Batch staging, table locking, TypeTable seed, and COPY IN preparation helpers."""

import math
from collections.abc import Mapping, Sequence
from datetime import timedelta

from pgdorm.enums import OnCommit, PoolMode, TableLockMode
from pgdorm.model import (
    ColBase,
    QueryBuildError,
    Table,
    TableMeta,
    TypeTable,
    TypeTableMeta,
)
from pgdorm.query._ast import insert_many
from pgdorm.query._clauses import StageOptions, UnsafeDmlError
from pgdorm.query._compile._compile import compile_statement
from pgdorm.query._compile._compile_dml import _apply_col_decorator, _extract_row_dict
from pgdorm.query._compile._compiled import CompiledQuery, CopyInPayload
from pgdorm.query._compile._ddl import CompiledDdl
from pgdorm.query._compile._ddl_alter import IndexDdlOptions, sql_create_index
from pgdorm.query._compile._ddl_validate import qual_ident, quote_ident, raise_value_error
from pgdorm.query._compile._helpers_extra import (
    build_keyed_fixpoint_plan,
    compile_attach_partition,
    compile_create_partition,
    compile_create_partitions,
    compile_detach_partition,
    resolve_partition_target,
    validate_keyed_state_table,
)
from pgdorm.query._compile._row_extract import (
    apply_col_decorator_list,
    extract_homogeneous_columns,
    get_table_extract_meta,
)
from pgdorm.query._compile._shape_hash import compute_shape_hash

_LOCK_MODE_SQL: dict[TableLockMode, str] = {
    TableLockMode.ACCESS_SHARE: "ACCESS SHARE",
    TableLockMode.ROW_SHARE: "ROW SHARE",
    TableLockMode.ROW_EXCLUSIVE: "ROW EXCLUSIVE",
    TableLockMode.SHARE_UPDATE_EXCLUSIVE: "SHARE UPDATE EXCLUSIVE",
    TableLockMode.SHARE: "SHARE",
    TableLockMode.SHARE_ROW_EXCLUSIVE: "SHARE ROW EXCLUSIVE",
    TableLockMode.EXCLUSIVE: "EXCLUSIVE",
    TableLockMode.ACCESS_EXCLUSIVE: "ACCESS EXCLUSIVE",
}


def _stage_index_ddls(tname: str, index_on: Sequence[object]) -> list[CompiledQuery]:
    out: list[CompiledQuery] = []
    for idx_item in index_on:
        cols = (idx_item,) if isinstance(idx_item, ColBase) else tuple(idx_item)  # ty: ignore[invalid-argument-type]
        col_names = tuple(c.name if isinstance(c, ColBase) else str(c) for c in cols)
        idx_name = f"idx_{tname}_{'_'.join(col_names)}"
        idx_sql = sql_create_index(
            "pg_temp", tname, idx_name, col_names, options=IndexDdlOptions(if_not_exists=True)
        )
        out.append(_ddl_to_query(CompiledDdl(sql=idx_sql)))
    return out


def compile_stage_batch(
    table: type[Table],
    rows: Sequence[object],
    options: StageOptions | None = None,
    *,
    by_name: bool = False,
    exclude: Sequence[object] | None = None,
    pool_mode: PoolMode = PoolMode.DIRECT,
) -> list[CompiledQuery]:
    """Compile temp-table staging batch: CREATE TEMP TABLE, INSERT, CREATE INDEX, ANALYZE."""
    if not isinstance(pool_mode, PoolMode):
        raise TypeError(f"pool_mode expects a PoolMode enum, got {type(pool_mode).__name__}")
    if (
        not isinstance(table, TableMeta)
        or table is Table
        or not getattr(table, "__pg_temp_mode__", None)
    ):
        raise_value_error(
            f"compile_stage_batch() requires a temp Table (temp=OnCommit.*), got {table!r}"
        )
    temp_mode: OnCommit | None = getattr(table, "__pg_temp_mode__", None)
    if pool_mode is PoolMode.TRANSACTION and temp_mode is not OnCommit.DROP:
        raise_value_error(
            "Temp table with OnCommit.DELETE_ROWS is forbidden under "
            "pool_mode=PoolMode.TRANSACTION; use temp=OnCommit.DROP"
        )
    if options is not None and not isinstance(options, StageOptions):
        raise TypeError(
            f"compile_stage_batch() expects a StageOptions instance, got {type(options).__name__}"
        )
    opts = options or StageOptions()
    tname = str(getattr(table, "__pg_table__", table.__name__.lower()))
    batch: list[CompiledQuery] = [
        _ddl_to_query(CompiledDdl.create_table(table._to_ir_spec(), if_not_exists=True))
    ]
    if rows:
        eff_by_name = by_name or getattr(opts, "by_name", False)
        eff_exclude = exclude if exclude is not None else getattr(opts, "exclude", None)
        batch.append(
            compile_statement(insert_many(table, rows, by_name=eff_by_name, exclude=eff_exclude))
        )
    batch.extend(_stage_index_ddls(tname, opts.index_on))
    if opts.analyze:
        batch.append(_ddl_to_query(CompiledDdl.analyze_table("pg_temp", tname)))
    return batch


def _ddl_to_query(ddl: CompiledDdl) -> CompiledQuery:
    return CompiledQuery(
        sql=ddl.sql,
        params=(),
        param_types=(),
        param_oids=(),
        shape_hash=compute_shape_hash(ddl.sql, ()),
        cacheable=False,
        requires_pg19=ddl.requires_pg19,
    )


def _validate_lock_batch_args(
    tables: Sequence[type[Table]],
    mode: TableLockMode,
    timeout: float | timedelta | None,
    nowait: bool,
    reason: str | None,
) -> None:
    if not tables:
        raise_value_error("compile_lock_table_batch() requires at least one concrete Table")
    if timeout is not None and nowait:
        raise_value_error("compile_lock_table_batch() cannot combine timeout= with nowait=True")
    if timeout is None and not nowait:
        raise_value_error("compile_lock_table_batch() requires either timeout=... or nowait=True")
    if mode is TableLockMode.ACCESS_EXCLUSIVE and (
        not isinstance(reason, str) or not reason.strip()
    ):
        raise_value_error("ACCESS_EXCLUSIVE requires a non-empty reason=...")


def _lock_target_ref(tbl: object) -> str:
    if not isinstance(tbl, TableMeta) or tbl is Table or getattr(tbl, "__pg_abstract__", False):
        raise TypeError(f"compile_lock_table_batch() requires concrete pg.Table, got {tbl!r}")
    schema = (
        "pg_temp" if getattr(tbl, "__pg_temp_mode__", None) else getattr(tbl, "__pg_schema__", None)
    )
    tname = str(getattr(tbl, "__pg_table__", tbl.__name__.lower()))
    return qual_ident(schema, tname)


def compile_lock_table_batch(
    tables: Sequence[type[Table]],
    *,
    mode: TableLockMode,
    timeout: float | timedelta | None = None,
    nowait: bool = False,
    reason: str | None = None,
) -> list[CompiledQuery]:
    """Compile deadlock-free sorted `LOCK TABLE ... IN <mode> MODE` with optional `lock_timeout`."""
    _validate_lock_batch_args(tables, mode, timeout, nowait, reason)
    out: list[CompiledQuery] = []
    if timeout is not None:
        ms = _validate_lock_timeout_ms(timeout)
        sql_cfg = "SELECT set_config($1, $2, $3)"
        out.append(
            CompiledQuery(
                sql=sql_cfg,
                params=("lock_timeout", f"{ms}ms", True),
                param_types=("TEXT", "TEXT", "BOOLEAN"),
                param_oids=(25, 25, 16),
                shape_hash=compute_shape_hash(sql_cfg, ("TEXT", "TEXT", "BOOLEAN")),
            )
        )
    unique_sorted = sorted({_lock_target_ref(tbl) for tbl in tables})
    nw = " NOWAIT" if nowait else ""
    lock_sql = f"LOCK TABLE {', '.join(unique_sorted)} IN {_LOCK_MODE_SQL[mode]} MODE{nw}"
    out.append(
        CompiledQuery(
            sql=lock_sql,
            params=(),
            param_types=(),
            param_oids=(),
            shape_hash=compute_shape_hash(lock_sql, ()),
            cacheable=False,
        )
    )
    return out


def _validate_lock_timeout_ms(timeout: float | timedelta) -> int:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float, timedelta)):
        raise TypeError("timeout= must be float seconds or timedelta")
    secs = timeout.total_seconds() if isinstance(timeout, timedelta) else float(timeout)
    if not math.isfinite(secs) or secs <= 0:
        raise_value_error(f"timeout= requires a positive finite duration, got {timeout!r}")
    return max(1, round(secs * 1000))


def compile_type_table_seed(
    type_table: type[TypeTable],
    *,
    search_path: str | None = None,
) -> tuple[str, tuple[object, ...]]:
    """Compile idempotent `INSERT INTO <type_table> VALUES ... ON CONFLICT (<pk>) DO NOTHING`."""
    schema = getattr(type_table, "__pg_schema__", None) or search_path
    tname = str(getattr(type_table, "__pg_table__", type_table.__name__.lower()))
    pk_col = f"{tname}_id"
    placeholders: list[str] = []
    params: list[object] = []
    idx = 1
    for m in type_table:
        placeholders.append(f"(${idx}, ${idx + 1})")
        params.append(int(m.value))
        params.append(m.name.lower())
        idx += 2
    sql = (
        f"INSERT INTO {qual_ident(schema, tname)} ({quote_ident(pk_col)}, code)\n"
        f"VALUES {', '.join(placeholders)}\n"
        f"ON CONFLICT ({quote_ident(pk_col)}) DO NOTHING"
    )
    return sql, tuple(params)


def _validate_copy_in_target(
    table: object,
    *,
    by_name: bool,
    exclude: Sequence[object] | None,
    pool_mode: PoolMode,
) -> tuple[type[Table], OnCommit | None]:
    if isinstance(table, TypeTableMeta):
        raise UnsafeDmlError(f"Cannot COPY IN into TypeTable '{table.__name__}'")
    if (
        not isinstance(table, TableMeta)
        or table is Table
        or getattr(table, "__pg_abstract__", False)
    ):
        raise QueryBuildError(f"copy_in() cannot target abstract or non-concrete Table {table!r}")
    if getattr(table, "__pg_read_only__", False):
        raise UnsafeDmlError(
            f"Cannot COPY IN into read-only table '{table.__name__}' (read_only=True)"
        )
    temp_mode: OnCommit | None = getattr(table, "__pg_temp_mode__", None)
    if (
        pool_mode is PoolMode.TRANSACTION
        and temp_mode is not None
        and temp_mode is not OnCommit.DROP
    ):
        raise QueryBuildError("copy_in() under PoolMode.TRANSACTION requires temp=OnCommit.DROP")
    if exclude is not None:
        if not by_name:
            raise QueryBuildError("copy_in(exclude=...) requires by_name=True")
        if isinstance(exclude, (str, bytes)):
            raise QueryBuildError("copy_in(exclude=...) expects a sequence, not a bare str")
    return table, temp_mode  # ty: ignore[invalid-explicit-return]


def _check_copy_in_consistency(
    t_cols: Mapping[str, ColBase],
    col_names: Sequence[str],
    extracted: Sequence[tuple[dict[str, object], set[str]]],
) -> None:
    for cname in col_names:
        col = t_cols[cname]
        has_default = (
            getattr(col, "identity", False) or getattr(col, "default_sql", None) is not None
        )
        if not has_default:
            continue
        has_present = any(cname in d for d, _ in extracted)
        has_missing = any(cname not in d for d, _ in extracted)
        if has_present and has_missing:
            raise QueryBuildError(
                f"copy_in() cannot mix omitted server-default values on column '{cname}'"
            )


def prepare_copy_in(
    table: type[Table],
    rows: Sequence[object],
    *,
    by_name: bool = False,
    exclude: Sequence[object] | None = None,
    pool_mode: PoolMode = PoolMode.DIRECT,
) -> CopyInPayload | None:
    """Validate and extract columnar binary `COPY IN` payload, or `None` for empty `rows`."""
    tbl, temp_mode = _validate_copy_in_target(
        table, by_name=by_name, exclude=exclude, pool_mode=pool_mode
    )
    if not rows:
        return None
    excl = tuple(c.name if isinstance(c, ColBase) else str(c) for c in (exclude or ()))
    meta = get_table_extract_meta(tbl)
    hom = extract_homogeneous_columns(tbl, rows, by_name=by_name, exclude=excl, overrides=())
    if hom is not None:
        col_names, raw_arrays, _ = hom
        arrays = [
            apply_col_decorator_list(meta.col_map[c], arr)
            for c, arr in zip(col_names, raw_arrays, strict=True)
        ]
    else:
        t_cols: Mapping[str, ColBase] = getattr(tbl, "__pg_columns__", {})
        extracted = [
            _extract_row_dict(tbl, r, by_name=by_name, exclude=excl, overrides=()) for r in rows
        ]
        col_names = [c for c in t_cols if any(c in d for d, _ in extracted)]
        _check_copy_in_consistency(t_cols, col_names, extracted)
        arrays = [
            [_apply_col_decorator(t_cols[c], d.get(c)) for d, _ in extracted] for c in col_names
        ]
    if not col_names:
        raise QueryBuildError(f"copy_in() on {tbl.__name__} requires at least one populated column")
    param_types = [meta.col_map[c].pg_info.sql for c in col_names]
    param_oids = [meta.col_map[c].pg_info.oid for c in col_names]
    schema = "pg_temp" if temp_mode else getattr(tbl, "__pg_schema__", None)
    tname = str(getattr(tbl, "__pg_table__", tbl.__name__.lower()))
    return CopyInPayload(
        schema=schema,
        table=tname,
        columns=tuple(col_names),
        column_arrays=tuple(arrays),
        param_types=tuple(param_types),
        param_oids=tuple(param_oids),
    )


__all__ = [
    "build_keyed_fixpoint_plan",
    "compile_attach_partition",
    "compile_create_partition",
    "compile_create_partitions",
    "compile_detach_partition",
    "compile_lock_table_batch",
    "compile_stage_batch",
    "compile_type_table_seed",
    "prepare_copy_in",
    "resolve_partition_target",
    "validate_keyed_state_table",
]
