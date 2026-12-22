from contextlib import suppress
from dataclasses import dataclass
from uuid import UUID

from pgdorm.enums import CheckStatus, OnCommit, PoolMode
from pgdorm.model import Col, JsonObject, Table, col
from pgdorm.query import StageOptions, func, lit, new, old, select, select_expr, update
from pgdorm.runtime._exec import ExplainOptions, TxOptions
from pgdorm.runtime._pool._dual_pool import DualPool
from pgdorm.runtime._pool._pool import Pool
from pgdorm.runtime._pool._read_pool import ReadPool
from pgdorm.runtime._primitives import PgExtension, PgNamespace


@dataclass(frozen=True, kw_only=True, slots=True)
class DoctorCheck:
    name: str
    status: CheckStatus
    detail: str
    remediation: str | None = None

    def to_dict(self) -> JsonObject:
        return {
            "name": self.name,
            "status": str(self.status),
            "detail": self.detail,
            "remediation": self.remediation,
        }


@dataclass(frozen=True, kw_only=True, slots=True)
class DoctorReport:
    server_version: str
    server_version_num: int
    pool_mode: PoolMode
    tls_active: bool
    channel_binding: bool
    checks: tuple[DoctorCheck, ...]
    recommended_connect_snippet: str

    @property
    def ok(self) -> bool:
        return all(c.status is not CheckStatus.FAIL for c in self.checks)

    def to_dict(self) -> JsonObject:
        return {
            "ok": self.ok,
            "server_version": self.server_version,
            "server_version_num": self.server_version_num,
            "pool_mode": str(self.pool_mode),
            "tls_active": self.tls_active,
            "channel_binding": self.channel_binding,
            "checks": [c.to_dict() for c in self.checks],
            "recommended_connect_snippet": self.recommended_connect_snippet,
        }

    def format_text(self) -> str:
        header = (
            f"pgdorm doctor — PostgreSQL {self.server_version} "
            f"(num={self.server_version_num}, pool_mode={self.pool_mode}, "
            f"tls={'on' if self.tls_active else 'off'}, "
            f"channel_binding={'on' if self.channel_binding else 'off'})"
        )
        lines = [header, ""]
        badges = {s: s.upper() for s in CheckStatus}
        for chk in self.checks:
            lines.append(f"  [{badges[chk.status]}] {chk.name:<28} {chk.detail}")
            if chk.remediation is not None:
                lines.append(f"         -> {chk.remediation}")
        lines.extend(
            ["", "Recommended Pool.connect(...) configuration:", self.recommended_connect_snippet]
        )
        return "\n".join(lines)


class PgdormDoctorStage(Table, temp=OnCommit.DROP):
    code: Col[str] = col()
    val: Col[int] = col()


class _RollbackProbeError(Exception):
    pass


def _build_snippet(pool: ReadPool, *, is_dual: bool = False) -> str:
    if is_dual:
        return (
            'pool = await pg.DualPool.connect(\n    "postgresql://.../tx",\n'
            '    "postgresql://.../direct",\n)'
        )
    args = ['"postgresql://..."']
    if pool.pool_mode is PoolMode.TRANSACTION:
        args.append("pool_mode=pg.enums.PoolMode.TRANSACTION")
    elif pool.pool_mode is PoolMode.SESSION:
        args.append("pool_mode=pg.enums.PoolMode.SESSION")
    if not pool.prepared_statements:
        args.append("prepared_statements=False")
    return f"pool = await pg.Pool.connect(\n    {',\n    '.join(args)},\n)"


def _mk_check(
    name: str, ok: bool, detail: str, *, warn: bool = False, remediation: str | None = None
) -> DoctorCheck:
    return DoctorCheck(
        name=name,
        status=CheckStatus.PASS if ok else (CheckStatus.WARN if warn else CheckStatus.FAIL),
        detail=detail,
        remediation=None if ok else remediation,
    )


def _check_transport_and_version(pool: ReadPool, *, repack_note: str = "") -> list[DoctorCheck]:
    pg19_note = f" (PG 19+ additive features enabled{repack_note})" if pool.is_pg19 else ""
    cb = (
        _mk_check(
            "channel_binding",
            pool.channel_binding,
            "SCRAM-SHA-256-PLUS (tls-server-end-point) verified"
            if pool.channel_binding
            else "TLS active without SCRAM-SHA-256-PLUS channel binding",
            warn=True,
            remediation="Add ?channel_binding=require if your server supports SCRAM-SHA-256-PLUS.",
        )
        if pool.tls_active
        else DoctorCheck(
            name="channel_binding",
            status=CheckStatus.SKIP,
            detail="skipped (requires TLS transport)",
        )
    )
    return [
        DoctorCheck(
            name="server_version",
            status=CheckStatus.PASS,
            detail=f"PostgreSQL {pool.server_version} (num={pool.server_version_num}){pg19_note}",
        ),
        _mk_check(
            "transport_tls",
            pool.tls_active,
            "TLS encrypted transport active" if pool.tls_active else "plaintext TCP/Unix",
            warn=True,
            remediation="Use ?sslmode=verify-full&sslrootcert=system for cloud deployments.",
        ),
        cb,
    ]


async def _probe_read_checks(pool: ReadPool) -> tuple[list[DoctorCheck], list[DoctorCheck], str]:
    # Batch the 4 independent read-only probes into a single 1-RTT pipeline wave.
    async with pool.pipeline() as pipe:
        h_settings = pipe.add(
            select_expr(
                func("current_setting", "client_encoding"),
                func("current_setting", "TimeZone"),
                func("current_setting", "wal_level"),
                func("current_setting", "max_replication_slots"),
            )
        )
        h_uuid = pipe.scalar(
            select_expr(func("uuidv7")).allow_unprobeable(
                reason="probes native PostgreSQL 18 volatile uuidv7() generation"
            )
        )
        h_cat = pipe.add(select(PgNamespace).where(PgNamespace.nspname == "pg_catalog"))
        h_ext = pipe.add(
            select(PgExtension).where(
                PgExtension.extname.in_any(["btree_gist", "pg_stat_statements"])
            )
        )

    enc, tz, wal_level, slots_raw = h_settings.one()
    enc_ok = str(enc).upper() == "UTF8" and str(tz).upper() in {"UTC", "GMT", "ETC/UTC"}
    wal, slots = str(wal_level).lower(), int(str(slots_raw))
    state = "ready" if wal != "minimal" and slots > 0 else "needs logical decoding"
    repack_note = f"; REPACK (CONCURRENTLY) {state} (wal_level={wal}, slots={slots})"

    c1, c2 = pool._compile(select_expr(lit(1))), pool._compile(select_expr(lit(2)))
    async with pool.trace() as tr_pipe:
        rust_tx = await pool._rust.begin(read_only=True)
        try:
            pipe_res = await rust_tx.execute_pipeline([c1, c2], commit=True)
        except BaseException:  # pragma: no cover - defensive rollback on pipe error
            await rust_tx.rollback()
            raise
    pipe_ok = tr_pipe.rtts == 1 and pipe_res[0][0] == [(1,)] and pipe_res[1][0] == [(2,)]
    enc_checks = [
        _mk_check(
            "encoding_timezone",
            enc_ok,
            f"client_encoding={enc}, TimeZone={tz}",
            warn=True,
            remediation="pgdorm expects client_encoding=UTF8 and TimeZone=UTC.",
        ),
        _mk_check(
            "pipeline_1rtt",
            pipe_ok,
            f"2-query read transaction pipeline completed in {tr_pipe.rtts} RTT",
            remediation="Verify proxy supports PG v3 Extended Query pipelining.",
        ),
    ]

    generated_uuid = h_uuid.scalar()
    uuid_ok = isinstance(generated_uuid, UUID) and generated_uuid.version == 7
    cat_rows = h_cat.all()
    plan = await pool.explain(select_expr(lit(1)), ExplainOptions(disable_seqscan=False))
    installed = {row.extname: row.extversion for row in h_ext.all()}
    ext_summary = (
        ", ".join(f"{k} {v}" for k, v in sorted(installed.items()))
        if installed
        else "none of (btree_gist, pg_stat_statements) installed"
    )
    catalog_checks = [
        _mk_check(
            "pg18_uuidv7",
            uuid_ok,
            f"native PostgreSQL 18 uuidv7() verified ({generated_uuid})",
            remediation="Native uuidv7() requires PostgreSQL 18+.",
        ),
        _mk_check(
            "pg_catalog_access",
            bool(cat_rows),
            "pg_catalog introspection accessible",
            remediation="Migration introspection requires pg_catalog read access.",
        ),
        DoctorCheck(
            name="explain_json",
            status=CheckStatus.PASS,
            detail=f"EXPLAIN (FORMAT JSON) verified ({plan.root.node_type})",
        ),
        _mk_check(
            "extensions",
            "btree_gist" in installed,
            ext_summary,
            warn=True,
            remediation=(
                "Install btree_gist if your schema uses TemporalUnique, "
                "TemporalForeignKey, Exclude, or WITHOUT OVERLAPS."
            ),
        ),
    ]
    return enc_checks, catalog_checks, repack_note


async def _probe_prepared_and_rls(pool: ReadPool) -> list[DoctorCheck]:
    prep_q = select_expr(lit(42))
    async with pool.trace() as tr_prep:
        await pool.one(prep_q)
        await pool.one(prep_q)
    if pool.prepared_statements:
        hit = bool(tr_prep.statements and tr_prep.statements[-1].prepared_hit)
        prep_chk = _mk_check(
            "prepared_statements",
            hit,
            "protocol-level named prepared statements cached cleanly"
            if hit
            else "second execution did not hit prepared statement cache",
            warn=True,
            remediation="Behind max_prepared_statements=0 proxies, pass prepared_statements=False.",
        )
    else:
        prep_chk = DoctorCheck(
            name="prepared_statements",
            status=CheckStatus.PASS,
            detail="unnamed statement mode active (prepared_statements=False)",
        )

    async with (
        pool.read_transaction(TxOptions(local_settings={"pgdorm.doctor_probe": "ok"})) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        h_probe = pipe.scalar(select_expr(func("current_setting", "pgdorm.doctor_probe", True)))
    return [
        prep_chk,
        _mk_check(
            "rls_local_settings",
            h_probe.scalar() == "ok",
            "transaction-local set_config(..., true) verified",
            remediation="Proxy failed to preserve transaction-local GUCs.",
        ),
    ]


async def _run_write_probes(pool: Pool) -> list[DoctorCheck]:
    probe_old_new: tuple[int, int] | None = None
    miss_empty = False
    can_create_schema = False
    with suppress(_RollbackProbeError):
        async with pool.transaction() as tx:
            async with tx.pipeline(commit=False) as pipe:
                pipe.stage(
                    PgdormDoctorStage,
                    [
                        PgdormDoctorStage(code="probe-a", val=1),
                        PgdormDoctorStage(code="probe-b", val=2),
                    ],
                    StageOptions(analyze=False),
                )
                h_hit = pipe.add(
                    update(PgdormDoctorStage)
                    .set(val=10)
                    .where(PgdormDoctorStage.code == "probe-a")
                    .returning(old(PgdormDoctorStage.val), new(PgdormDoctorStage.val))
                )
                h_miss = pipe.add(
                    update(PgdormDoctorStage)
                    .set(val=10)
                    .where(PgdormDoctorStage.code == "probe-none")
                    .returning(old(PgdormDoctorStage.val), new(PgdormDoctorStage.val))
                )
                h_priv = pipe.scalar(
                    select_expr(func("has_database_privilege", func("current_database"), "CREATE"))
                )
            updated = h_hit.one()
            miss_empty = h_miss.all() == []
            probe_old_new = (int(updated[0]), int(updated[1]))
            can_create_schema = bool(h_priv.scalar())
            raise _RollbackProbeError
    stage_ok = miss_empty and probe_old_new == (1, 10)
    return [
        _mk_check(
            "temp_staging_and_returning",
            stage_ok,
            (
                "pg_temp (ON COMMIT DROP) + UNNEST WITH ORDINALITY + "
                f"PG 18 RETURNING OLD/NEW verified {probe_old_new}"
                if stage_ok
                else (
                    f"unexpected write probe result (old_new={probe_old_new}, "
                    f"miss_empty={miss_empty})"
                )
            ),
            remediation="Verify PG 18+ RETURNING OLD/NEW and pg_temp staging behavior.",
        ),
        _mk_check(
            "schema_create_privilege",
            can_create_schema,
            "current role can CREATE SCHEMA (ready for _pgdorm migrations)"
            if can_create_schema
            else "current role lacks CREATE privilege on database",
            warn=True,
            remediation="Grant CREATE on database or pre-create the _pgdorm schema for migrations.",
        ),
    ]


async def _probe_pooler_mode(pool: ReadPool) -> DoctorCheck:
    if pool.pool_mode is not PoolMode.DIRECT:
        return DoctorCheck(
            name="pooler_mode",
            status=CheckStatus.PASS,
            detail=f"explicit pooler mode configured (pool_mode={pool.pool_mode})",
        )
    probe = await pool._rust.probe_pooler_pid()
    if probe is None:
        return DoctorCheck(
            name="pooler_mode",
            status=CheckStatus.SKIP,
            detail="backend handshake PID unavailable for pooler check",
        )
    backend_pid, server_pid = probe
    ok = backend_pid == server_pid
    return _mk_check(
        "pooler_mode",
        ok,
        (
            f"direct PostgreSQL backend verified (pid={server_pid})"
            if ok
            else (
                f"connection pooler detected behind PoolMode.DIRECT "
                f"(handshake backend_pid={backend_pid} != pg_backend_pid()={server_pid})"
            )
        ),
        warn=True,
        remediation=(
            "Pass pool_mode=PoolMode.TRANSACTION (for transaction pooling) or "
            "pool_mode=PoolMode.SESSION (for session pooling) to avoid silent session-state bugs."
        ),
    )


async def _probe_dual_direct(dual: DualPool) -> DoctorCheck:
    val = await dual.direct.scalar(lit(1))
    pid_probe = await dual.direct._rust.probe_pooler_pid()
    direct_pid_ok = pid_probe is None or pid_probe[0] == pid_probe[1]
    ok = val == 1 and dual.direct.pool_mode is PoolMode.DIRECT and direct_pid_ok
    detail = (
        f"direct pool reachable (mode={dual.direct.pool_mode}, server={dual.direct.server_version})"
        if direct_pid_ok
        else (
            f"DualPool direct endpoint appears to be behind a pooler "
            f"(handshake pid={pid_probe[0]} != pg_backend_pid()={pid_probe[1]})"
            if pid_probe is not None
            else ""
        )
    )
    return _mk_check(
        "dual_direct_pool",
        ok,
        detail,
        remediation="Ensure DualPool direct_dsn points to a direct PostgreSQL endpoint.",
    )


async def doctor(pool: ReadPool | DualPool, *, write_probe: bool = False) -> DoctorReport:
    """Run live PostgreSQL 18+ compatibility checks (read-only unless `write_probe=True`)."""
    is_dual = isinstance(pool, DualPool)
    target: ReadPool = pool.tx if is_dual else pool
    enc_checks, catalog_checks, repack_note = await _probe_read_checks(target)
    checks = _check_transport_and_version(target, repack_note=repack_note)
    checks.append(await _probe_pooler_mode(target))
    checks.extend(enc_checks)
    checks.extend(await _probe_prepared_and_rls(target))
    checks.extend(catalog_checks)
    if is_dual:
        checks.append(await _probe_dual_direct(pool))
    if write_probe:
        if isinstance(target, Pool):
            checks.extend(await _run_write_probes(target))
        else:
            checks.append(
                DoctorCheck(
                    name="write_probe",
                    status=CheckStatus.SKIP,
                    detail="skipped on ReadPool (pass a read-write Pool for write_probe=True)",
                )
            )
    return DoctorReport(
        server_version=target.server_version,
        server_version_num=target.server_version_num,
        pool_mode=target.pool_mode,
        tls_active=target.tls_active,
        channel_binding=target.channel_binding,
        checks=tuple(checks),
        recommended_connect_snippet=_build_snippet(target, is_dual=is_dual),
    )
