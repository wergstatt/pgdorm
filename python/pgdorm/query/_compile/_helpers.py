"""Batch staging, table locking, TypeTable seed, and COPY IN preparation helpers."""

import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import timedelta

from pgdorm.enums import OnCommit, PoolMode, TableLockMode
from pgdorm.model import (
    ColBase,
    PartitionBounds,
    QueryBuildError,
    ResolvedIndex,
    Table,
    TableMeta,
    TypeTable,
    TypeTableMeta,
)
from pgdorm.query._ast import (
    Executable,
    KeyedSeed,
    KeyedStepInput,
    Select,
    build_insert_many,
    insert,
    is_concrete_table,
    truncate,
    unwrap_table_cls,
)
from pgdorm.query._clauses import (
    StageOptions,
    UnsafeDmlError,
    qual_ident,
    quote_ident,
    raise_value_error,
)
from pgdorm.query._compile._compile import compile_statement
from pgdorm.query._compile._compile_core import target_table_of
from pgdorm.query._compile._compiled import CompiledQuery, CopyInPayload, KeyedFixpointPlan
from pgdorm.query._compile._ddl import CompiledDdl
from pgdorm.query._compile._row_extract import (
    apply_col_decorator,
    apply_col_decorator_list,
    extract_homogeneous_columns,
    extract_row_dict,
    get_table_extract_meta,
)
from pgdorm.query._compile._shape_hash import compute_shape_hash
from pgdorm.query._compile._sql_fmt import (
    Ident,
    QualIdent,
    Sql,
    SqlLit,
    render_sql_template,
)
from pgdorm.query._compile._writer import SqlWriter


def resolve_partition_target(
    target: str | type[Table], default_schema: str | None
) -> tuple[str | None, str]:
    """Resolve a partition name or Table class into `(schema, table_name)`."""
    if is_concrete_table(target):
        tbl = unwrap_table_cls(target)
        meta = tbl.__pg_meta__
        return (
            meta.schema or default_schema,
            meta.table or tbl.__name__.lower(),
        )
    if not isinstance(target, str) or not target.strip():
        raise QueryBuildError(f"Invalid partition target: {target!r}")
    if "." in target:
        sc, nm = target.split(".", 1)
        return sc.strip(), nm.strip()
    return default_schema, target.strip()


def compile_create_partition(
    parent: type[Table],
    *,
    name: str,
    bounds: PartitionBounds,
    if_not_exists: bool = True,
) -> CompiledDdl:
    """Compile `CREATE TABLE [IF NOT EXISTS] <part> PARTITION OF <parent> ...`."""
    if not isinstance(bounds, PartitionBounds):
        raise QueryBuildError(f"bounds= must be a PartitionBounds, got {type(bounds).__name__}")
    meta = parent.__pg_meta__
    strategy = meta.partition_by.strategy.value if meta.partition_by is not None else None
    for_values, is_default = bounds.to_sql(expected_strategy=strategy)
    p_schema = meta.schema
    p_table = meta.table or parent.__name__.lower()
    part_schema, part_name = resolve_partition_target(name, p_schema)
    return CompiledDdl.create_partition(
        p_schema,
        p_table,
        part_name,
        for_values=for_values,
        is_default=is_default,
        if_not_exists=if_not_exists,
        part_schema=part_schema,
    )


def compile_attach_partition(
    parent: type[Table],
    name: str | type[Table],
    *,
    bounds: PartitionBounds,
) -> CompiledDdl:
    """Compile `ALTER TABLE <parent> ATTACH PARTITION <part> ...`."""
    if not isinstance(bounds, PartitionBounds):
        raise QueryBuildError(f"bounds= must be a PartitionBounds, got {type(bounds).__name__}")
    meta = parent.__pg_meta__
    strategy = meta.partition_by.strategy.value if meta.partition_by is not None else None
    for_values, is_default = bounds.to_sql(expected_strategy=strategy)
    p_schema = meta.schema
    p_table = meta.table or parent.__name__.lower()
    part_schema, part_name = resolve_partition_target(name, p_schema)
    return CompiledDdl.attach_partition(
        p_schema,
        p_table,
        part_name,
        for_values=for_values,
        is_default=is_default,
        part_schema=part_schema,
    )


def compile_detach_partition(
    parent: type[Table],
    name: str | type[Table],
    *,
    concurrently: bool = False,
    finalize: bool = False,
) -> CompiledDdl:
    """Compile `ALTER TABLE <parent> DETACH PARTITION <part> [CONCURRENTLY|FINALIZE]`."""
    if concurrently and finalize:
        raise_value_error(
            "compile_detach_partition() cannot combine concurrently=True and finalize=True"
        )
    p_meta = parent.__pg_meta__
    p_schema = p_meta.schema
    p_table = p_meta.table or parent.__name__.lower()
    part_schema, part_name = resolve_partition_target(name, p_schema)
    return CompiledDdl.detach_partition(
        p_schema,
        p_table,
        part_name,
        concurrently=concurrently,
        finalize=finalize,
        part_schema=part_schema,
    )


def validate_keyed_state_table(state_table: type[Table], pool_mode: PoolMode) -> None:
    """Validate that `state_table` is a concrete temp Table with `pg.pk()`."""
    if (
        not isinstance(state_table, TableMeta)
        or state_table is Table
        or state_table.__pg_meta__.abstract
    ):
        raise QueryBuildError(
            f"iterate_keyed() state_table must be a concrete pg.Table subclass, got {state_table!r}"
        )
    meta = state_table.__pg_meta__
    if meta.temp_mode is None:
        raise QueryBuildError(
            f"iterate_keyed() state_table '{state_table.__name__}' must be temp=OnCommit.*"
        )
    if pool_mode is PoolMode.TRANSACTION and meta.temp_mode is not OnCommit.DROP:
        raise QueryBuildError(
            f"iterate_keyed() under PoolMode.TRANSACTION requires temp=OnCommit.DROP "
            f"on '{state_table.__name__}'"
        )
    if not meta.pk_order:
        raise QueryBuildError(
            f"iterate_keyed() state_table '{state_table.__name__}' requires a pg.pk() primary key"
        )


def build_keyed_fixpoint_plan[T: Table](
    state_table: type[T],
    *,
    seed: KeyedSeed = None,
    step: KeyedStepInput[T],
    create_ddl: bool = True,
    reset_existing: bool = False,
    pool_mode: PoolMode = PoolMode.DIRECT,
) -> KeyedFixpointPlan:
    """Build a validated `KeyedFixpointPlan` for `iterate_keyed(...)`."""
    validate_keyed_state_table(state_table, pool_mode)
    ddls: tuple[CompiledDdl, ...] = (
        tuple(CompiledDdl.create_table_from_ir(state_table._to_ir_spec(), if_not_exists=True))
        if create_ddl
        else ()
    )
    reset_stmt = truncate(state_table) if reset_existing else None
    seed_stmt = _normalize_keyed_seed(state_table, seed)
    step_stmts = _normalize_keyed_steps(state_table, step)
    tracked = tuple(idx for idx, st in enumerate(step_stmts) if target_table_of(st) is state_table)
    if not tracked:
        raise QueryBuildError(
            f"iterate_keyed() step must contain at least one DML statement targeting "
            f"{state_table.__name__}"
        )
    return KeyedFixpointPlan(
        state_table=state_table,
        ddl=ddls,
        reset_stmt=reset_stmt,
        seed_stmt=seed_stmt,
        step_stmts=step_stmts,
        tracked_indices=tracked,
    )


def _normalize_keyed_seed(state_table: type[Table], seed: KeyedSeed) -> Executable[object] | None:
    if seed is None:
        return None
    if isinstance(seed, Select):
        return insert(state_table).from_select(seed)
    if isinstance(seed, Executable):
        if target_table_of(seed) is not state_table:
            raise QueryBuildError(
                f"iterate_keyed() seed statement must target {state_table.__name__}"
            )
        return seed
    raise QueryBuildError(
        f"iterate_keyed() seed must be a Select or DML Executable, got {type(seed).__name__}"
    )


def _normalize_keyed_steps[T: Table](
    state_table: type[T], step: KeyedStepInput[T]
) -> tuple[Executable[object], ...]:
    raw = step(state_table) if callable(step) else step
    if isinstance(raw, Executable):
        return (raw,)
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        if not raw:
            raise QueryBuildError("iterate_keyed() step requires at least one statement")
        out: list[Executable[object]] = []
        for item in raw:
            if not isinstance(item, Executable):
                raise QueryBuildError(
                    f"Every iterate_keyed() step item must be Executable, got {type(item).__name__}"
                )
            out.append(item)
        return tuple(out)
    raise QueryBuildError("iterate_keyed() step expects an Executable or sequence of Executables")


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
        if isinstance(idx_item, ColBase):
            cols: tuple[object, ...] = (idx_item,)
        else:
            assert isinstance(idx_item, Iterable)
            cols = tuple(idx_item)
        col_names = tuple(c.name if isinstance(c, ColBase) else str(c) for c in cols)
        idx_name = f"idx_{tname}_{'_'.join(col_names)}"
        idx_ddl = CompiledDdl.create_index(
            ResolvedIndex(name=idx_name, columns=col_names),
            if_not_exists=True,
            schema="pg_temp",
            table=tname,
        )
        out.append(_ddl_to_query(idx_ddl))
    return out


def _check_stage_pk_consistency(
    table: type[Table],
    rows: Sequence[object],
    *,
    by_name: bool,
    exclude: Sequence[ColBase | str] | None,
) -> None:
    if by_name or len(rows) < 2:
        return
    meta = table.__pg_meta__
    excl = tuple(c.name if isinstance(c, ColBase) else str(c) for c in (exclude or ()))
    excl_set = set(excl)
    id_pks = [c for c in meta.pk_order if c not in excl_set and meta.columns[c].identity]
    if not id_pks:
        return
    first = rows[0]
    if isinstance(first, Table) and type(first) is table:
        mask0 = first._pg_supplied_mask
        if all(
            isinstance(r, Table) and type(r) is table and r._pg_supplied_mask == mask0 for r in rows
        ):
            return
    extracted = [
        extract_row_dict(table, r, by_name=False, exclude=excl, overrides=()) for r in rows
    ]
    for cname in id_pks:
        has_present = any(cname in d for d, _ in extracted)
        has_missing = any(cname not in d for d, _ in extracted)
        if has_present and has_missing:
            raise QueryBuildError(
                f"stage() cannot mix rows with and without identity primary key '{cname}' "
                f"on {table.__name__}"
            )


def compile_stage_batch(
    table: type[Table],
    rows: Sequence[object],
    options: StageOptions | None = None,
    *,
    by_name: bool = False,
    exclude: Sequence[ColBase | str] | None = None,
    pool_mode: PoolMode = PoolMode.DIRECT,
) -> list[CompiledQuery]:
    """Compile temp-table staging batch: CREATE TEMP TABLE, INSERT, CREATE INDEX, ANALYZE."""
    if not isinstance(pool_mode, PoolMode):
        raise TypeError(f"pool_mode expects a PoolMode enum, got {type(pool_mode).__name__}")
    if not isinstance(table, TableMeta) or table is Table or table.__pg_meta__.temp_mode is None:
        raise_value_error(
            f"compile_stage_batch() requires a temp Table (temp=OnCommit.*), got {table!r}"
        )
    meta = table.__pg_meta__
    if pool_mode is PoolMode.TRANSACTION and meta.temp_mode is not OnCommit.DROP:
        raise_value_error(
            "Temp table with OnCommit.DELETE_ROWS is forbidden under "
            "pool_mode=PoolMode.TRANSACTION; use temp=OnCommit.DROP"
        )
    if options is not None and not isinstance(options, StageOptions):
        raise TypeError(
            f"compile_stage_batch() expects a StageOptions instance, got {type(options).__name__}"
        )
    opts = options or StageOptions()
    tname = meta.table or table.__name__.lower()
    batch: list[CompiledQuery] = [
        _ddl_to_query(CompiledDdl.create_table(table._to_ir_spec(), if_not_exists=True))
    ]
    if rows:
        eff_by_name = by_name or opts.by_name
        eff_exclude = exclude if exclude is not None else opts.exclude
        _check_stage_pk_consistency(table, rows, by_name=eff_by_name, exclude=eff_exclude)
        batch.append(
            compile_statement(
                build_insert_many(table, rows, by_name=eff_by_name, exclude=eff_exclude)
            )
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
    if not isinstance(tbl, TableMeta) or tbl is Table or tbl.__pg_meta__.abstract:
        raise TypeError(f"compile_lock_table_batch() requires concrete pg.Table, got {tbl!r}")
    meta = tbl.__pg_meta__
    schema = "pg_temp" if meta.temp_mode is not None else meta.schema
    tname = meta.table or tbl.__name__.lower()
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
    meta = type_table.__pg_meta__
    schema = meta.schema or search_path
    tname = meta.table or type_table.__name__.lower()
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
        not (isinstance(table, type) and issubclass(table, Table))
        or table is Table
        or table.__pg_meta__.abstract
    ):
        raise QueryBuildError(f"copy_in() cannot target abstract or non-concrete Table {table!r}")
    meta = table.__pg_meta__
    if meta.read_only:
        raise UnsafeDmlError(
            f"Cannot COPY IN into read-only table '{table.__name__}' (read_only=True)"
        )
    temp_mode = meta.temp_mode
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
    return table, temp_mode


def _check_copy_in_consistency(
    t_cols: Mapping[str, ColBase],
    col_names: Sequence[str],
    extracted: Sequence[tuple[dict[str, object], set[str]]],
) -> None:
    for cname in col_names:
        col = t_cols[cname]
        has_default = col.identity or col.default_sql is not None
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
        t_cols = tbl.__pg_meta__.columns
        extracted = [
            extract_row_dict(tbl, r, by_name=by_name, exclude=excl, overrides=()) for r in rows
        ]
        col_names = [c for c in t_cols if any(c in d for d, _ in extracted)]
        _check_copy_in_consistency(t_cols, col_names, extracted)
        arrays = [
            [apply_col_decorator(t_cols[c], d.get(c)) for d, _ in extracted] for c in col_names
        ]
    if not col_names:
        raise QueryBuildError(f"copy_in() on {tbl.__name__} requires at least one populated column")
    param_types = [meta.col_map[c].pg_info.sql for c in col_names]
    param_oids = [meta.col_map[c].pg_info.oid for c in col_names]
    tbl_meta = tbl.__pg_meta__
    schema = "pg_temp" if temp_mode else tbl_meta.schema
    tname = tbl_meta.table or tbl.__name__.lower()
    return CopyInPayload(
        schema=schema,
        table=tname,
        columns=tuple(col_names),
        column_arrays=tuple(arrays),
        param_types=tuple(param_types),
        param_oids=tuple(param_oids),
    )


def _fk_precheck_sql(
    target: QualIdent,
    columns: Sequence[str],
    ref_schema: str | None,
    ref_table: str | None,
    ref_columns: Sequence[str],
) -> str:
    if not ref_table or not columns or len(columns) != len(ref_columns):
        raise QueryBuildError("foreign_key precheck requires matching columns and ref_table")
    writer = SqlWriter()
    non_null = Sql(writer.render_conjunction([f"_s.{quote_ident(c)} IS NOT NULL" for c in columns]))
    eq = Sql(
        writer.render_conjunction(
            [
                f"_r.{quote_ident(rc)} = _s.{quote_ident(c)}"
                for c, rc in zip(columns, ref_columns, strict=True)
            ]
        )
    )
    ref_target = QualIdent(ref_schema, ref_table)
    return render_sql_template(
        t"SELECT 1 FROM {target} AS _s WHERE {non_null} "
        t"AND NOT EXISTS (SELECT 1 FROM {ref_target} AS _r WHERE {eq}) LIMIT 1"
    )


def compile_constraint_precheck(
    kind: str,
    schema: str | None,
    table: str,
    *,
    columns: Sequence[str] = (),
    check_expr_sql: str | None = None,
    ref_schema: str | None = None,
    ref_table: str | None = None,
    ref_columns: Sequence[str] = (),
) -> CompiledQuery:
    """Compile a `LIMIT 1` violating-row pre-check query for NOT NULL, CHECK, or FK constraints."""
    target = QualIdent(schema, table)
    if kind == "not_null":
        if len(columns) != 1:
            raise QueryBuildError("not_null precheck requires exactly one column")
        sql = render_sql_template(
            t"SELECT 1 FROM {target} WHERE {Ident(columns[0])} IS NULL LIMIT 1"
        )
    elif kind == "check":
        if not check_expr_sql:
            raise QueryBuildError("check precheck requires check_expr_sql")
        sql = render_sql_template(
            t"SELECT 1 FROM {target} WHERE NOT ({Sql(check_expr_sql)}) LIMIT 1"
        )
    elif kind == "foreign_key":
        sql = _fk_precheck_sql(target, columns, ref_schema, ref_table, ref_columns)
    else:
        raise QueryBuildError(f"Unsupported constraint precheck kind: {kind!r}")
    return CompiledQuery(sql=sql, params=(), op_tag="select", cacheable=False)


def compile_sync_identity_sequence(
    schema: str | None,
    table: str,
    column: str,
    *,
    source_schema: str | None = None,
    source_table: str | None = None,
) -> CompiledQuery:
    """Compile a `setval(pg_get_serial_sequence(...), MAX(col) + 1, false)` query."""
    src_sch = schema if source_schema is None else source_schema
    src_tbl = table if source_table is None else source_table
    seq_target = qual_ident(schema, table)
    src_ref = QualIdent(src_sch, src_tbl)
    sql = render_sql_template(
        t"SELECT setval(pg_get_serial_sequence({SqlLit(seq_target)}, {SqlLit(column)}), "
        t"GREATEST(COALESCE((SELECT MAX({Ident(column)}) FROM {src_ref}), 0) + 1, 1), false)"
    )
    return CompiledQuery(sql=sql, params=(), op_tag="select", cacheable=False)
