"""Schema, database, table, RBAC bootstrap, and partition DDL execution helpers."""

from collections.abc import Sequence

from pgdorm.enums import OnCommit
from pgdorm.model import (
    Extension,
    PartitionBounds,
    Table,
    TypeTable,
    order_tables_for_ddl,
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
    ddl_to_wire,
    execute_standalone_ddl,
    make_search_path_prefix,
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
    WireStmt,
    decode_data_row,
    encode_param,
    translate_wire_error,
    verify_partition_rows,
)


async def execute_create_schema(
    engine: PoolEngine, name: str, *, if_not_exists: bool = True
) -> str:
    ddl = CompiledDdl.create_schema(name, if_not_exists=if_not_exists)
    await execute_standalone_ddl(engine, ddl)
    return ddl.sql


async def execute_drop_schema(
    engine: PoolEngine, name: str, *, if_exists: bool = True, cascade: bool = False
) -> str:
    ddl = CompiledDdl.drop_schema(name, if_exists=if_exists, cascade=cascade)
    await execute_standalone_ddl(engine, ddl)
    return ddl.sql


async def execute_create_database(
    engine: PoolEngine, name: str, *, template: str | None = None
) -> str:
    ddl = CompiledDdl.create_database(name, template=template)
    await execute_standalone_ddl(engine, ddl, allow_tx_search_path=False)
    return ddl.sql


async def execute_drop_database(
    engine: PoolEngine, name: str, *, if_exists: bool = True, force: bool = False
) -> str:
    ddl = CompiledDdl.drop_database(name, if_exists=if_exists, force=force)
    await execute_standalone_ddl(engine, ddl, allow_tx_search_path=False)
    return ddl.sql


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
        sc = getattr(tbl, "__pg_schema__", "public")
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
    enc_params: list[bytes | None] = []
    fmts: list[int] = []
    oids: list[int] = []
    for i, val in enumerate(params):
        oid = 23 if i % 2 == 0 else 25
        p, f = encode_param(val, oid)
        enc_params.append(p)
        fmts.append(f)
        oids.append(oid)
    return WireStmt(
        sql=sql,
        params=tuple(enc_params),
        param_formats=tuple(fmts),
        param_oids=tuple(oids),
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
    batch = [
        WireStmt(sql="BEGIN"),
        *make_search_path_prefix(engine),
        *wires,
        WireStmt(sql="COMMIT"),
    ]
    for attempt in range(4):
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
                continue
            raise translate_wire_error(exc) from exc
        except BaseException as exc:
            await rollback_if_in_tx(conn)
            raise translate_wire_error(exc) from exc
        else:
            return
        finally:
            engine.release(conn)


async def execute_create_all(
    engine: PoolEngine,
    targets: Sequence[object],
    *,
    search_path: str | None = None,
) -> list[str]:
    tables = validate_create_all_targets(getattr(engine, "pool_mode", None), targets)
    explicit_exts = extract_registry_extensions(targets)
    roles = extract_registry_roles(targets)
    permanent = [
        t
        for t in tables
        if getattr(t, "__pg_temp_mode__", None) is not OnCommit.DROP
        and not getattr(t, "__pg_read_only__", False)
    ]
    validate_schema_set(permanent)
    ordered, _deferred_fks = order_tables_for_ddl(permanent)
    all_exts = merge_extension_specs(explicit_exts, required_extension_specs(ordered))
    has_rbac = needs_rbac_bootstrap(ordered, roles)
    ddls = _collect_create_all_ddls(ordered, all_exts, strip_rls=has_rbac)

    seed_wires = [
        w
        for tbl in ordered
        if issubclass(tbl, TypeTable)
        and (w := _build_type_table_seed_wire(tbl, search_path=search_path)) is not None
    ]

    if not has_rbac:
        await _exec_tx_batch(engine, [*(ddl_to_wire(d) for d in ddls), *seed_wires])
        return [d.sql for d in ddls]

    validate_policy_roles(ordered, roles)
    cu = await _fetch_current_user(engine)
    plan = plan_rbac_bootstrap_ddls(ordered, roles, current_user=cu)
    created_roles = await ensure_roles_exist(engine, plan.role_ddls)
    main_wires = [
        *(ddl_to_wire(d) for d in ddls),
        *seed_wires,
        *(ddl_to_wire(d) for d in plan.grant_and_rls_ddls),
    ]
    await _exec_tx_batch(engine, main_wires)
    created_policies: list[str] = []
    for pol_ddl in plan.policy_ddls:
        if await _exec_ddl_if_absent(engine, pol_ddl):
            created_policies.append(pol_ddl.sql)
    return [
        *created_roles,
        *(d.sql for d in ddls),
        *(d.sql for d in plan.grant_and_rls_ddls),
        *created_policies,
    ]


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
        if getattr(t, "__pg_temp_mode__", None) is not OnCommit.DROP
        and not getattr(t, "__pg_read_only__", False)
    ]
    ordered, _ = order_tables_for_ddl(permanent)
    ddls = [
        CompiledDdl.drop_table(tbl.__pg_schema__, tbl.__pg_table__, if_exists=True, cascade=cascade)
        for tbl in reversed(ordered)
    ]
    await _exec_tx_batch(engine, [ddl_to_wire(d) for d in ddls])
    temp_keys = {
        f"{tbl.__pg_schema__}.{tbl.__pg_table__}"
        for tbl in ordered
        if getattr(tbl, "__pg_temp_mode__", None) is not None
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
    schema = getattr(table, "__pg_schema__", None)
    relname = table.__pg_table__
    p2, f2 = encode_param(relname, 25)
    p3, f3 = encode_param(relpages, 23)
    p4, f4 = encode_param(float(reltuples), 700)
    if schema:
        p1, f1 = encode_param(schema, 25)
        stmt = WireStmt(
            sql=(
                "SELECT pg_catalog.pg_restore_relation_stats("
                "'schemaname', $1::text, 'relname', $2::text, "
                "'version', current_setting('server_version_num')::integer, "
                "'relpages', $3::integer, 'reltuples', $4::real)"
            ),
            params=(p1, p2, p3, p4),
            param_formats=(f1, f2, f3, f4),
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
            params=(p2, p3, p4),
            param_formats=(f2, f3, f4),
            param_oids=(25, 23, 700),
            result_binary=True,
            cacheable=True,
        )
    sp = make_search_path_prefix(engine)
    batch = [WireStmt(sql="BEGIN"), *sp, stmt, WireStmt(sql="COMMIT")] if sp else [stmt]
    conn = await engine.acquire()
    try:
        await conn.execute_batch(batch, on_flush=engine.record_flush)
    except BaseException as exc:
        await rollback_if_in_tx(conn)
        raise translate_wire_error(exc) from exc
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
        await conn.execute_batch([ddl_to_wire(ddl)], on_flush=engine.record_flush)
    else:
        await execute_standalone_ddl(engine, ddl)
    return ddl.sql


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
        for ddl in ddls:
            if conn is not None:
                await conn.execute_batch([ddl_to_wire(ddl)], on_flush=engine.record_flush)
            else:
                await execute_standalone_ddl(engine, ddl)
        return [d.sql for d in ddls]

    names = [n for n, _ in specs]
    schema = getattr(parent, "__pg_schema__", "public")
    check_sql = (
        "SELECT c.relname, pn.nspname, p.relname, pg_get_expr(c.relpartbound, c.oid), n.nspname "
        "FROM pg_catalog.pg_class c "
        "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
        "LEFT JOIN pg_catalog.pg_inherits i ON i.inhrelid = c.oid "
        "LEFT JOIN pg_catalog.pg_class p ON p.oid = i.inhparent "
        "LEFT JOIN pg_catalog.pg_namespace pn ON pn.oid = p.relnamespace "
        "WHERE n.nspname = $1 AND c.relname = ANY($2)"
    )
    p1, f1 = encode_param(schema, 25)
    p2, f2 = encode_param(names, 1009)
    verify_stmt = WireStmt(
        sql=check_sql,
        params=(p1, p2),
        param_formats=(f1, f2),
        param_oids=(25, 1009),
        result_binary=True,
        cacheable=True,
    )
    batch = [*(ddl_to_wire(d) for d in ddls), verify_stmt]
    if conn is not None:
        results = await conn.execute_batch(batch, on_flush=engine.record_flush)
    else:
        c = await engine.acquire()
        try:
            results = await c.execute_batch(batch, on_flush=engine.record_flush)
        except PgWireError as exc:
            raise translate_wire_error(exc) from exc
        finally:
            engine.release(c)
    ver_res = results[-1]
    col_oids = tuple(c.type_oid for c in ver_res.columns)
    col_fmts = tuple(c.format_code for c in ver_res.columns)
    live_rows: list[tuple[str, str | None, str | None, str | None, str]] = [
        (
            str(r[0]),
            None if r[1] is None else str(r[1]),
            None if r[2] is None else str(r[2]),
            None if r[3] is None else str(r[3]),
            str(r[4]),
        )
        for r in (decode_data_row(raw, col_oids, col_fmts) for raw in ver_res.raw_rows)
    ]
    verify_partition_rows(parent, specs, live_rows)
    return [d.sql for d in ddls]


async def execute_detach_partition(
    engine: PoolEngine,
    parent: type[Table],
    name: str,
    *,
    concurrently: bool = False,
    finalize: bool = False,
) -> str:
    if concurrently and finalize:
        raise ValueError("cannot combine concurrently=True and finalize=True in detach_partition()")
    ddl = compile_detach_partition(parent, name, concurrently=concurrently, finalize=finalize)
    try:
        await execute_standalone_ddl(engine, ddl, allow_tx_search_path=not concurrently)
    except Exception as exc:
        if (
            concurrently
            and getattr(exc, "sqlstate", None) == "55000"
            and "pending detach" in str(exc).lower()
        ):
            fin_ddl = compile_detach_partition(parent, name, concurrently=False, finalize=True)
            await execute_standalone_ddl(engine, fin_ddl, allow_tx_search_path=True)
            return fin_ddl.sql
        raise
    return ddl.sql


def ensure_temp_table_initialized(conn: PgConnection, table: type[Table]) -> bool:
    """Return True if CREATE TEMP TABLE DDL should be emitted on `conn`."""
    if getattr(table, "__pg_temp_mode__", None) is OnCommit.DROP:
        return True
    key = f"{getattr(table, '__pg_schema__', 'pg_temp')}.{table.__pg_table__}"
    return key not in conn.initialized_temps
