"""Silent schema-side SQL coverage hooks (CHECK, EXCLUDE, RLS WITH CHECK, GENERATED, pg_proc)."""

from collections.abc import Sequence

from pgdorm.model import Table
from pgdorm.query import CompiledQuery
from pgdorm.runtime._exec._compile_wire import compiled_to_wire
from pgdorm.runtime._primitives import (
    BatchFlushSummary,
    ExecutedStmtInfo,
    PgConnection,
    PoolEngine,
    WireStmt,
    WireStmtResult,
    decode_data_row,
    encode_param,
    oid_for_pg_type_name,
)
from pgdorm.runtime._sql_cov import (
    SqlBranch,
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

_PG_PROC_SQL = (
    "SELECT n.nspname, p.proname, p.provolatile::text, p.proretset, p.prokind::text "
    "FROM pg_catalog.pg_proc p "
    "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
    "WHERE n.nspname NOT IN ('pg_toast')"
)


def encode_probe_wire(probe: object) -> WireStmt:
    probe_sql: str = str(getattr(probe, "probe_sql", ""))
    params_in: Sequence[object] = getattr(probe, "probe_params", ())
    param_types: Sequence[str] = getattr(probe, "probe_param_types", ())
    param_oids_raw: Sequence[int] = getattr(probe, "probe_param_oids", ())
    enc_params: list[bytes | None] = []
    fmts: list[int] = []
    oids: list[int] = []
    for i, val in enumerate(params_in):
        oid = param_oids_raw[i] if i < len(param_oids_raw) else 0
        if oid == 0 and i < len(param_types):
            oid = oid_for_pg_type_name(param_types[i])
        p, f = encode_param(val, oid)
        enc_params.append(p)
        fmts.append(f)
        oids.append(oid)
    return WireStmt(
        sql=probe_sql,
        params=tuple(enc_params),
        param_formats=tuple(fmts),
        param_oids=tuple(oids),
        result_binary=True,
        cacheable=False,
        silent=True,
    )


def decode_probe_hits(res: WireStmtResult) -> list[bool]:
    if not res.raw_rows or not res.columns:
        return []
    col_oids = tuple(c.type_oid for c in res.columns)
    col_fmts = tuple(c.format_code for c in res.columns)
    row = decode_data_row(res.raw_rows[0], col_oids, col_fmts)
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
    tx_b = rx_b = wall = 0
    for f in flushes:
        stmts.extend(f.statements)
        tx_b += f.bytes_sent
        rx_b += f.bytes_recv
        wall += f.wall_us
    if not stmts and err_sqlstate is None:
        return None
    return BatchFlushSummary(
        sync_count=1,
        bytes_sent=tx_b,
        bytes_recv=rx_b,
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
            return (), 0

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
                if self._conn.tx_status == b"E":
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
                return (), 0
        else:
            res = (await self._conn.execute_batch([wire]))[0]

        col_oids = tuple(c.type_oid for c in res.columns)
        col_fmts = tuple(c.format_code for c in res.columns)
        rows = [decode_data_row(raw, col_oids, col_fmts) for raw in res.raw_rows]
        return rows, res.rows_affected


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
    matched: Sequence[tuple[object, tuple[object, ...]]],
) -> object:
    def _record(
        _tbl: type[object],
        rkey: str,
        branches: tuple[SqlBranch, ...],
        hits: list[bool],
    ) -> None:
        for rec, cs_tuple in matched:
            rec.record_rollup_direct(  # ty: ignore[missing-attribute]
                rollup_key=rkey,
                branches=branches,
                callsites=cs_tuple,
                hits=hits,
            )

    return _record


def _has_bool_generated_cols(tbl: type[object]) -> bool:
    for gen in getattr(tbl, "__pg_generated__", ()):
        col = getattr(gen, "col", None)
        if str(getattr(col, "pg_type", "")).lower() in ("bool", "boolean"):
            return True
    for col in getattr(tbl, "__pg_columns__", {}).values():
        if getattr(col, "generated", None) is not None and str(
            getattr(col, "pg_type", "")
        ).lower() in ("bool", "boolean"):
            return True
    return False


async def _probe_post_dml_schema(
    conn: PgConnection,
    engine: PoolEngine,
    tbl: type[object],
    *,
    in_tx: bool,
    search_path: str | None,
    cb: object,
    probe_excludes: bool,
) -> None:
    if not (isinstance(tbl, type) and issubclass(tbl, Table)):
        return
    has_excludes = probe_excludes and any(
        getattr(ex, "where_expr", None) is not None
        for ex in getattr(tbl, "__pg_resolved_excludes__", ())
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
            record_rollup=cb,  # ty: ignore[invalid-argument-type]
        )
    if has_bool_gen:
        await _probe_generated_columns(
            adapter,
            tbl,
            search_path=search_path,
            record_rollup=cb,  # ty: ignore[invalid-argument-type]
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
    schema = getattr(tbl, "__pg_schema__", None)
    tname = getattr(tbl, "__pg_table__", None)
    if not isinstance(tname, str) or not tname:
        return
    tbl_key = f"{schema}.{tname}" if schema else tname
    wrote_rows = (rows_affected or 0) > 0

    if verb in ("INSERT", "UPDATE", "MERGE"):
        _record_check_outcomes(
            tbl,
            tbl_key,
            wrote_rows=wrote_rows,
            exc=exec_error,
            record_rollup=cb,  # ty: ignore[invalid-argument-type]
        )
        _record_policy_with_check(
            tbl,
            tbl_key,
            dml_verb=verb,
            active_role=_active_role_from_settings(local_settings),
            wrote_rows=wrote_rows,
            exc=exec_error,
            record_rollup=cb,  # ty: ignore[invalid-argument-type]
        )
    if exec_error is not None and getattr(exec_error, "sqlstate", None) == "23P01":
        _record_exclude_violation(tbl, tbl_key, exec_error, cb)  # ty: ignore[invalid-argument-type]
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
