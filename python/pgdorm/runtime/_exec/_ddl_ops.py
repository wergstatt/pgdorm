"""Schema, database, table, RBAC bootstrap, and partition DDL execution helpers."""

from collections.abc import Sequence

from pgdorm.enums import OnCommit
from pgdorm.model import (
    Extension,
    PartitionBounds,
    SchemaLintError,
    Table,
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
    TxEnvelope,
    ddl_to_wire,
    execute_standalone_ddl,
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
    verify_partition_rows,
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
    }
)


async def _exec_tx_batch(engine: PoolEngine, wires: Sequence[WireStmt]) -> None:
    if not wires:
        return
    batch, _ = TxEnvelope.for_standalone(engine, force_tx=True).wrap(wires)
    attempt = 0
    while True:
        conn = await engine.acquire()
        try:
            await conn.execute_batch(batch, on_flush=engine.record_flush)
        except PgWireError as exc:
            await rollback_if_in_tx(conn)
            is_catalog_race = exc.fields.sqlstate == "42P07" or (
                exc.fields.sqlstate == "23505"
                and exc.fields.constraint_name in _CONCURRENT_DDL_CATALOG_CONSTRAINTS
            )
            if attempt < 3 and is_catalog_race:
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
            await _exec_tx_batch(engine, [*sp_wires, *(ddl_to_wire(d) for d in ddls), *seed_wires])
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
        await _exec_tx_batch(engine, main_wires)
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
    await _exec_tx_batch(engine, [ddl_to_wire(d) for d in ddls])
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
) -> str:
    ddl = compile_attach_partition(parent, partition, bounds=bounds)
    if conn is not None:
        try:
            await conn.execute_batch([ddl_to_wire(ddl)], on_flush=engine.record_flush)
        except BaseException as exc:  # noqa: BLE001 — translate & re-raise error
            reraise_wire_error(exc)
    else:
        await execute_standalone_ddl(engine, ddl)
    return ddl.sql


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


def _build_partition_precheck_stmt(schema: str, names: list[str]) -> WireStmt:
    pre_sql = (
        "SELECT c.relname "
        "FROM pg_catalog.pg_class c "
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = $1 AND c.relname = ANY($2)"
    )
    return WireStmt(
        sql=pre_sql,
        params=(schema, names),
        param_oids=(25, 1009),
        result_binary=True,
        cacheable=True,
        silent=True,
    )


def _build_partition_verify_stmt(schema: str, names: list[str]) -> WireStmt:
    check_sql = (
        "SELECT c.relname, pn.nspname, p.relname, pg_get_expr(c.relpartbound, c.oid), "
        "n.nspname, current_setting('TimeZone') "
        "FROM pg_catalog.pg_class c "
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
        "LEFT JOIN pg_catalog.pg_inherits i ON i.inhrelid = c.oid "
        "LEFT JOIN pg_catalog.pg_class p ON p.oid = i.inhparent "
        "LEFT JOIN pg_catalog.pg_namespace pn ON pn.oid = p.relnamespace "
        "WHERE n.nspname = $1 AND c.relname = ANY($2)"
    )
    return WireStmt(
        sql=check_sql,
        params=(schema, names),
        param_oids=(25, 1009),
        result_binary=True,
        cacheable=True,
    )


def _extract_session_tz(rows: Sequence[object]) -> str | None:
    for r in rows:
        if isinstance(r, tuple) and len(r) >= 6 and r[5] is not None:
            return str(r[5])
    return None


async def _exec_partition_batch(
    engine: PoolEngine, batch: list[WireStmt], conn: PgConnection | None
) -> list[WireStmtResult]:
    if conn is not None:
        try:
            return await conn.execute_batch(batch, on_flush=engine.record_flush)
        except BaseException as exc:  # noqa: BLE001 — translate & re-raise error
            reraise_wire_error(exc)
    env = TxEnvelope.for_standalone(engine)
    wire_batch, offset = env.wrap(batch)
    c = await engine.acquire()
    try:
        res = await c.execute_batch(wire_batch, on_flush=engine.record_flush)
    except BaseException as exc:  # noqa: BLE001 — rollback & re-raise translated error
        await rollback_if_in_tx(c)
        reraise_wire_error(exc)
    finally:
        engine.release(c)
    return res[offset : offset + len(batch)] if env.is_wrapped else res


async def _exec_strict_partition_ddls(
    engine: PoolEngine, ddls: Sequence[CompiledDdl], conn: PgConnection | None
) -> None:
    for ddl in ddls:
        if conn is not None:
            try:
                await conn.execute_batch([ddl_to_wire(ddl)], on_flush=engine.record_flush)
            except BaseException as exc:  # noqa: BLE001 — translate & re-raise error
                reraise_wire_error(exc)
        else:
            await execute_standalone_ddl(engine, ddl)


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

    schema = parent.__pg_meta__.schema or "public"
    names = [n for n, _ in specs]
    pre_stmt = _build_partition_precheck_stmt(schema, names)
    verify_stmt = _build_partition_verify_stmt(schema, names)
    results = await _exec_partition_batch(
        engine, [pre_stmt, *(ddl_to_wire(d) for d in ddls), verify_stmt], conn
    )
    pre_existing = {str(r[0]) for r in results[0].rows if isinstance(r, tuple) and r}
    live_rows = [_coerce_partition_live_row(r) for r in results[-1].rows]
    session_tz = _extract_session_tz(results[-1].rows)
    try:
        verify_partition_rows(parent, specs, live_rows, session_tz=session_tz)
    except SchemaLintError:
        newly_created = [n for n in names if n not in pre_existing]
        if newly_created:
            drop_stmts = [
                ddl_to_wire(CompiledDdl.drop_table(schema, n, if_exists=True))
                for n in newly_created
            ]
            await _exec_partition_batch(engine, drop_stmts, conn)
        raise
    return [d.sql for d in ddls]


async def execute_detach_partition(
    engine: PoolEngine,
    parent: type[Table],
    name: type[Table] | str,
    *,
    concurrently: bool = False,
    finalize: bool = False,
) -> str:
    if concurrently and finalize:
        raise ValueError("cannot combine concurrently=True and finalize=True in detach_partition()")
    ddl = compile_detach_partition(parent, name, concurrently=concurrently, finalize=finalize)
    try:
        await execute_standalone_ddl(engine, ddl, allow_tx_search_path=not concurrently)
    except PostgresError as exc:
        if concurrently and exc.sqlstate == "55000" and "pending detach" in str(exc).lower():
            fin_ddl = compile_detach_partition(parent, name, concurrently=False, finalize=True)
            await execute_standalone_ddl(engine, fin_ddl, allow_tx_search_path=True)
            return fin_ddl.sql
        raise
    return ddl.sql


def ensure_temp_table_initialized(conn: PgConnection, table: type[Table]) -> bool:
    """Return True if CREATE TEMP TABLE DDL should be emitted on `conn`."""
    meta = table.__pg_meta__
    if meta.temp_mode is OnCommit.DROP:
        return True
    key = f"{meta.schema or 'pg_temp'}.{meta.table}"
    return key not in conn.initialized_temps
