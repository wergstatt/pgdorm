"""Silent schema-side SQL coverage hooks (CHECK, EXCLUDE, RLS WITH CHECK, GENERATED, pg_proc)."""

from collections.abc import Callable, Sequence
from typing import Protocol, runtime_checkable

from pgdorm.model import Table, TableInfo
from pgdorm.query import CompiledQuery
from pgdorm.query._internal import PreparedProbe
from pgdorm.runtime._exec._compile_wire import compiled_to_wire
from pgdorm.runtime._primitives import (
    BatchFlushSummary,
    ExecutedStmtInfo,
    PgConnection,
    PoolEngine,
    WireStmt,
    WireStmtResult,
    oid_for_pg_type_name,
)
from pgdorm.runtime._sql_cov import (
    SqlBranch,
    SqlCallsite,
    SqlCoverageRecorder,
    _active_recorders,
    _match_schema_targets,
    _PendingProbe,
    _probe_exclude_predicates,
    _probe_generated_columns,
    _record_check_outcomes,
    _record_exclude_violation,
    _record_policy_with_check,
    ensure_safe_functions,
)

type _RollupCallback = Callable[[type[object], str, tuple[SqlBranch, ...], list[bool]], None]


@runtime_checkable
class _HasSqlstate(Protocol):
    sqlstate: str | None


_PG_PROC_SQL = (
    "SELECT n.nspname, p.proname, p.provolatile::text, p.proretset, p.prokind::text "
    "FROM pg_catalog.pg_proc p "
    "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
    "WHERE n.nspname NOT IN ('pg_toast')"
)


def encode_probe_wire(probe: PreparedProbe) -> WireStmt:
    probe_sql = probe.probe_sql or ""
    params_in = probe.probe_params
    param_types = probe.probe_param_types
    param_oids_raw = probe.probe_param_oids
    oids: list[int] = []
    for i in range(len(params_in)):
        oid = param_oids_raw[i] if i < len(param_oids_raw) else 0
        if oid == 0 and i < len(param_types):
            oid = oid_for_pg_type_name(param_types[i])
        oids.append(oid)
    return WireStmt(
        sql=probe_sql,
        params=tuple(params_in),
        param_oids=tuple(oids),
        result_binary=True,
        cacheable=False,
        silent=True,
    )


def decode_probe_hits(res: WireStmtResult) -> list[bool]:
    if not res.rows or not res.columns:
        return []
    row = res.rows[0]
    if not isinstance(row, (list, tuple)):
        return [bool(row)]
    if len(row) == 1 and isinstance(row[0], (list, tuple)):
        return [bool(v) for v in row[0]]
    return [bool(v) for v in row]


def merge_probe_flushes(
    flushes: list[BatchFlushSummary],
    *,
    err_sqlstate: str | None = None,
    err_message: str | None = None,
) -> BatchFlushSummary | None:
    if not flushes and err_sqlstate is None:
        return None
    stmts: list[ExecutedStmtInfo] = []
    wall = 0
    for f in flushes:
        stmts.extend(f.statements)
        wall += f.wall_us
    if not stmts and err_sqlstate is None:
        return None
    if err_sqlstate is not None:
        stmts = [
            ExecutedStmtInfo(
                sql=s.sql,
                op_tag=s.op_tag,
                shape_hash=s.shape_hash,
                prepared_hit=s.prepared_hit,
            )
            for s in stmts
        ]
    return BatchFlushSummary(
        sync_count=1,
        wall_us=max(1, wall),
        statements=tuple(stmts),
        error_sqlstate=err_sqlstate,
        error_message=err_message,
    )


class _ConnSilentExecutor:
    """Adapter executing silent catalog/schema probes on an already-checked-out PgConnection."""

    __slots__ = ("_conn", "_in_tx", "_override_sql", "pool_id")

    def __init__(
        self,
        conn: PgConnection,
        pool_id: int,
        *,
        in_tx: bool,
        override_sql: str | None = None,
    ) -> None:
        self._conn = conn
        self.pool_id = pool_id
        self._in_tx = in_tx
        self._override_sql = override_sql

    async def execute_compiled_silent(
        self, compiled: object
    ) -> tuple[Sequence[object], int | None]:
        if self._override_sql is not None:
            wire = WireStmt(
                sql=self._override_sql,
                result_binary=True,
                cacheable=False,
                silent=True,
            )
        elif isinstance(compiled, CompiledQuery):
            wire = compiled_to_wire(compiled, silent=True)
        else:
            return (), 0  # pragma: no cover  # executor only receives override_sql or CompiledQuery

        if self._in_tx:
            sp = [
                WireStmt(sql="SAVEPOINT _pgdorm_cov_meta", cacheable=False, silent=True),
                wire,
                WireStmt(sql="RELEASE SAVEPOINT _pgdorm_cov_meta", cacheable=False, silent=True),
            ]
            try:
                results = await self._conn.execute_batch(sp)
                res = results[1]
            except Exception:  # noqa: BLE001 — isolate metadata probe error inside savepoint
                if (
                    not self._conn.is_closed
                    and not self._conn.poisoned
                    and self._conn.tx_status == b"E"
                ):
                    try:
                        await self._conn.execute_batch(
                            [
                                WireStmt(
                                    sql="ROLLBACK TO SAVEPOINT _pgdorm_cov_meta",
                                    cacheable=False,
                                    silent=True,
                                ),
                                WireStmt(
                                    sql="RELEASE SAVEPOINT _pgdorm_cov_meta",
                                    cacheable=False,
                                    silent=True,
                                ),
                            ]
                        )
                    except BaseException:  # noqa: BLE001 — discard broken conn
                        self._conn.poisoned = True
                return (), 0
        else:
            res = (await self._conn.execute_batch([wire]))[0]

        return res.rows, res.rows_affected


async def lookup_safe_functions(
    conn: PgConnection,
    engine: PoolEngine,
    compiled: CompiledQuery,
    *,
    in_tx: bool,
) -> tuple[tuple[str, str], ...]:
    """Fetch cached pg_catalog.pg_proc safe functions when `compiled` has unknown functions."""
    adapter = _ConnSilentExecutor(conn, engine.pool_id, in_tx=in_tx, override_sql=_PG_PROC_SQL)
    return await ensure_safe_functions(adapter, compiled, search_path=compiled.search_path)


def _detect_dml_verb(sql: str) -> str | None:
    head = sql.lstrip().split(None, 1)[0].upper() if sql.strip() else ""
    if head in ("INSERT", "UPDATE", "DELETE", "MERGE"):
        return head
    return None


def _active_role_from_settings(local_settings: Sequence[tuple[str, str]]) -> str | None:
    for k, v in local_settings:
        if k.lower() == "role":
            return v
    return None


def _make_rollup_cb(
    matched: Sequence[tuple[SqlCoverageRecorder, tuple[SqlCallsite, ...]]],
) -> _RollupCallback:
    def _record(
        _tbl: type[object],
        rkey: str,
        branches: tuple[SqlBranch, ...],
        hits: list[bool],
    ) -> None:
        for rec, cs_tuple in matched:
            rec.record_rollup_direct(
                rollup_key=rkey,
                branches=branches,
                callsites=cs_tuple,
                hits=hits,
            )

    return _record


def _has_bool_generated_cols(tbl: type[object]) -> bool:
    meta = TableInfo.of(tbl)
    for gen in meta.generated:
        if gen.col.pg_type.lower() in ("bool", "boolean"):
            return True
    for col in meta.columns.values():
        if col.generated is not None and col.pg_type.lower() in ("bool", "boolean"):
            return True
    return False


async def _probe_post_dml_schema(
    conn: PgConnection,
    engine: PoolEngine,
    tbl: type[object],
    *,
    in_tx: bool,
    search_path: str | None,
    cb: _RollupCallback,
    probe_excludes: bool,
) -> None:
    if not (isinstance(tbl, type) and issubclass(tbl, Table)):
        return
    meta = tbl.__pg_meta__
    has_excludes = probe_excludes and any(
        ex.where_expr is not None for ex in meta.resolved_excludes
    )
    has_bool_gen = _has_bool_generated_cols(tbl)
    if not (has_excludes or has_bool_gen):
        return
    adapter = _ConnSilentExecutor(conn, engine.pool_id, in_tx=in_tx)
    if has_excludes:
        await _probe_exclude_predicates(
            adapter,
            tbl,
            search_path=search_path,
            record_rollup=cb,
        )
    if has_bool_gen:
        await _probe_generated_columns(
            adapter,
            tbl,
            search_path=search_path,
            record_rollup=cb,
        )


async def record_schema_cov_after_dml(
    conn: PgConnection,
    engine: PoolEngine,
    pending: _PendingProbe | None,
    *,
    rows_affected: int | None,
    exec_error: object = None,
    in_tx: bool = False,
    local_settings: Sequence[tuple[str, str]] = (),
    search_path: str | None = None,
) -> None:
    """Record CHECK, EXCLUDE, RLS WITH CHECK, and boolean GENERATED rollups."""
    if pending is None or pending.table_cls is None:
        return
    tbl = pending.table_cls
    verb = _detect_dml_verb(pending.sql)
    matched = _match_schema_targets(_active_recorders(), tbl, verb)
    if not matched:
        return
    cb = _make_rollup_cb(matched)
    if verb is None:
        if exec_error is None:
            await _probe_post_dml_schema(
                conn,
                engine,
                tbl,
                in_tx=in_tx,
                search_path=search_path,
                cb=cb,
                probe_excludes=False,
            )
        return
    meta = TableInfo.try_of(tbl)
    schema = meta.schema if meta is not None else None
    tname = meta.table if meta is not None else ""
    tbl_key = f"{schema}.{tname}" if schema else tname
    wrote_rows = (rows_affected or 0) > 0

    if verb in ("INSERT", "UPDATE", "MERGE"):
        _record_check_outcomes(
            tbl,
            tbl_key,
            wrote_rows=wrote_rows,
            exc=exec_error,
            record_rollup=cb,
        )
        _record_policy_with_check(
            tbl,
            tbl_key,
            dml_verb=verb,
            active_role=_active_role_from_settings(local_settings),
            wrote_rows=wrote_rows,
            exc=exec_error,
            record_rollup=cb,
        )
    if isinstance(exec_error, _HasSqlstate) and exec_error.sqlstate == "23P01":
        _record_exclude_violation(tbl, tbl_key, exec_error, cb)
    if exec_error is None and wrote_rows:
        await _probe_post_dml_schema(
            conn,
            engine,
            tbl,
            in_tx=in_tx,
            search_path=search_path,
            cb=cb,
            probe_excludes=True,
        )
