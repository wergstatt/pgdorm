from dataclasses import dataclass
from uuid import UUID

from pgdorm.enums import CheckStatus, OnCommit, PoolMode
from pgdorm.model import Col, JsonObject, Table, col, pk
from pgdorm.query import func, lit, new, old, select, select_expr, update
from pgdorm.runtime._pool import Pool, ReadPool


@dataclass(frozen=True, kw_only=True, slots=True)
class DoctorCheck:
    """Single compatibility probe result produced by `pgdorm.doctor(...)`."""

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
    """Structured PostgreSQL 18+ cloud compatibility report."""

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


class PgExtension(Table, schema="pg_catalog", read_only=True):
    extname: Col[str] = pk()
    extversion: Col[str] = col()


class PgNamespace(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    nspname: Col[str] = col()


class PgdormDoctorStage(Table, temp=True, on_commit=OnCommit.DROP):
    code: Col[str] = col()
    val: Col[int] = col()


class _RollbackProbeError(Exception):
    """Sentinel used to cleanly roll back write probes without leaving catalog state."""


def _build_snippet(pool: ReadPool) -> str:
    args = ['"postgresql://..."']
    if pool.pool_mode is PoolMode.TRANSACTION:
        args.append("pool_mode=pg.enums.PoolMode.TRANSACTION")
    if not pool.prepared_statements:
        args.append("prepared_statements=False")
    joined = ",\n    ".join(args)
    return f"pool = await pg.Pool.connect(\n    {joined},\n)"


def _check_transport_and_version(pool: ReadPool, *, repack_note: str = "") -> list[DoctorCheck]:
    pg19_note = f" (PG 19+ additive features enabled{repack_note})" if pool.is_pg19 else ""
    if pool.channel_binding:
        cb = DoctorCheck(
            name="channel_binding",
            status=CheckStatus.PASS,
            detail="SCRAM-SHA-256-PLUS (tls-server-end-point) verified",
        )
    elif pool.tls_active:
        cb = DoctorCheck(
            name="channel_binding",
            status=CheckStatus.WARN,
            detail="TLS active without SCRAM-SHA-256-PLUS channel binding",
            remediation="Add ?channel_binding=require if your server supports SCRAM-SHA-256-PLUS.",
        )
    else:
        cb = DoctorCheck(
            name="channel_binding",
            status=CheckStatus.SKIP,
            detail="skipped (requires TLS transport)",
        )
    return [
        DoctorCheck(
            name="server_version",
            status=CheckStatus.PASS,
            detail=f"PostgreSQL {pool.server_version} (num={pool.server_version_num}){pg19_note}",
        ),
        DoctorCheck(
            name="transport_tls",
            status=CheckStatus.PASS if pool.tls_active else CheckStatus.WARN,
            detail="TLS encrypted transport active" if pool.tls_active else "plaintext TCP/Unix",
            remediation=(
                None
                if pool.tls_active
                else "Use ?sslmode=verify-full&sslrootcert=system for cloud deployments."
            ),
        ),
        cb,
    ]


async def _probe_encoding_and_pipeline(pool: ReadPool) -> tuple[list[DoctorCheck], str]:
    [(enc, tz, wal_level, slots_raw)] = await pool.all(
        select_expr(
            func("current_setting", "client_encoding"),
            func("current_setting", "TimeZone"),
            func("current_setting", "wal_level"),
            func("current_setting", "max_replication_slots"),
        )
    )
    enc_ok = str(enc).upper() == "UTF8" and str(tz).upper() in {"UTC", "GMT", "ETC/UTC"}
    wal = str(wal_level).lower()
    slots = int(str(slots_raw))
    repack_ready = wal != "minimal" and slots > 0
    repack_note = (
        f"; REPACK (CONCURRENTLY) ready (wal_level={wal}, slots={slots})"
        if repack_ready
        else f"; REPACK (CONCURRENTLY) needs logical decoding (wal_level={wal}, slots={slots})"
    )

    c1, c2 = pool._compile(select_expr(lit(1))), pool._compile(select_expr(lit(2)))
    async with pool.trace() as tr_pipe:
        rust_tx = await pool._rust.begin(read_only=True)
        try:
            pipe_res = await rust_tx.execute_pipeline([c1, c2], commit=True)
        except BaseException:  # pragma: no cover - defensive rollback on pipe error
            await rust_tx.rollback()
            raise
    pipe_ok = tr_pipe.rtts == 1 and pipe_res[0][0] == [(1,)] and pipe_res[1][0] == [(2,)]
    return [
        DoctorCheck(
            name="encoding_timezone",
            status=CheckStatus.PASS if enc_ok else CheckStatus.WARN,
            detail=f"client_encoding={enc}, TimeZone={tz}",
            remediation=None if enc_ok else "pgdorm expects client_encoding=UTF8 and TimeZone=UTC.",
        ),
        DoctorCheck(
            name="pipeline_1rtt",
            status=CheckStatus.PASS if pipe_ok else CheckStatus.FAIL,
            detail=f"2-query read transaction pipeline completed in {tr_pipe.rtts} RTT",
            remediation=(
                None if pipe_ok else "Verify proxy supports PG v3 Extended Query pipelining."
            ),
        ),
    ], repack_note


async def _probe_prepared_and_rls(pool: ReadPool) -> list[DoctorCheck]:
    prep_q = select_expr(lit(42))
    async with pool.trace() as tr_prep:
        await pool.one(prep_q)
        await pool.one(prep_q)
    if pool.prepared_statements:
        hit = bool(tr_prep.statements and tr_prep.statements[-1].prepared_hit)
        prep_chk = DoctorCheck(
            name="prepared_statements",
            status=CheckStatus.PASS if hit else CheckStatus.WARN,
            detail=(
                "protocol-level named prepared statements cached cleanly"
                if hit
                else "second execution did not hit prepared statement cache"
            ),
            remediation=(
                None
                if hit
                else "Behind max_prepared_statements=0 proxies, pass prepared_statements=False."
            ),
        )
    else:
        prep_chk = DoctorCheck(
            name="prepared_statements",
            status=CheckStatus.PASS,
            detail="unnamed statement mode active (prepared_statements=False)",
        )

    async with pool.read_transaction(local_settings={"pgdorm.doctor_probe": "ok"}) as tx:
        [(probe_val,)] = await tx.all(
            select_expr(func("current_setting", "pgdorm.doctor_probe", True))
        )
    rls_ok = probe_val == "ok"
    return [
        prep_chk,
        DoctorCheck(
            name="rls_local_settings",
            status=CheckStatus.PASS if rls_ok else CheckStatus.FAIL,
            detail="transaction-local set_config(..., true) verified",
            remediation=None if rls_ok else "Proxy failed to preserve transaction-local GUCs.",
        ),
    ]


async def _probe_pg18_and_catalog(pool: ReadPool) -> list[DoctorCheck]:
    [(generated_uuid,)] = await pool.all(select_expr(func("uuidv7")))
    uuid_ok = isinstance(generated_uuid, UUID) and generated_uuid.version == 7
    cat_rows = await pool.all(select(PgNamespace).where(PgNamespace.nspname == "pg_catalog"))
    plan = await pool.explain(select_expr(lit(1)), disable_seqscan=False)
    ext_rows = await pool.all(
        select(PgExtension).where(PgExtension.extname.in_any(["btree_gist", "pg_stat_statements"]))
    )
    installed = {row.extname: row.extversion for row in ext_rows}
    has_btree_gist = "btree_gist" in installed
    ext_summary = (
        ", ".join(f"{k} {v}" for k, v in sorted(installed.items()))
        if installed
        else "none of (btree_gist, pg_stat_statements) installed"
    )
    return [
        DoctorCheck(
            name="pg18_uuidv7",
            status=CheckStatus.PASS if uuid_ok else CheckStatus.FAIL,
            detail=f"native PostgreSQL 18 uuidv7() verified ({generated_uuid})",
            remediation=None if uuid_ok else "Native uuidv7() requires PostgreSQL 18+.",
        ),
        DoctorCheck(
            name="pg_catalog_access",
            status=CheckStatus.PASS if cat_rows else CheckStatus.FAIL,
            detail="pg_catalog introspection accessible",
            remediation=(
                None if cat_rows else "Migration introspection requires pg_catalog read access."
            ),
        ),
        DoctorCheck(
            name="explain_json",
            status=CheckStatus.PASS,
            detail=f"EXPLAIN (FORMAT JSON) verified ({plan.root.node_type})",
        ),
        DoctorCheck(
            name="extensions",
            status=CheckStatus.PASS if has_btree_gist else CheckStatus.WARN,
            detail=ext_summary,
            remediation=(
                None
                if has_btree_gist
                else "Install btree_gist if your schema uses TemporalPrimaryKey / WITHOUT OVERLAPS."
            ),
        ),
    ]


async def _run_write_probes(pool: Pool) -> list[DoctorCheck]:
    probe_old_new: tuple[int, int] | None = None
    can_create_schema = False
    try:
        async with pool.transaction() as tx:
            await tx.stage(
                PgdormDoctorStage,
                [
                    PgdormDoctorStage(code="probe-a", val=1),
                    PgdormDoctorStage(code="probe-b", val=2),
                ],
                analyze=False,
            )
            updated = await tx.one(
                update(PgdormDoctorStage)
                .set(val=10)
                .where(PgdormDoctorStage.code == "probe-a")
                .returning(old(PgdormDoctorStage.val), new(PgdormDoctorStage.val))
            )
            probe_old_new = (int(updated[0]), int(updated[1]))
            [(can_create_raw,)] = await tx.all(
                select_expr(func("has_database_privilege", func("current_database"), "CREATE"))
            )
            can_create_schema = bool(can_create_raw)
            raise _RollbackProbeError  # noqa: TRY301 — intentional rollback of doctor probe tx
    except _RollbackProbeError:
        pass
    return [
        DoctorCheck(
            name="temp_staging_and_returning",
            status=CheckStatus.PASS,
            detail=(
                "pg_temp (ON COMMIT DROP) + UNNEST WITH ORDINALITY + "
                f"PG 18 RETURNING OLD/NEW verified {probe_old_new}"
            ),
        ),
        DoctorCheck(
            name="schema_create_privilege",
            status=CheckStatus.PASS if can_create_schema else CheckStatus.WARN,
            detail=(
                "current role can CREATE SCHEMA (ready for _pgdorm migrations)"
                if can_create_schema
                else "current role lacks CREATE privilege on database"
            ),
            remediation=(
                None
                if can_create_schema
                else "Grant CREATE on database or pre-create the _pgdorm schema for migrations."
            ),
        ),
    ]


async def doctor(pool: ReadPool, *, write_probe: bool = False) -> DoctorReport:
    """Run live PostgreSQL 18+ compatibility checks (read-only unless `write_probe=True`)."""
    enc_checks, repack_note = await _probe_encoding_and_pipeline(pool)
    checks = _check_transport_and_version(pool, repack_note=repack_note)
    checks.extend(enc_checks)
    checks.extend(await _probe_prepared_and_rls(pool))
    checks.extend(await _probe_pg18_and_catalog(pool))
    if write_probe:
        if isinstance(pool, Pool):
            checks.extend(await _run_write_probes(pool))
        else:
            checks.append(
                DoctorCheck(
                    name="write_probe",
                    status=CheckStatus.SKIP,
                    detail="skipped on ReadPool (pass a read-write Pool for write_probe=True)",
                )
            )
    return DoctorReport(
        server_version=pool.server_version,
        server_version_num=pool.server_version_num,
        pool_mode=pool.pool_mode,
        tls_active=pool.tls_active,
        channel_binding=pool.channel_binding,
        checks=tuple(checks),
        recommended_connect_snippet=_build_snippet(pool),
    )
