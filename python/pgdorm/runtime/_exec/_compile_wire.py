"""Bridge converting CompiledQuery/CompiledDdl to WireStmt and executing on PoolEngine."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from pgdorm.enums import IsolationLevel, PoolMode
from pgdorm.query import CompiledQuery
from pgdorm.query._internal import CompiledDdl
from pgdorm.runtime._primitives import (
    STALE_PLAN_SQLSTATES,
    PgConnection,
    PgWireError,
    PoolEngine,
    PostgresError,
    RowFactoryBuilder,
    TxOptions,
    WireStmt,
    WireStmtResult,
    reraise_wire_error,
    resolve_deferred_fk_constraints,
    resolve_param_oids,
)

BEGIN_WIRE_STMT = WireStmt(sql="BEGIN", internal=True)
BEGIN_SILENT_WIRE_STMT = WireStmt(sql="BEGIN", cacheable=False, silent=True, internal=True)
BEGIN_RO_WIRE_STMT = WireStmt(sql="BEGIN READ ONLY", internal=True)
BEGIN_RO_SILENT_WIRE_STMT = WireStmt(
    sql="BEGIN READ ONLY", cacheable=False, silent=True, internal=True
)
COMMIT_WIRE_STMT = WireStmt(sql="COMMIT", internal=True)
COMMIT_SILENT_WIRE_STMT = WireStmt(sql="COMMIT", cacheable=False, silent=True, internal=True)
ROLLBACK_WIRE_STMT = WireStmt(sql="ROLLBACK", cacheable=False, internal=True)
ROLLBACK_SILENT_WIRE_STMT = WireStmt(sql="ROLLBACK", cacheable=False, silent=True, internal=True)
ROLLBACK_EXPLAIN_WIRE_STMT = WireStmt(sql="ROLLBACK", internal=True)

STALE_PLAN_MAX_RETRIES = 2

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
    return WireStmt(
        sql="SELECT set_config($1, $2, true)",
        params=(name, value),
        param_oids=(25, 25),
        result_binary=True,
        cacheable=not silent,
        silent=silent,
        internal=True,
    )


def make_set_configs_stmt(
    pairs: Sequence[tuple[str, str]], *, silent: bool = False
) -> list[WireStmt]:
    if not pairs:
        return []
    keys = [k for k, _ in pairs]
    vals = [v for _, v in pairs]
    return [
        WireStmt(
            sql=_SET_CONFIG_BATCH_SQL,
            params=(keys, vals),
            param_oids=(1009, 1009),
            result_binary=True,
            cacheable=not silent,
            silent=silent,
            internal=True,
        )
    ]


def make_set_constraints_stmt(constraint_names: Sequence[str]) -> list[WireStmt]:
    if not constraint_names:
        return []
    return [
        WireStmt(
            sql=f"SET CONSTRAINTS {', '.join(constraint_names)} DEFERRED",
            cacheable=False,
            internal=True,
        )
    ]


def _begin_wire_stmt(
    *,
    isolation: IsolationLevel | None = None,
    read_only: bool | None = None,
    deferrable: bool = False,
    silent: bool = False,
) -> WireStmt:
    if isolation is None and not deferrable:
        if read_only is None:
            return BEGIN_SILENT_WIRE_STMT if silent else BEGIN_WIRE_STMT
        if read_only is True:
            return BEGIN_RO_SILENT_WIRE_STMT if silent else BEGIN_RO_WIRE_STMT
    return WireStmt(
        sql=build_begin_sql(isolation=isolation, read_only=read_only, deferrable=deferrable),
        cacheable=not silent,
        silent=silent,
        internal=True,
    )


def _tx_search_path(engine: PoolEngine, *, pool_mode: PoolMode | None = None) -> str | None:
    eff_mode = engine.pool_mode if pool_mode is None else pool_mode
    if eff_mode is PoolMode.TRANSACTION:
        return engine.search_path_sql
    return None


@lru_cache(maxsize=64)
def _format_search_path_tag(search_path_sql: str) -> str:
    safe = search_path_sql.replace("%", "%25").replace("/", "%2F")
    return f"\n/* search_path:{safe} */"


def _tx_search_path_tag(engine: PoolEngine | None) -> str | None:
    if not isinstance(engine, PoolEngine):
        return None
    sp = _tx_search_path(engine)
    return _format_search_path_tag(sp) if sp else None


def _collect_env_pairs(
    engine: PoolEngine,
    *,
    local_settings: Sequence[tuple[str, str]] = (),
    timeout_ms: int | None = None,
    pool_mode: PoolMode | None = None,
) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    sp = _tx_search_path(engine, pool_mode=pool_mode)
    if sp is not None:
        pairs.append(("search_path", sp))
    if local_settings:
        pairs.extend(local_settings)
    if timeout_ms is not None:
        pairs.append(("statement_timeout", f"{timeout_ms}ms"))
    return pairs


@dataclass(frozen=True, kw_only=True, slots=True)
class TxEnvelope:
    """Wire statements surrounding a statement or batch (`BEGIN` + GUCs, `COMMIT`/`ROLLBACK`)."""

    prefix: tuple[WireStmt, ...] = ()
    suffix: tuple[WireStmt, ...] = ()

    @property
    def is_wrapped(self) -> bool:
        return bool(self.prefix)

    def wrap(self, body: Sequence[WireStmt]) -> tuple[list[WireStmt], int]:
        """Wrap `body` with prefix/suffix and return `(batch, body_offset)`."""
        if not self.prefix:
            return list(body), 0
        return [*self.prefix, *body, *self.suffix], len(self.prefix)

    def wrap_one(self, stmt: WireStmt) -> tuple[list[WireStmt], int]:
        """Fast path wrapping a single `WireStmt` without an intermediate list."""
        if not self.prefix:
            return [stmt], 0
        return [*self.prefix, stmt, *self.suffix], len(self.prefix)

    @classmethod
    def for_standalone(
        cls,
        engine: PoolEngine,
        *,
        read_only: bool = False,
        local_settings: Sequence[tuple[str, str]] = (),
        timeout_ms: int | None = None,
        force_tx: bool = False,
        silent: bool = False,
        silent_settings: bool | None = None,
    ) -> TxEnvelope:
        """Build an envelope for standalone execution; returns empty singleton for autocommit."""
        if (
            not force_tx
            and not read_only
            and not local_settings
            and timeout_ms is None
            and _tx_search_path(engine) is None
        ):
            return _EMPTY_ENVELOPE
        pairs = _collect_env_pairs(engine, local_settings=local_settings, timeout_ms=timeout_ms)
        begin = _begin_wire_stmt(read_only=True if read_only else None, silent=silent)
        eff_set_silent = silent if silent_settings is None else silent_settings
        prefix = (begin, *make_set_configs_stmt(pairs, silent=eff_set_silent))
        end = COMMIT_SILENT_WIRE_STMT if silent else COMMIT_WIRE_STMT
        return cls(prefix=prefix, suffix=(end,))

    @classmethod
    def for_tx_options(
        cls,
        engine: PoolEngine,
        options: TxOptions,
        local_settings: Sequence[tuple[str, str]] = (),
        *,
        pool_mode: PoolMode | None = None,
    ) -> TxEnvelope:
        """Build a reusable transaction envelope once per `TxOptions` + `local_settings`."""
        begin = _begin_wire_stmt(
            isolation=options.isolation,
            read_only=options.read_only,
            deferrable=options.deferrable,
        )
        pairs = _collect_env_pairs(engine, local_settings=local_settings, pool_mode=pool_mode)
        defer_stmts = (
            make_set_constraints_stmt(resolve_deferred_fk_constraints(options.defer))
            if options.defer
            else []
        )
        return cls(
            prefix=(begin, *make_set_configs_stmt(pairs), *defer_stmts),
            suffix=(COMMIT_WIRE_STMT,),
        )

    @classmethod
    def for_explain(
        cls,
        engine: PoolEngine,
        *,
        read_only: bool,
        local_settings: Sequence[tuple[str, str]] = (),
        disable_seqscan: bool = False,
    ) -> TxEnvelope:
        """Build a standalone `BEGIN ... EXPLAIN ... ROLLBACK` envelope."""
        begin = _begin_wire_stmt(read_only=read_only)
        pairs = _collect_env_pairs(engine, local_settings=local_settings)
        if disable_seqscan:
            pairs.append(("enable_seqscan", "off"))
        return cls(
            prefix=(begin, *make_set_configs_stmt(pairs)),
            suffix=(ROLLBACK_EXPLAIN_WIRE_STMT,),
        )


_EMPTY_ENVELOPE = TxEnvelope()


def compiled_to_wire(
    compiled: CompiledQuery,
    *,
    silent: bool = False,
    raw_json: bool = False,
    client_json: bool = False,
    row_factory_builder: RowFactoryBuilder | None = None,
    engine: PoolEngine | None = None,
) -> WireStmt:
    params_in = compiled.params
    raw_rf: tuple[int, ...] = (
        ()
        if (compiled.is_server_json or not compiled.result_formats)
        else tuple(compiled.result_formats)
    )
    tag = None if silent else _tx_search_path_tag(engine)
    sql = f"{compiled.sql}{tag}" if tag is not None else compiled.sql
    p_tuple = params_in if type(params_in) is tuple else tuple(params_in)
    p_oids = (
        compiled.param_oids
        if (
            type(compiled.param_oids) is tuple
            and len(compiled.param_oids) == len(p_tuple)
            and (not p_tuple or 0 not in compiled.param_oids)
        )
        else resolve_param_oids(len(p_tuple), compiled.param_oids, compiled.param_types)
    )
    return WireStmt(
        sql=sql,
        params=p_tuple,
        param_oids=p_oids,
        param_types=compiled.param_types,
        custom_types=compiled.custom_types,
        str_cols=() if compiled.is_server_json else compiled.str_result_cols,
        result_binary=True,
        result_formats=raw_rf,
        op_tag=None if silent else compiled.op_tag,
        shape_hash=compiled.shape_hash,
        cacheable=bool(compiled.cacheable) and not silent,
        silent=silent,
        requires_pg19=compiled.requires_pg19,
        raw_json=raw_json,
        client_json=client_json,
        row_factory_builder=row_factory_builder,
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
        requires_pg19=ddl.requires_pg19,
    )


def is_stale_plan_error(exc: BaseException) -> bool:
    """Return True if `exc` carries PostgreSQL stale-plan/type-cache SQLSTATE."""
    if isinstance(exc, PgWireError):
        ss, msg = exc.fields.sqlstate, exc.fields.message
    elif isinstance(exc, PostgresError):
        ss, msg = exc.sqlstate, str(exc)
    else:
        return False
    return ss in STALE_PLAN_SQLSTATES or (
        ss == "XX000" and "cache lookup failed for type" in msg.lower()
    )


async def run_with_stale_retry[T](
    engine: PoolEngine,
    op: Callable[[PgConnection], Awaitable[T]],
    *,
    allow_retry: bool,
    max_retries: int = STALE_PLAN_MAX_RETRIES,
) -> T:
    """Acquire a connection and execute `op(conn)` with stale-plan (`0A000`/`26000`) retry.

    Retrying is only safe when `allow_retry=True` (standalone execution or a fresh transaction
    that has not yet performed prior user work). When `allow_retry=False`, any error rolls back
    and propagates immediately without retrying.
    """
    attempt = 0
    while True:
        conn = await engine.acquire()
        try:
            return await op(conn)
        except BaseException as exc:  # noqa: BLE001 — rollback, retry stale plan, or translate
            await rollback_if_in_tx(conn)
            if allow_retry and attempt < max_retries and is_stale_plan_error(exc):
                conn.clear_prepared_cache()
                attempt += 1
                continue
            reraise_wire_error(exc)
        finally:
            engine.release(conn)


async def execute_standalone_compiled(
    engine: PoolEngine,
    compiled: CompiledQuery,
    *,
    read_only: bool = False,
    local_settings: Sequence[tuple[str, str]] = (),
    raw_json: bool = False,
    client_json: bool = False,
    row_factory_builder: RowFactoryBuilder | None = None,
    envelope: TxEnvelope | None = None,
) -> WireStmtResult:
    """Execute a single CompiledQuery on PoolEngine in 1 RTT with stale-plan retry."""
    main_stmt = compiled_to_wire(
        compiled,
        raw_json=raw_json,
        client_json=client_json,
        row_factory_builder=row_factory_builder,
        engine=engine,
    )
    env = (
        envelope
        if (envelope is not None and compiled.timeout_ms is None)
        else TxEnvelope.for_standalone(
            engine,
            read_only=read_only,
            local_settings=local_settings,
            timeout_ms=compiled.timeout_ms,
        )
    )
    batch, target_idx = env.wrap_one(main_stmt)

    async def _exec(conn: PgConnection) -> WireStmtResult:
        results = await conn.execute_batch(batch, on_flush=engine.record_flush)
        return results[target_idx]

    return await run_with_stale_retry(engine, _exec, allow_retry=True)


async def cleanup_conn_batch(conn: PgConnection, stmts: list[WireStmt]) -> None:
    """Run cleanup statements on `conn`, poisoning on error and re-raising BaseException."""
    try:
        await conn.execute_batch(stmts)
    except Exception:  # noqa: BLE001 — poison broken connection without masking unwinding error
        conn.poisoned = True
    except BaseException:
        conn.poisoned = True
        raise


async def rollback_if_in_tx(conn: PgConnection) -> None:
    if conn.tx_status in (b"T", b"E") and not conn.is_closed and not conn.poisoned:
        await cleanup_conn_batch(conn, [ROLLBACK_SILENT_WIRE_STMT])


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


def lock_timeout_wire_stmt(lock_timeout: str) -> WireStmt:
    """Build a silent transaction-local `set_config('lock_timeout', ..., true)` wire frame."""
    return WireStmt(
        sql="SELECT set_config('lock_timeout', $1, true)",
        params=(lock_timeout,),
        param_oids=(25,),
        result_binary=True,
        cacheable=False,
        silent=True,
    )


async def execute_standalone_ddl(
    engine: PoolEngine,
    ddl: CompiledDdl,
    *,
    allow_tx_search_path: bool = True,
    lock_timeout: str | None = None,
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
        set_sp = WireStmt(
            sql="SELECT set_config($1, $2, false)",
            params=("search_path", engine.search_path_sql),
            param_oids=(25, 25),
            cacheable=False,
            silent=True,
        )
        reset_sp = WireStmt(sql="RESET search_path", cacheable=False, silent=True)
        conn = await engine.acquire()
        try:
            await conn.execute_batch([set_sp])
            await conn.execute_batch([stmt], on_flush=engine.record_flush)
        except BaseException as exc:  # noqa: BLE001 — rollback & re-raise translated error
            await rollback_if_in_tx(conn)
            reraise_wire_error(exc)
        finally:
            if not conn.is_closed and not conn.poisoned:
                await cleanup_conn_batch(conn, [reset_sp])
            engine.release(conn)
        return

    if allow_tx_search_path and lock_timeout is not None and not _is_non_tx_ddl(ddl.sql):
        env = TxEnvelope.for_standalone(engine, force_tx=True)
        batch, _ = env.wrap([lock_timeout_wire_stmt(lock_timeout), stmt])
    else:
        env = TxEnvelope.for_standalone(engine) if allow_tx_search_path else _EMPTY_ENVELOPE
        batch, _ = env.wrap_one(stmt)
    conn = await engine.acquire()
    try:
        await conn.execute_batch(batch, on_flush=engine.record_flush)
    except BaseException as exc:  # noqa: BLE001 — rollback & re-raise translated error
        await rollback_if_in_tx(conn)
        reraise_wire_error(exc)
    finally:
        engine.release(conn)
