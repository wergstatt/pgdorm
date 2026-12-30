"""Live PostgreSQL deployment diagnostics (`doctor`) and pooler mode probing."""

from pgdorm.enums import CheckStatus, OnCommit, PoolMode
from pgdorm.model import Col, Table, func, lit
from pgdorm.query import current_schema, insert, select_expr
from pgdorm.query._internal import CompiledDdl, compile_statement
from pgdorm.runtime._exec import (
    BEGIN_SILENT_WIRE_STMT,
    ROLLBACK_SILENT_WIRE_STMT,
    compiled_to_wire,
    ddl_to_wire,
)
from pgdorm.runtime._pool._dual import DualPool
from pgdorm.runtime._pool._pool import Pool
from pgdorm.runtime._pool._read_pool import ReadPool
from pgdorm.runtime._primitives import (
    DoctorCheck,
    DoctorReport,
    WireStmt,
    backend_pid_wire_stmt,
    extract_live_backend_pid,
    min_postgres_version,
)


class _DoctorTempProbe(Table, temp=OnCommit.DROP):
    probe_val: Col[int]


def _build_snippet(pool: ReadPool | DualPool) -> str:
    if isinstance(pool, DualPool):
        args = ['"postgresql://...tx..."', '"postgresql://...direct..."']
        if not pool.prepared_statements:
            args.append("prepared_statements=False")
        return f"pool = await pg.DualPool.connect({', '.join(args)})"
    args = ['"postgresql://..."']
    if pool.pool_mode is PoolMode.TRANSACTION:
        args.append("pool_mode=pg.enums.PoolMode.TRANSACTION")
    if not pool.prepared_statements:
        args.append("prepared_statements=False")
    return f"pool = await pg.Pool.connect({', '.join(args)})"


async def _probe_pooler_mode(pool: ReadPool) -> DoctorCheck:
    """Verify whether server handshake backend_pid matches live pg_backend_pid()."""
    conn = await pool._engine.acquire()
    try:
        handshake_pid = conn.handshake.backend_pid
        if handshake_pid == 0:
            return DoctorCheck(
                name="pooler_mode",
                status=CheckStatus.SKIP,
                detail="Server handshake omitted BackendKeyData; pooler mode probe skipped",
            )
        res = (await conn.execute_batch([backend_pid_wire_stmt()]))[0]
        live_pid = extract_live_backend_pid(res)
        if live_pid is None:
            return DoctorCheck(
                name="pooler_mode",
                status=CheckStatus.SKIP,
                detail="pg_backend_pid() returned no row; pooler mode probe skipped",
            )
    finally:
        pool._engine.release(conn)
    if live_pid == handshake_pid:
        return DoctorCheck(
            name="pooler_mode",
            status=CheckStatus.PASS,
            detail=(
                f"direct PostgreSQL backend verified (pool_mode={pool.pool_mode}, pid={live_pid})"
            ),
        )
    if pool.pool_mode is PoolMode.TRANSACTION:
        return DoctorCheck(
            name="pooler_mode",
            status=CheckStatus.PASS,
            detail=(
                f"transaction pooler verified (handshake pid={handshake_pid}, live pid={live_pid})"
            ),
        )
    return DoctorCheck(
        name="pooler_mode",
        status=CheckStatus.WARN,
        detail=(
            f"Transaction pooler detected (handshake pid={handshake_pid} != live pid={live_pid}) "
            f"under pool_mode={pool.pool_mode}"
        ),
        remediation="Configure Pool.connect(..., pool_mode=PoolMode.TRANSACTION).",
    )


async def _check_pipeline_and_prepared(pool: ReadPool) -> tuple[DoctorCheck, DoctorCheck]:
    q = select_expr(lit(1))
    async with pool.trace() as tr, pool.pipeline() as pipe:
        h1 = pipe.add(q)
        h2 = pipe.add(q)
    _ = (h1.one(), h2.one())
    pipe_chk = (
        DoctorCheck(
            name="pipeline_1rtt",
            status=CheckStatus.PASS,
            detail="2-statement pipeline completed in 1 RTT",
        )
        if tr.rtts == 1
        else DoctorCheck(
            name="pipeline_1rtt",
            status=CheckStatus.FAIL,
            detail=f"2-statement pipeline took {tr.rtts} RTTs (expected 1)",
            remediation="Ensure connection proxy supports PostgreSQL v3 pipelining.",
        )
    )
    prep_detail = (
        "prepared statements enabled and verified"
        if pool.prepared_statements
        else "unnamed statement mode (prepared_statements=False) verified"
    )
    prep_chk = DoctorCheck(
        name="prepared_statements",
        status=CheckStatus.PASS,
        detail=prep_detail,
    )
    return pipe_chk, prep_chk


async def _run_write_probes(pool: ReadPool) -> list[DoctorCheck]:
    if not isinstance(pool, Pool):
        return [
            DoctorCheck(
                name="write_probe",
                status=CheckStatus.SKIP,
                detail="Skipped write probes on ReadPool",
            )
        ]
    checks: list[DoctorCheck] = []
    # 1. Temp table ON COMMIT DROP + INSERT ... RETURNING probe inside rolled-back tx.
    try:
        ddl_wires = [
            ddl_to_wire(d) for d in CompiledDdl.create_table_from_ir(_DoctorTempProbe._to_ir_spec())
        ]
        ins_wire = compiled_to_wire(
            compile_statement(
                insert(_DoctorTempProbe)
                .values(_DoctorTempProbe(probe_val=1))
                .returning(_DoctorTempProbe.probe_val)
            )
        )
        conn = await pool._engine.acquire()
        try:
            await conn.execute_batch(
                [
                    BEGIN_SILENT_WIRE_STMT,
                    *ddl_wires,
                    WireStmt(
                        sql=ins_wire.sql,
                        params=ins_wire.params,
                        param_oids=ins_wire.param_oids,
                        cacheable=False,
                        silent=True,
                    ),
                    ROLLBACK_SILENT_WIRE_STMT,
                ]
            )
        finally:
            pool._engine.release(conn)
        checks.append(
            DoctorCheck(
                name="temp_staging_and_returning",
                status=CheckStatus.PASS,
                detail="Temp staging (ON COMMIT DROP) + INSERT RETURNING verified (rolled back)",
            )
        )
    except Exception as exc:  # noqa: BLE001 — surface diagnostic check failure
        checks.append(
            DoctorCheck(
                name="temp_staging_and_returning",
                status=CheckStatus.FAIL,
                detail=f"Temp staging probe failed: {exc}",
            )
        )

    # 2. Schema CREATE privilege check on current_schema().
    try:
        has_priv = await pool.scalar(
            select_expr(
                func(
                    "has_schema_privilege",
                    current_schema(),
                    lit("CREATE"),
                )
            )
        )
        checks.append(
            DoctorCheck(
                name="schema_create_privilege",
                status=CheckStatus.PASS if has_priv else CheckStatus.WARN,
                detail=(
                    "Current role has CREATE privilege on active schema"
                    if has_priv
                    else "Current role lacks CREATE privilege on active schema"
                ),
            )
        )
    except Exception as exc:  # noqa: BLE001 — diagnostic warn on restricted catalog
        checks.append(
            DoctorCheck(
                name="schema_create_privilege",
                status=CheckStatus.WARN,
                detail=f"Could not inspect schema CREATE privilege: {exc}",
            )
        )
    return checks


async def _check_bound_schema(pool: ReadPool) -> DoctorCheck:
    report = await pool.verify_schema()
    if report.ok:
        return DoctorCheck(
            name="schema_contract",
            status=CheckStatus.PASS,
            detail=(
                f"Verified {report.checked} bound registry table(s) via zero-execution Describe"
            ),
        )
    first = report.issues[0]
    return DoctorCheck(
        name="schema_contract",
        status=CheckStatus.FAIL,
        detail=(
            f"{len(report.issues)} schema contract issue(s) across {report.checked} table(s); "
            f"first: {first.label}: {first.message}"
        ),
        remediation="Run `pgdorm migration upgrade` or reconcile drifted tables against Registry.",
    )


async def doctor(pool: ReadPool | DualPool, *, write_probe: bool = False) -> DoctorReport:
    """Run non-destructive live PostgreSQL health, TLS, pipeline, and privilege checks."""
    target: ReadPool = pool.tx if isinstance(pool, DualPool) else pool
    ver_ok = target.server_version_num >= min_postgres_version()
    pooler_chk = await _probe_pooler_mode(target)
    checks: list[DoctorCheck] = [
        DoctorCheck(
            name="server_version",
            status=CheckStatus.PASS if ver_ok else CheckStatus.FAIL,
            detail=f"PostgreSQL {target.server_version} ({target.server_version_num})",
            remediation=None if ver_ok else "Upgrade to PostgreSQL 18 or newer.",
        ),
        pooler_chk,
        DoctorCheck(
            name="transport_tls",
            status=CheckStatus.PASS if target.tls_active else CheckStatus.WARN,
            detail="TLS active" if target.tls_active else "Plaintext connection (TLS inactive)",
            remediation=None if target.tls_active else "Configure sslmode=require or verify-full.",
        ),
        DoctorCheck(
            name="channel_binding",
            status=CheckStatus.PASS if target.channel_binding else CheckStatus.WARN,
            detail=(
                "SCRAM-SHA-256-PLUS channel binding active"
                if target.channel_binding
                else "Channel binding not negotiated"
            ),
            remediation=(
                None
                if target.channel_binding
                else "Use TLS with SCRAM-SHA-256-PLUS (channel_binding=require)."
            ),
        ),
    ]
    pipe_chk, prep_chk = await _check_pipeline_and_prepared(target)
    checks.extend((pipe_chk, prep_chk))
    if isinstance(pool, DualPool):
        try:
            await pool.direct.scalar(select_expr(lit(1)))
            checks.append(
                DoctorCheck(
                    name="dual_direct_pool",
                    status=CheckStatus.PASS,
                    detail="Direct companion pool reachable for DDL/LISTEN/session ops",
                )
            )
        except Exception as exc:  # noqa: BLE001 — diagnostic check
            checks.append(
                DoctorCheck(
                    name="dual_direct_pool",
                    status=CheckStatus.FAIL,
                    detail=f"Direct companion pool probe failed: {exc}",
                )
            )
    if write_probe:
        checks.extend(await _run_write_probes(target))
    if target.registry is not None:
        checks.append(await _check_bound_schema(target))

    return DoctorReport(
        server_version=target.server_version,
        server_version_num=target.server_version_num,
        pool_mode=target.pool_mode,
        tls_active=target.tls_active,
        channel_binding=target.channel_binding,
        checks=tuple(checks),
        recommended_connect_snippet=_build_snippet(pool),
    )
