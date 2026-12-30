"""Schema, database, table, RBAC bootstrap, and partition DDL execution helpers."""

import uuid
from collections.abc import Sequence

from pgdorm.enums import OnCommit
from pgdorm.model import (
    ColumnIrSpec,
    Extension,
    PartitionBounds,
    SchemaLintError,
    Table,
    TableIrSpec,
    TypeTable,
    order_tables_for_ddl,
    quote_ident,
    required_extension_specs,
    validate_schema_set,
)
from pgdorm.query._internal import (
    CompiledDdl,
    compile_attach_partition,
    compile_create_partition,
    compile_detach_partition,
    compile_type_table_seed,
)
from pgdorm.runtime._exec._compile_wire import (
    COMMIT_SILENT_WIRE_STMT,
    ROLLBACK_SILENT_WIRE_STMT,
    TxEnvelope,
    ddl_to_wire,
    execute_standalone_ddl,
    lock_timeout_wire_stmt,
)
from pgdorm.runtime._exec._exec_helpers import rollback_if_in_tx
from pgdorm.runtime._exec._extensions import (
    extract_registry_extensions,
    merge_extension_specs,
    unpack_schema_targets,
    validate_create_all_targets,
)
from pgdorm.runtime._exec._rbac_bootstrap import (
    _exec_ddl_if_absent,
    _fetch_current_user,
    ensure_roles_exist,
    extract_registry_roles,
    needs_rbac_bootstrap,
    plan_rbac_bootstrap_ddls,
    validate_policy_roles,
)
from pgdorm.runtime._primitives import (
    PgConnection,
    PgWireError,
    PoolEngine,
    PostgresError,
    WireStmt,
    WireStmtResult,
    reraise_wire_error,
    resolve_partition_schema_name,
    verify_existing_partition_parents,
    verify_probed_partition_bounds,
)


def _raise_gist_hint_if_applicable(exc: PostgresError) -> None:
    if exc.sqlstate == "42704" and 'access method "gist"' in str(exc).lower():
        msg = (
            "GiST operator class missing for temporal/EXCLUDE constraint; "
            f"install btree_gist and verify column opclasses ({exc})"
        )
        raise SchemaLintError(msg) from exc


def _is_rls_or_policy_ddl(sql: str) -> bool:
    words = sql.split(None, 2)
    if len(words) >= 2 and words[0] == "CREATE" and words[1] == "POLICY":
        return True
    return "ROW LEVEL" in sql


def _collect_create_all_ddls(
    ordered: Sequence[type[Table | TypeTable]],
    all_exts: Sequence[Extension],
    *,
    strip_rls: bool = False,
) -> list[CompiledDdl]:
    ddls: list[CompiledDdl] = []
    emitted_schemas: set[str] = {"public", "pg_temp"}
    for ext in all_exts:
        eff_schema = ext.schema or "public"
        if eff_schema not in emitted_schemas:
            emitted_schemas.add(eff_schema)
            ddls.append(CompiledDdl.create_schema(eff_schema, if_not_exists=True))
        ddls.append(CompiledDdl.create_extension(ext.name, schema=eff_schema))
    for tbl in ordered:
        sc = tbl.__pg_meta__.schema
        if sc and sc not in emitted_schemas:
            emitted_schemas.add(sc)
            ddls.append(CompiledDdl.create_schema(sc, if_not_exists=True))
    for tbl in ordered:
        for ddl in CompiledDdl.create_table_from_ir(tbl._to_ir_spec(), if_not_exists=True):
            if strip_rls and _is_rls_or_policy_ddl(ddl.sql):
                continue
            ddls.append(ddl)
    return ddls


def _build_type_table_seed_wire(
    tbl: type[TypeTable], *, search_path: str | None
) -> WireStmt | None:
    sql, params = compile_type_table_seed(tbl, search_path=search_path)
    if not params:
        return None
    oids = tuple(23 if i % 2 == 0 else 25 for i in range(len(params)))
    return WireStmt(
        sql=sql,
        params=tuple(params),
        param_oids=oids,
        result_binary=True,
        cacheable=True,
    )


_CONCURRENT_DDL_CATALOG_CONSTRAINTS = frozenset(
    {
        "pg_type_typname_nsp_index",
        "pg_class_relname_nsp_index",
        "pg_namespace_nspname_index",
        "pg_extension_name_index",
        "pg_auth_members_role_member_index",
        "pg_auth_members_member_role_index",
        "pg_auth_members_grantor_index",
    }
)


def _is_concurrent_ddl_race(exc: PgWireError) -> bool:
    code = exc.fields.sqlstate
    if code in ("42P07", "42710"):
        return True
    if code == "23505" and exc.fields.constraint_name in _CONCURRENT_DDL_CATALOG_CONSTRAINTS:
        return True
    return code == "XX000" and "tuple concurrently updated" in exc.fields.message.lower()


async def _exec_tx_batch(
    engine: PoolEngine, wires: Sequence[WireStmt], *, lock_timeout: str | None = None
) -> None:
    if not wires:
        return
    eff_wires = [lock_timeout_wire_stmt(lock_timeout), *wires] if lock_timeout else list(wires)
    batch, _ = TxEnvelope.for_standalone(engine, force_tx=True).wrap(eff_wires)
    attempt = 0
    while True:
        conn = await engine.acquire()
        try:
            await conn.execute_batch(batch, on_flush=engine.record_flush)
        except PgWireError as exc:
            await rollback_if_in_tx(conn)
            if attempt < 6 and _is_concurrent_ddl_race(exc):
                attempt += 1
                continue
            reraise_wire_error(exc)
        except BaseException as exc:  # noqa: BLE001 — rollback & re-raise translated error
            await rollback_if_in_tx(conn)
            reraise_wire_error(exc)
        else:
            return
        finally:
            engine.release(conn)


def _ext_search_path_wire(all_exts: Sequence[Extension]) -> list[WireStmt]:
    extra = list(dict.fromkeys(e.schema for e in all_exts if e.schema not in (None, "public")))
    if not extra:
        return []
    suffix = ", ".join(quote_ident(s) for s in extra)
    return [
        WireStmt(
            sql=(
                "SELECT set_config('search_path', "
                "concat_ws(', ', nullif(current_setting('search_path'), ''), $1), true)"
            ),
            params=(suffix,),
            param_oids=(25,),
            result_binary=True,
            cacheable=False,
            silent=True,
        )
    ]


async def execute_create_all(
    engine: PoolEngine,
    targets: Sequence[object],
    *,
    search_path: str | None = None,
    lock_timeout: str | None = "2s",
) -> list[str]:
    tables = validate_create_all_targets(engine.pool_mode, targets)
    explicit_exts = extract_registry_extensions(targets)
    roles = extract_registry_roles(targets)
    permanent = [
        t
        for t in tables
        if t.__pg_meta__.temp_mode is not OnCommit.DROP and not t.__pg_meta__.read_only
    ]
    validate_schema_set(permanent)
    ordered, _deferred_fks = order_tables_for_ddl(permanent)
    all_exts = merge_extension_specs(explicit_exts, required_extension_specs(ordered))
    has_rbac = needs_rbac_bootstrap(ordered, roles)
    ddls = _collect_create_all_ddls(ordered, all_exts, strip_rls=has_rbac)
    sp_wires = _ext_search_path_wire(all_exts)

    seed_wires = [
        w
        for tbl in ordered
        if issubclass(tbl, TypeTable)
        and (w := _build_type_table_seed_wire(tbl, search_path=search_path)) is not None
    ]

    if not has_rbac:
        try:
            await _exec_tx_batch(
                engine,
                [*sp_wires, *(ddl_to_wire(d) for d in ddls), *seed_wires],
                lock_timeout=lock_timeout,
            )
        except PostgresError as exc:
            _raise_gist_hint_if_applicable(exc)
            raise
        out_sqls = [d.sql for d in ddls]
    else:
        validate_policy_roles(ordered, roles)
        cu = await _fetch_current_user(engine)
        plan = plan_rbac_bootstrap_ddls(ordered, roles, current_user=cu)
        created_roles = await ensure_roles_exist(engine, plan.role_ddls)
        main_wires = [
            *sp_wires,
            *(ddl_to_wire(d) for d in ddls),
            *seed_wires,
            *(ddl_to_wire(d) for d in plan.grant_and_rls_ddls),
        ]
        await _exec_tx_batch(engine, main_wires, lock_timeout=lock_timeout)
        created_policies = [
            pol_ddl.sql
            for pol_ddl in plan.policy_ddls
            if await _exec_ddl_if_absent(engine, pol_ddl)
        ]
        out_sqls = [
            *created_roles,
            *(d.sql for d in ddls),
            *(d.sql for d in plan.grant_and_rls_ddls),
            *created_policies,
        ]
    if all_exts:
        engine._ext_types.invalidate()
    return out_sqls


async def execute_drop_all(
    engine: PoolEngine,
    targets: Sequence[object],
    *,
    cascade: bool = False,
    lock_timeout: str | None = "2s",
) -> list[str]:
    tables = unpack_schema_targets(targets, method_name="drop_all")
    permanent = [
        t
        for t in tables
        if t.__pg_meta__.temp_mode is not OnCommit.DROP and not t.__pg_meta__.read_only
    ]
    ordered, _ = order_tables_for_ddl(permanent)
    ddls = [
        CompiledDdl.drop_table(
            tbl.__pg_meta__.schema, tbl.__pg_meta__.table, if_exists=True, cascade=cascade
        )
        for tbl in reversed(ordered)
    ]
    await _exec_tx_batch(engine, [ddl_to_wire(d) for d in ddls], lock_timeout=lock_timeout)
    temp_keys = {
        f"{tbl.__pg_meta__.schema or 'pg_temp'}.{tbl.__pg_meta__.table}"
        for tbl in ordered
        if tbl.__pg_meta__.temp_mode is not None
    }
    if temp_keys:
        engine.clear_temp_table_cache(temp_keys)
    return [d.sql for d in ddls]


async def execute_simulate_scale(
    engine: PoolEngine,
    table: type[Table],
    *,
    relpages: int,
    reltuples: float,
) -> None:
    if isinstance(relpages, bool) or not isinstance(relpages, int) or relpages < 0:
        raise ValueError(f"relpages must be a non-negative int, got {relpages!r}")
    if isinstance(reltuples, bool) or not isinstance(reltuples, (int, float)) or reltuples < 0:
        raise ValueError(f"reltuples must be a non-negative float, got {reltuples!r}")
    schema = table.__pg_meta__.schema
    relname = table.__pg_meta__.table
    if schema:
        stmt = WireStmt(
            sql=(
                "SELECT pg_catalog.pg_restore_relation_stats("
                "'schemaname', $1::text, 'relname', $2::text, "
                "'version', current_setting('server_version_num')::integer, "
                "'relpages', $3::integer, 'reltuples', $4::real)"
            ),
            params=(schema, relname, relpages, float(reltuples)),
            param_oids=(25, 25, 23, 700),
            result_binary=True,
            cacheable=True,
        )
    else:
        stmt = WireStmt(
            sql=(
                "SELECT pg_catalog.pg_restore_relation_stats("
                "'schemaname', current_schema(), 'relname', $1::text, "
                "'version', current_setting('server_version_num')::integer, "
                "'relpages', $2::integer, 'reltuples', $3::real)"
            ),
            params=(relname, relpages, float(reltuples)),
            param_oids=(25, 23, 700),
            result_binary=True,
            cacheable=True,
        )
    batch, _ = TxEnvelope.for_standalone(engine).wrap_one(stmt)
    conn = await engine.acquire()
    try:
        await conn.execute_batch(batch, on_flush=engine.record_flush)
    except BaseException as exc:  # noqa: BLE001 — rollback & re-raise translated error
        await rollback_if_in_tx(conn)
        reraise_wire_error(exc)
    finally:
        engine.release(conn)


async def execute_attach_partition(
    engine: PoolEngine,
    parent: type[Table],
    partition: type[Table] | str,
    *,
    bounds: PartitionBounds,
    conn: PgConnection | None = None,
    lock_timeout: str | None = "2s",
) -> str:
    ddl = compile_attach_partition(parent, partition, bounds=bounds)
    if conn is not None:
        stmts = (
            [lock_timeout_wire_stmt(lock_timeout), ddl_to_wire(ddl)]
            if lock_timeout is not None
            else [ddl_to_wire(ddl)]
        )
        try:
            await conn.execute_batch(stmts, on_flush=engine.record_flush)
        except BaseException as exc:  # noqa: BLE001 — translate & re-raise error
            reraise_wire_error(exc)
    else:
        await execute_standalone_ddl(engine, ddl, lock_timeout=lock_timeout)
    return ddl.sql


def _silent_ddl(sql: str) -> WireStmt:
    return WireStmt(sql=sql, cacheable=False, silent=True)


def _silent_q(sql: str, params: tuple[object, ...], oids: tuple[int, ...]) -> WireStmt:
    return WireStmt(
        sql=sql, params=params, param_oids=oids, result_binary=True, cacheable=True, silent=True
    )


_SP_PART = _silent_ddl("SAVEPOINT _pgd_part")
_SP_RELEASE = _silent_ddl("RELEASE SAVEPOINT _pgd_part")
_SP_ROLLBACK = _silent_ddl("ROLLBACK TO SAVEPOINT _pgd_part")

_PRECHECK_PART_SQL = (
    "SELECT c.relname, pn.nspname, p.relname, pg_get_expr(c.relpartbound, c.oid), n.nspname "
    "FROM pg_catalog.pg_class c "
    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
    "LEFT JOIN pg_catalog.pg_inherits i ON i.inhrelid = c.oid "
    "LEFT JOIN pg_catalog.pg_class p ON p.oid = i.inhparent "
    "LEFT JOIN pg_catalog.pg_namespace pn ON pn.oid = p.relnamespace "
    "WHERE (n.nspname, c.relname) IN ("
    "SELECT u.s, u.n FROM unnest($1::text[], $2::text[]) AS u(s, n))"
)
_PROBE_BOUNDS_SQL = (
    "SELECT c.relname, pg_catalog.pg_get_expr(c.relpartbound, c.oid) "
    "FROM pg_catalog.pg_class c "
    "WHERE c.relnamespace = pg_catalog.pg_my_temp_schema() AND c.relname = ANY($1)"
)


def _coerce_partition_live_row(
    raw_r: object,
) -> tuple[str, str | None, str | None, str | None, str]:
    assert isinstance(raw_r, tuple)
    return (
        str(raw_r[0]),
        None if raw_r[1] is None else str(raw_r[1]),
        None if raw_r[2] is None else str(raw_r[2]),
        None if raw_r[3] is None else str(raw_r[3]),
        str(raw_r[4]),
    )


def _build_probe_stmts(
    parent: type[Table],
    to_probe: Sequence[tuple[tuple[str, str], PartitionBounds, str]],
    *,
    drop_temp_probes: bool,
) -> tuple[list[WireStmt], dict[str, tuple[str, str]], int]:
    ir = parent._to_ir_spec()
    part_by = ir.partition_by
    assert part_by is not None
    key_cols = tuple(
        ColumnIrSpec(name=c.name, pg_type=c.pg_type, collation=c.collation)
        for c in ir.columns
        if c.name in part_by.columns
    )
    tok = uuid.uuid4().hex[:8]
    stmts: list[WireStmt] = []
    probe_to_key: dict[str, tuple[str, str]] = {}
    probe_parents: list[str] = []
    for idx, (key, bounds, _) in enumerate(to_probe):
        p_parent, p_child = f"_pgd_pp_{tok}_{idx}", f"_pgd_pc_{tok}_{idx}"
        probe_parents.append(p_parent)
        probe_to_key[p_child] = key
        probe_ir = TableIrSpec(
            name=p_parent,
            schema=None,
            columns=key_cols,
            partition_by=part_by,
            temp_mode=OnCommit.DROP,
        )
        stmts.append(_silent_ddl(CompiledDdl.create_table(probe_ir, if_not_exists=False).sql))
        part_ddl = CompiledDdl.create_partition(
            "pg_temp",
            p_parent,
            p_child,
            for_values=bounds.values_sql,
            is_default=False,
            if_not_exists=False,
            part_schema="pg_temp",
        )
        stmts.append(_silent_ddl(part_ddl.sql))
    sel_idx = len(stmts)
    stmts.append(_silent_q(_PROBE_BOUNDS_SQL, (list(probe_to_key),), (1009,)))
    if drop_temp_probes:
        stmts.extend(
            _silent_ddl(CompiledDdl.drop_table("pg_temp", p, if_exists=True).sql)
            for p in probe_parents
        )
    return stmts, probe_to_key, sel_idx


async def _exec_conn_batch(
    engine: PoolEngine, conn: PgConnection, batch: list[WireStmt]
) -> list[WireStmtResult]:
    try:
        return await conn.execute_batch(batch, on_flush=engine.record_flush)
    except BaseException as exc:  # noqa: BLE001 — translate & re-raise error
        reraise_wire_error(exc)


async def _verify_and_finalize_partitions(
    engine: PoolEngine,
    conn: PgConnection,
    parent: type[Table],
    specs: Sequence[tuple[str, PartitionBounds]],
    *,
    live_rows: list[tuple[str, str | None, str | None, str | None, str]],
    in_caller_tx: bool,
) -> None:
    commit_stmts = [_SP_RELEASE] if in_caller_tx else [COMMIT_SILENT_WIRE_STMT]
    rb_stmts = [_SP_ROLLBACK, _SP_RELEASE] if in_caller_tx else [ROLLBACK_SILENT_WIRE_STMT]
    try:
        to_probe = verify_existing_partition_parents(parent, specs, live_rows)
        if to_probe:
            probe_stmts, probe_to_key, sel_idx = _build_probe_stmts(
                parent, to_probe, drop_temp_probes=in_caller_tx
            )
            probe_res = await _exec_conn_batch(engine, conn, probe_stmts)
            probed_exprs = {
                probe_to_key[str(r[0])]: str(r[1])
                for r in probe_res[sel_idx].rows
                if isinstance(r, tuple) and len(r) >= 2 and str(r[0]) in probe_to_key
            }
            verify_probed_partition_bounds(to_probe, probed_exprs)
    except Exception:
        await conn.execute_batch(rb_stmts, on_flush=engine.record_flush)
        raise
    await _exec_conn_batch(engine, conn, commit_stmts)


async def _exec_strict_partition_ddls(
    engine: PoolEngine, ddls: Sequence[CompiledDdl], conn: PgConnection | None
) -> None:
    for ddl in ddls:
        if conn is not None:
            await _exec_conn_batch(engine, conn, [ddl_to_wire(ddl)])
        else:
            await execute_standalone_ddl(engine, ddl)


async def _run_idempotent_partitions(
    engine: PoolEngine,
    conn: PgConnection,
    parent: type[Table],
    specs: Sequence[tuple[str, PartitionBounds]],
    ddls: Sequence[CompiledDdl],
    *,
    prefix: Sequence[WireStmt],
    in_caller_tx: bool,
) -> list[str]:
    p_schema, p_table = parent.__pg_meta__.schema or "public", parent.__pg_meta__.table
    targets = [resolve_partition_schema_name(n, p_schema) for n, _ in specs]
    parent_qual = f"{quote_ident(p_schema)}.{quote_ident(p_table)}"
    burst1 = [
        *prefix,
        _silent_ddl(f"LOCK TABLE {parent_qual} IN SHARE UPDATE EXCLUSIVE MODE"),
        _silent_q(
            _PRECHECK_PART_SQL, ([s for s, _ in targets], [n for _, n in targets]), (1009, 1009)
        ),
        *(ddl_to_wire(d) for d in ddls),
    ]
    results = await _exec_conn_batch(engine, conn, burst1)
    pre_idx = len(prefix) + 1
    await _verify_and_finalize_partitions(
        engine,
        conn,
        parent,
        specs,
        live_rows=[_coerce_partition_live_row(r) for r in results[pre_idx].rows],
        in_caller_tx=in_caller_tx,
    )
    return [d.sql for d in ddls]


async def execute_create_partitions(
    engine: PoolEngine,
    parent: type[Table],
    specs: Sequence[tuple[str, PartitionBounds]],
    *,
    if_not_exists: bool = True,
    conn: PgConnection | None = None,
) -> list[str]:
    if not specs:
        return []
    ddls = [
        compile_create_partition(parent, name=name, bounds=bounds, if_not_exists=if_not_exists)
        for name, bounds in specs
    ]
    if not if_not_exists:
        await _exec_strict_partition_ddls(engine, ddls, conn)
        return [d.sql for d in ddls]
    if conn is not None:
        return await _run_idempotent_partitions(
            engine, conn, parent, specs, ddls, prefix=(_SP_PART,), in_caller_tx=True
        )
    env = TxEnvelope.for_standalone(engine, force_tx=True, silent=True)
    c = await engine.acquire()
    try:
        return await _run_idempotent_partitions(
            engine, c, parent, specs, ddls, prefix=env.prefix, in_caller_tx=False
        )
    except BaseException:
        await rollback_if_in_tx(c)
        raise
    finally:
        engine.release(c)


async def execute_detach_partition(
    engine: PoolEngine,
    parent: type[Table],
    name: type[Table] | str,
    *,
    concurrently: bool = False,
    finalize: bool = False,
    lock_timeout: str | None = "2s",
) -> str:
    if concurrently and finalize:
        raise ValueError("cannot combine concurrently=True and finalize=True in detach_partition()")
    ddl = compile_detach_partition(parent, name, concurrently=concurrently, finalize=finalize)
    try:
        await execute_standalone_ddl(
            engine,
            ddl,
            allow_tx_search_path=not concurrently,
            lock_timeout=None if concurrently else lock_timeout,
        )
    except PostgresError as exc:
        if concurrently and exc.sqlstate == "55000" and "pending detach" in str(exc).lower():
            fin_ddl = compile_detach_partition(parent, name, concurrently=False, finalize=True)
            await execute_standalone_ddl(
                engine, fin_ddl, allow_tx_search_path=True, lock_timeout=lock_timeout
            )
            return fin_ddl.sql
        raise
    return ddl.sql


_DROP_PART_STATE_SQL = (
    "SELECT c.relispartition, pn.nspname, p.relname, obj_description(c.oid, 'pg_class') "
    "FROM pg_catalog.pg_class c "
    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
    "LEFT JOIN pg_catalog.pg_inherits i ON i.inhrelid = c.oid "
    "LEFT JOIN pg_catalog.pg_class p ON p.oid = i.inhparent "
    "LEFT JOIN pg_catalog.pg_namespace pn ON pn.oid = p.relnamespace "
    "WHERE n.nspname = $1 AND c.relname = $2 AND c.relkind IN ('r', 'p')"
)


def _drop_part_marker(parent_schema: str, parent_table: str) -> str:
    return f"pgdorm:drop_partition:{parent_schema}.{parent_table}"


def _resolve_drop_partition_target(
    parent: type[Table], name: type[Table] | str
) -> tuple[str, str, str, str]:
    p_schema = parent.__pg_meta__.schema or "public"
    p_table = parent.__pg_meta__.table
    if isinstance(name, str):
        part_schema, part_table = resolve_partition_schema_name(name, p_schema)
    else:
        meta = name.__pg_meta__
        part_schema, part_table = meta.schema or p_schema, meta.table
    return p_schema, p_table, part_schema, part_table


async def execute_drop_partition(
    engine: PoolEngine,
    parent: type[Table],
    name: type[Table] | str,
    *,
    concurrently: bool = True,
    if_exists: bool = False,
    lock_timeout: str | None = "2s",
) -> str:
    """Safely detach and drop a partition of `parent`, recoverable across interruptions."""
    # Validate parent/name upfront via detach compiler
    compile_detach_partition(parent, name, concurrently=concurrently)
    p_schema, p_table, part_schema, part_table = _resolve_drop_partition_target(parent, name)
    drop_ddl = CompiledDdl.drop_table(part_schema, part_table, if_exists=True)
    marker = _drop_part_marker(p_schema, p_table)

    conn = await engine.acquire()
    try:
        res = (
            await conn.execute_batch(
                [_silent_q(_DROP_PART_STATE_SQL, (part_schema, part_table), (25, 25))]
            )
        )[0]
    finally:
        engine.release(conn)

    if not res.rows:
        if if_exists:
            return drop_ddl.sql
        raise SchemaLintError(
            f"Partition {part_schema}.{part_table} does not exist "
            "(pass if_exists=True to ignore already-dropped partitions)"
        )

    row = res.rows[0]
    assert isinstance(row, tuple)
    _, live_p_schema, live_p_name, comment = row
    attached_to_parent = live_p_schema == p_schema and live_p_name == p_table
    detached_by_us = live_p_name is None and comment == marker
    if not attached_to_parent and not detached_by_us:
        raise SchemaLintError(
            f"Refusing to drop {part_schema}.{part_table}: "
            f"it is not a partition of {p_schema}.{p_table}"
        )

    if attached_to_parent:
        comment_ddl = CompiledDdl.comment_on_table(part_schema, part_table, marker)
        await execute_standalone_ddl(
            engine, comment_ddl, allow_tx_search_path=True, lock_timeout=lock_timeout
        )
        await execute_detach_partition(
            engine, parent, name, concurrently=concurrently, lock_timeout=lock_timeout
        )

    await execute_standalone_ddl(
        engine, drop_ddl, allow_tx_search_path=True, lock_timeout=lock_timeout
    )
    return drop_ddl.sql


def ensure_temp_table_initialized(conn: PgConnection, table: type[Table]) -> bool:
    """Return True if CREATE TEMP TABLE DDL should be emitted on `conn`."""
    meta = table.__pg_meta__
    if meta.temp_mode is OnCommit.DROP:
        return True
    key = f"{meta.schema or 'pg_temp'}.{meta.table}"
    return key not in conn.initialized_temps
