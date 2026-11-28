from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pgdorm.model import Col, JsonObject, Table, col, pk
from pgdorm.query import PoolMode, func, lit, new, old, select, select_expr, update
from pgdorm.runtime._pool import Pool, ReadPool

type CheckStatus = Literal["pass", "warn", "fail", "skip"]


class PgExtension(Table, schema="pg_catalog", read_only=True):
    extname: Col[str] = pk()
    extversion: Col[str] = col()


class PgNamespace(Table, schema="pg_catalog", read_only=True):
    oid: Col[int] = pk()
    nspname: Col[str] = col()


class PgdormDoctorStage(Table, temp=True, on_commit="drop"):
    code: Col[str] = col()
    val: Col[int] = col()


class _RollbackProbe(Exception):
    """Sentinel used to cleanly roll back write probes without leaving catalog state."""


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
            "status": self.status,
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
        return all(c.status != "fail" for c in self.checks)

    def to_dict(self) -> JsonObject:
        return {
            "ok": self.ok,
            "server_version": self.server_version,
            "server_version_num": self.server_version_num,
            "pool_mode": self.pool_mode,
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
        badges = {"pass": "PASS", "warn": "WARN", "fail": "FAIL", "skip": "SKIP"}
        for chk in self.checks:
            lines.append(f"  [{badges[chk.status]}] {chk.name:<28} {chk.detail}")
            if chk.remediation is not None:
                lines.append(f"         -> {chk.remediation}")
        lines.extend(
            [
                "",
                "Recommended Pool.connect(...) configuration:",
                self.recommended_connect_snippet,
            ]
        )
        return "\n".join(lines)


def _build_snippet(pool: ReadPool) -> str:
    args = ['"postgresql://..."']
    if pool.pool_mode == "transaction":
        args.append('pool_mode="transaction"')
    if not pool.prepared_statements:
        args.append("prepared_statements=False")
    joined = ",\n    ".join(args)
    return f"pool = await pg.Pool.connect(\n    {joined},\n)"


async def _run_write_probes(pool: Pool) -> list[DoctorCheck]:
    results: list[DoctorCheck] = []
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
            raise _RollbackProbe
    except _RollbackProbe:
        pass

    results.append(
        DoctorCheck(
            name="temp_staging_and_returning",
            status="pass",
            detail=(
                "pg_temp (ON COMMIT DROP) + UNNEST WITH ORDINALITY + "
                f"PG 18 RETURNING OLD/NEW verified {probe_old_new}"
            ),
        )
    )
    results.append(
        DoctorCheck(
            name="schema_create_privilege",
            status="pass" if can_create_schema else "warn",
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
        )
    )
    return results


async def doctor(pool: ReadPool, *, write_probe: bool = False) -> DoctorReport:
    """Run live PostgreSQL 18+ compatibility checks against `pool`.

    By default only read-only probes run (zero schema mutations). Pass `write_probe=True`
    on a read-write `Pool` to also exercise `pg_temp` (`ON COMMIT DROP`), `UNNEST WITH ORDINALITY`,
    and PG 18 `RETURNING OLD/NEW` inside an immediately rolled-back transaction.
    """
    checks: list[DoctorCheck] = []

    pg19_note = " (PG 19+ additive features enabled)" if pool.is_pg19 else ""
    checks.append(
        DoctorCheck(
            name="server_version",
            status="pass",
            detail=f"PostgreSQL {pool.server_version} (num={pool.server_version_num}){pg19_note}",
        )
    )

    checks.append(
        DoctorCheck(
            name="transport_tls",
            status="pass" if pool.tls_active else "warn",
            detail="TLS encrypted transport active" if pool.tls_active else "plaintext TCP/Unix",
            remediation=(
                None
                if pool.tls_active
                else "Use ?sslmode=verify-full&sslrootcert=system for cloud deployments."
            ),
        )
    )

    if pool.channel_binding:
        checks.append(
            DoctorCheck(
                name="channel_binding",
                status="pass",
                detail="SCRAM-SHA-256-PLUS (tls-server-end-point) verified",
            )
        )
    elif pool.tls_active:
        checks.append(
            DoctorCheck(
                name="channel_binding",
                status="warn",
                detail="TLS active without SCRAM-SHA-256-PLUS channel binding",
                remediation=(
                    "Add ?channel_binding=require if your server supports SCRAM-SHA-256-PLUS."
                ),
            )
        )
    else:
        checks.append(
            DoctorCheck(
                name="channel_binding",
                status="skip",
                detail="skipped (requires TLS transport)",
            )
        )

    [(enc, tz)] = await pool.all(
        select_expr(
            func("current_setting", "client_encoding"),
            func("current_setting", "TimeZone"),
        )
    )
    enc_ok = str(enc).upper() == "UTF8" and str(tz).upper() in {"UTC", "GMT", "ETC/UTC"}
    checks.append(
        DoctorCheck(
            name="encoding_timezone",
            status="pass" if enc_ok else "warn",
            detail=f"client_encoding={enc}, TimeZone={tz}",
            remediation=None if enc_ok else "pgdorm expects client_encoding=UTF8 and TimeZone=UTC.",
        )
    )

    c1 = pool._compile(select_expr(lit(1)))
    c2 = pool._compile(select_expr(lit(2)))
    async with pool.trace() as tr_pipe:
        rust_tx = await pool._rust.begin(read_only=True)
        try:
            pipe_res = await rust_tx.execute_pipeline([c1, c2], commit=True)
        except BaseException:  # pragma: no cover - defensive rollback on pipe error
            await rust_tx.rollback()
            raise
    pipe_ok = tr_pipe.rtts == 1 and pipe_res[0][0] == [(1,)] and pipe_res[1][0] == [(2,)]
    checks.append(
        DoctorCheck(
            name="pipeline_1rtt",
            status="pass" if pipe_ok else "fail",
            detail=f"2-query read transaction pipeline completed in {tr_pipe.rtts} RTT",
            remediation=None
            if pipe_ok
            else "Verify proxy supports PG v3 Extended Query pipelining.",
        )
    )

    prep_q = select_expr(lit(42))
    async with pool.trace() as tr_prep:
        await pool.one(prep_q)
        await pool.one(prep_q)
    if pool.prepared_statements:
        hit = bool(tr_prep.statements and tr_prep.statements[-1].prepared_hit)
        checks.append(
            DoctorCheck(
                name="prepared_statements",
                status="pass" if hit else "warn",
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
        )
    else:
        checks.append(
            DoctorCheck(
                name="prepared_statements",
                status="pass",
                detail="unnamed statement mode active (prepared_statements=False)",
            )
        )

    async with pool.read_transaction(local_settings={"pgdorm.doctor_probe": "ok"}) as tx:
        [(probe_val,)] = await tx.all(
            select_expr(func("current_setting", "pgdorm.doctor_probe", True))
        )
    rls_ok = probe_val == "ok"
    checks.append(
        DoctorCheck(
            name="rls_local_settings",
            status="pass" if rls_ok else "fail",
            detail="transaction-local set_config(..., true) verified",
            remediation=None if rls_ok else "Proxy failed to preserve transaction-local GUCs.",
        )
    )

    [(generated_uuid,)] = await pool.all(select_expr(func("uuidv7")))
    uuid_ok = isinstance(generated_uuid, UUID) and generated_uuid.version == 7
    checks.append(
        DoctorCheck(
            name="pg18_uuidv7",
            status="pass" if uuid_ok else "fail",
            detail=f"native PostgreSQL 18 uuidv7() verified ({generated_uuid})",
            remediation=None if uuid_ok else "Native uuidv7() requires PostgreSQL 18+.",
        )
    )

    cat_rows = await pool.all(select(PgNamespace).where(PgNamespace.nspname == "pg_catalog"))
    checks.append(
        DoctorCheck(
            name="pg_catalog_access",
            status="pass" if cat_rows else "fail",
            detail="pg_catalog introspection accessible",
            remediation=None
            if cat_rows
            else "Migration introspection requires pg_catalog read access.",
        )
    )

    plan = await pool.explain(select_expr(lit(1)), disable_seqscan=False)
    checks.append(
        DoctorCheck(
            name="explain_json",
            status="pass",
            detail=f"EXPLAIN (FORMAT JSON) verified ({plan.root.node_type})",
        )
    )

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
    checks.append(
        DoctorCheck(
            name="extensions",
            status="pass" if has_btree_gist else "warn",
            detail=ext_summary,
            remediation=(
                None
                if has_btree_gist
                else "Install btree_gist if your schema uses TemporalPrimaryKey / WITHOUT OVERLAPS."
            ),
        )
    )

    if write_probe:
        if isinstance(pool, Pool):
            checks.extend(await _run_write_probes(pool))
        else:
            checks.append(
                DoctorCheck(
                    name="write_probe",
                    status="skip",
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
