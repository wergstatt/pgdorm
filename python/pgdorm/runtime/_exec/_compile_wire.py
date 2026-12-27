"""Bridge converting CompiledQuery/CompiledDdl to WireStmt and executing on PoolEngine."""

from collections.abc import Sequence
from typing import Literal

from pgdorm.enums import IsolationLevel, PoolMode
from pgdorm.query import CompiledQuery
from pgdorm.query._internal import CompiledDdl
from pgdorm.runtime._primitives import (
    PgConnection,
    PgWireError,
    PoolEngine,
    WireStmt,
    WireStmtResult,
    encode_param,
    oid_for_pg_type_name,
    translate_wire_error,
)

_ISOLATION_SQL: dict[IsolationLevel, str] = {
    IsolationLevel.READ_COMMITTED: "ISOLATION LEVEL READ COMMITTED",
    IsolationLevel.REPEATABLE_READ: "ISOLATION LEVEL REPEATABLE READ",
    IsolationLevel.SERIALIZABLE: "ISOLATION LEVEL SERIALIZABLE",
}


def build_begin_sql(
    *,
    isolation: IsolationLevel | None = None,
    read_only: bool | None = None,
    deferrable: bool = False,
) -> str:
    parts: list[str] = ["BEGIN"]
    if isolation is not None:
        parts.append(_ISOLATION_SQL[isolation])
    if read_only is True:
        parts.append("READ ONLY")
    elif read_only is False:
        parts.append("READ WRITE")
    if deferrable:
        parts.append("DEFERRABLE")
    return " ".join(parts)


_SET_CONFIG_BATCH_SQL = (
    "SELECT set_config(u.k, u.v, true) FROM "
    "(SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u"
)


def make_set_config_stmt(name: str, value: str, *, silent: bool = False) -> WireStmt:
    p1, f1 = encode_param(name, 25)
    p2, f2 = encode_param(value, 25)
    return WireStmt(
        sql="SELECT set_config($1, $2, true)",
        params=(p1, p2),
        param_formats=(f1, f2),
        param_oids=(25, 25),
        result_binary=True,
        cacheable=not silent,
        silent=silent,
    )


def make_set_configs_stmt(
    pairs: Sequence[tuple[str, str]], *, silent: bool = False
) -> list[WireStmt]:
    if not pairs:
        return []
    keys = [k for k, _ in pairs]
    vals = [v for _, v in pairs]
    p1, f1 = encode_param(keys, 1009)
    p2, f2 = encode_param(vals, 1009)
    return [
        WireStmt(
            sql=_SET_CONFIG_BATCH_SQL,
            params=(p1, p2),
            param_formats=(f1, f2),
            param_oids=(1009, 1009),
            result_binary=True,
            cacheable=not silent,
            silent=silent,
        )
    ]


def make_search_path_prefix(engine: PoolEngine) -> list[WireStmt]:
    if engine.pool_mode is PoolMode.TRANSACTION and engine.search_path_sql is not None:
        return [make_set_config_stmt("search_path", engine.search_path_sql)]
    return []


def compiled_to_wire(compiled: CompiledQuery, *, silent: bool = False) -> WireStmt:
    params_in = compiled.params
    param_types = compiled.param_types
    param_oids_raw = getattr(compiled, "param_oids", ())
    encoded_params: list[bytes | None] = []
    formats: list[int] = []
    oids: list[int] = []

    for i, val in enumerate(params_in):
        oid = param_oids_raw[i] if i < len(param_oids_raw) else 0
        if oid == 0 and i < len(param_types):
            oid = oid_for_pg_type_name(param_types[i])
        payload, fmt = encode_param(val, oid)
        encoded_params.append(payload)
        formats.append(fmt)
        oids.append(oid)

    raw_rf = tuple(getattr(compiled, "result_formats", ()))
    if len(raw_rf) > 1 and (
        compiled.sql.startswith("SELECT row_to_json(_pgdorm_j)")
        or compiled.sql.startswith("SELECT coalesce(json_agg(row_to_json(_pgdorm_j))")
    ):
        raw_rf = ()
    return WireStmt(
        sql=compiled.sql,
        params=tuple(encoded_params),
        param_formats=tuple(formats),
        param_oids=tuple(oids),
        result_binary=True,
        result_formats=raw_rf,
        op_tag=None if silent else compiled.op_tag,
        shape_hash=compiled.shape_hash,
        cacheable=bool(compiled.cacheable) and not silent,
        silent=silent,
        requires_pg19=bool(getattr(compiled, "requires_pg19", False)),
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
    engine: PoolEngine,
    name: str,
    *,
    template: str | None = None,
    strategy: Literal["wal_log", "file_copy"] | None = None,
) -> str:
    ddl = CompiledDdl.create_database(name, template=template, strategy=strategy)
    await execute_standalone_ddl(engine, ddl, allow_tx_search_path=False)
    return ddl.sql


async def execute_drop_database(
    engine: PoolEngine, name: str, *, if_exists: bool = True, force: bool = False
) -> str:
    ddl = CompiledDdl.drop_database(name, if_exists=if_exists, force=force)
    await execute_standalone_ddl(engine, ddl, allow_tx_search_path=False)
    return ddl.sql


def ddl_to_wire(ddl: CompiledDdl, *, silent: bool = False) -> WireStmt:
    return WireStmt(
        sql=ddl.sql,
        result_binary=False,
        cacheable=False,
        silent=silent,
        requires_pg19=bool(getattr(ddl, "requires_pg19", False)),
    )


def _needs_tx_envelope(engine: PoolEngine, timeout_ms: int | None) -> bool:
    if timeout_ms is not None:
        return True
    return engine.pool_mode is PoolMode.TRANSACTION and engine.search_path_sql is not None


async def execute_standalone_compiled(
    engine: PoolEngine,
    compiled: CompiledQuery,
    *,
    read_only: bool = False,
    local_settings: Sequence[tuple[str, str]] = (),
) -> WireStmtResult:
    """Execute a single CompiledQuery on PoolEngine in 1 RTT with stale-plan retry."""
    timeout_ms: int | None = getattr(compiled, "timeout_ms", None)
    main_stmt = compiled_to_wire(compiled)
    wrap_tx = read_only or bool(local_settings) or _needs_tx_envelope(engine, timeout_ms)

    batch: list[WireStmt] = []
    if wrap_tx:
        batch.append(WireStmt(sql=build_begin_sql(read_only=True if read_only else None)))
        all_pairs: list[tuple[str, str]] = []
        if engine.pool_mode is PoolMode.TRANSACTION and engine.search_path_sql is not None:
            all_pairs.append(("search_path", engine.search_path_sql))
        all_pairs.extend(local_settings)
        if timeout_ms is not None:
            all_pairs.append(("statement_timeout", f"{timeout_ms}ms"))
        batch.extend(make_set_configs_stmt(all_pairs))
        target_idx = len(batch)
        batch.append(main_stmt)
        batch.append(WireStmt(sql="COMMIT"))
    else:
        target_idx = 0
        batch.append(main_stmt)

    return await _run_with_stale_retry(engine, batch, target_idx)


async def _run_with_stale_retry(
    engine: PoolEngine,
    batch: list[WireStmt],
    target_idx: int,
) -> WireStmtResult:
    attempt = 0
    while True:
        conn = await engine.acquire()
        try:
            results = await conn.execute_batch(batch, on_flush=engine.record_flush)
            return results[target_idx]
        except PgWireError as exc:
            await _maybe_rollback_failed(conn)
            if attempt < 2 and exc.fields.sqlstate in ("0A000", "26000"):
                attempt += 1
                continue
            raise translate_wire_error(exc) from exc
        except BaseException as exc:
            raise translate_wire_error(exc) from exc
        finally:
            engine.release(conn)


async def _maybe_rollback_failed(conn: PgConnection) -> None:
    if conn.tx_status in (b"T", b"E") and not conn.is_closed and not conn.poisoned:
        try:
            await conn.execute_batch([WireStmt(sql="ROLLBACK", cacheable=False, silent=True)])
        except BaseException:  # noqa: BLE001 — connection will be discarded if rollback fails
            conn.poisoned = True


def _is_non_tx_ddl(sql: str) -> bool:
    upper = sql.lstrip().upper()
    if " CONCURRENTLY" in upper:
        return True
    words = upper.split(None, 2)
    if not words:
        return False
    if words[0] in ("VACUUM", "REPACK"):
        return True
    return len(words) >= 2 and words[1] == "DATABASE" and words[0] in ("CREATE", "DROP")


async def execute_standalone_ddl(
    engine: PoolEngine,
    ddl: CompiledDdl,
    *,
    allow_tx_search_path: bool = True,
) -> None:
    """Execute a CompiledDdl statement on PoolEngine."""
    stmt = ddl_to_wire(ddl)
    needs_sp = (
        allow_tx_search_path
        and engine.pool_mode is PoolMode.TRANSACTION
        and engine.search_path_sql is not None
    )
    if needs_sp and _is_non_tx_ddl(ddl.sql):
        assert engine.search_path_sql is not None
        p1, f1 = encode_param("search_path", 25)
        p2, f2 = encode_param(engine.search_path_sql, 25)
        set_sp = WireStmt(
            sql="SELECT set_config($1, $2, false)",
            params=(p1, p2),
            param_formats=(f1, f2),
            param_oids=(25, 25),
            cacheable=False,
            silent=True,
        )
        reset_sp = WireStmt(sql="RESET search_path", cacheable=False, silent=True)
        conn = await engine.acquire()
        try:
            await conn.execute_batch([set_sp])
            await conn.execute_batch([stmt], on_flush=engine.record_flush)
        except BaseException as exc:
            await _maybe_rollback_failed(conn)
            raise translate_wire_error(exc) from exc
        finally:
            if not conn.is_closed and not conn.poisoned:
                try:
                    await conn.execute_batch([reset_sp])
                except BaseException:  # noqa: BLE001 — discard broken conn
                    conn.poisoned = True
            engine.release(conn)
        return

    if needs_sp:
        batch = [
            WireStmt(sql="BEGIN"),
            *make_search_path_prefix(engine),
            stmt,
            WireStmt(sql="COMMIT"),
        ]
    else:
        batch = [stmt]
    conn = await engine.acquire()
    try:
        await conn.execute_batch(batch, on_flush=engine.record_flush)
    except BaseException as exc:
        await _maybe_rollback_failed(conn)
        raise translate_wire_error(exc) from exc
    finally:
        engine.release(conn)
