"""Self-hosted `_pgdm` migration ledger bootstrap and lease acquisition."""

import os
import socket
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol, runtime_checkable
from uuid import NAMESPACE_URL, UUID, uuid5

from pgdorm.migrate._catalog import (
    PGDORM_SCHEMA,
    HasEngineProto,
    HistoryDivergenceError,
    MigrationLockError,
    MigrationPlan,
    snapshot_from_tables,
)
from pgdorm.migrate._exec._ledger_models import (
    PGDORM_LEDGER_TABLES,
    LedgerLayout,
    MigrationEventRecord,
    MigrationRecord,
    MigrationStatusType,
)
from pgdorm.migrate.enums import (
    MigrationEventTypeEnum,
    MigrationModeEnum,
    MigrationStatusEnum,
)
from pgdorm.model import Int4, TypeTable, cast, func, lit
from pgdorm.query import (
    CompiledQuery,
    Insert,
    Returning,
    Select,
    insert,
    select,
    select_expr,
    update,
)
from pgdorm.query._internal import CompiledDdl, compile_type_table_seed
from pgdorm.runtime import Pool, PostgresError, ReadPool, sqlstate_of

_LEDGER_LAYOUT_VERSION = 6
_LEDGER_FINGERPRINT_CACHE: UUID | None = None
_RECLAIM_DETAIL = "Migration lease expired and was reclaimed"
_BOOTSTRAP_LOCK_KEY = "pgdorm:_pgdm_bootstrap"
_MISSING_LEDGER_SQLSTATES: frozenset[str] = frozenset({"42P01", "3F000"})
_OUTDATED_LEDGER_SQLSTATE = "42703"
_BOOTSTRAPPED_POOLS: set[tuple[int, str]] = set()


@runtime_checkable
class _HasDsn(Protocol):
    @property
    def dsn(self) -> str: ...


def _pool_token(pool: object) -> tuple[int, str]:
    eng = pool._engine if isinstance(pool, HasEngineProto) else pool
    dsn = (
        pool.dsn
        if isinstance(pool, _HasDsn) and pool.dsn
        else (eng.dsn if isinstance(eng, _HasDsn) and eng.dsn else "")
    )
    return (id(eng), dsn)


def _is_missing_ledger_error(exc: Exception) -> bool:
    return sqlstate_of(exc) in _MISSING_LEDGER_SQLSTATES


def _is_missing_or_outdated_ledger_error(exc: Exception) -> bool:
    code = sqlstate_of(exc)
    return code in _MISSING_LEDGER_SQLSTATES or code == _OUTDATED_LEDGER_SQLSTATE


async def cancel_stale_backends(pool: Pool, pids: Sequence[int]) -> None:
    """Cancel PostgreSQL backends that held expired migration leases (excluding own PID)."""
    unique_pids = tuple(dict.fromkeys(pids))
    async with pool.transaction() as tx:
        my_pid = int(await tx.scalar(select_expr(func("pg_backend_pid", returns=int))))
        targets = [pid for pid in unique_pids if pid != my_pid]
        if targets:
            async with tx.pipeline(commit=True) as pipe:
                for pid in targets:
                    pipe.add(
                        select_expr(
                            func("pg_cancel_backend", cast(lit(pid), Int4))
                        ).allow_unprobeable(
                            reason="cancel stale backend after reclaiming expired migration lease"
                        )
                    )


async def maybe_cancel_reclaimed(pool: Pool, rows: Sequence[Sequence[object]]) -> None:
    """Cancel any non-null backend PIDs returned from an expired-lease reclaim update."""
    reclaimed = [r[0] for r in rows if isinstance(r[0], int)]
    if reclaimed:
        await cancel_stale_backends(pool, reclaimed)


def default_runner_id() -> str:
    """Return a diagnostic owner label (`host:pid`) for lease tracking."""
    return f"{socket.gethostname()}:{os.getpid()}"


def _ledger_fingerprint() -> UUID:
    global _LEDGER_FINGERPRINT_CACHE  # noqa: PLW0603
    if _LEDGER_FINGERPRINT_CACHE is None:
        snap = snapshot_from_tables(*PGDORM_LEDGER_TABLES, schema=PGDORM_SCHEMA)
        _LEDGER_FINGERPRINT_CACHE = uuid5(
            NAMESPACE_URL, f"pgdorm:ledger:v{_LEDGER_LAYOUT_VERSION}:{snap.canonical_hash()}"
        )
    return _LEDGER_FINGERPRINT_CACHE


async def _read_layout_state(conn: Pool | ReadPool) -> tuple[UUID | None, bool]:
    try:
        row = await conn.one_or_none(
            select(LedgerLayout)
            .columns(LedgerLayout.fingerprint)
            .limit(1, allow_unordered=True, reason="single-row ledger layout metadata table")
        )
    except Exception as exc:
        code = sqlstate_of(exc)
        if code in ("3F000", "42P01"):
            return None, False
        if code == "42703":
            return None, True
        raise
    return (row[0], True) if row is not None else (None, True)


async def _read_layout_fingerprint(conn: Pool | ReadPool) -> UUID | None:
    fp, _ = await _read_layout_state(conn)
    return fp


def _build_ledger_upgrade_column_ddls() -> list[CompiledQuery]:
    snap = snapshot_from_tables(*PGDORM_LEDGER_TABLES, schema=PGDORM_SCHEMA)
    out: list[CompiledQuery] = []
    for tbl_snap in snap.tables.values():
        for c in tbl_snap.columns:
            if c.nullable and not c.primary_key:
                default_part = f" DEFAULT {c.default_sql}" if c.default_sql is not None else ""
                ddl = CompiledDdl.add_column(
                    PGDORM_SCHEMA,
                    tbl_snap.name,
                    f"{c.name} {c.pg_type}{default_part}",
                    if_not_exists=True,
                )
                out.append(CompiledQuery(sql=ddl.sql, params=(), op_tag="ddl", cacheable=False))
    return out


async def ensure_pgdorm_schema(pool: Pool) -> None:
    """Idempotently bootstrap `_pgdm` with a 0-RTT warm / 1-RTT cold layout stamp."""
    tok = _pool_token(pool)
    if tok in _BOOTSTRAPPED_POOLS:
        return

    expected_fp = _ledger_fingerprint()
    existing_fp, schema_exists = await _read_layout_state(pool)
    if existing_fp == expected_fp:
        _BOOTSTRAPPED_POOLS.add(tok)
        return

    ddl_queries: list[CompiledQuery] = [
        CompiledQuery(
            sql=CompiledDdl.create_schema(PGDORM_SCHEMA, if_not_exists=True).sql,
            params=(),
            op_tag="ddl",
            cacheable=False,
        )
    ]
    seed_queries: list[CompiledQuery] = []
    for tbl in PGDORM_LEDGER_TABLES:
        for ddl in CompiledDdl.create_table_from_ir(tbl._to_ir_spec(), if_not_exists=True):
            ddl_queries.append(CompiledQuery(sql=ddl.sql, params=(), op_tag="ddl", cacheable=False))
        if isinstance(tbl, type) and issubclass(tbl, TypeTable):
            seed_sql, seed_params = compile_type_table_seed(tbl)
            seed_queries.append(
                CompiledQuery(sql=seed_sql, params=seed_params, op_tag="ddl", cacheable=False)
            )
    if schema_exists:
        ddl_queries.extend(_build_ledger_upgrade_column_ddls())
    layout_stmt = (
        insert(LedgerLayout)
        .values(
            LedgerLayout(
                ledger_layout_id=1,
                layout_version=_LEDGER_LAYOUT_VERSION,
                fingerprint=expected_fp,
            )
        )
        .on_conflict_do_update(
            LedgerLayout.ledger_layout_id,
            update_cols=(LedgerLayout.layout_version, LedgerLayout.fingerprint),
        )
    )
    async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.add(
            select_expr(
                func("pg_advisory_xact_lock", func("hashtext", _BOOTSTRAP_LOCK_KEY))
            ).allow_unprobeable(reason="migration bootstrap advisory lock")
        )
        for dq in ddl_queries:
            pipe._enqueue(None, dq, with_handle=False)
        for sq in seed_queries:
            pipe._enqueue(None, sq, with_handle=False)
        pipe.add(layout_stmt)
    _BOOTSTRAPPED_POOLS.add(tok)


def _reclaim_expired_stmt(target_schema: str, now: datetime) -> Returning[tuple[int | None]]:
    return (
        update(MigrationRecord)
        .set(
            migration_status_type_id=int(MigrationStatusEnum.FAILED),
            finished_at=now,
            locked_by=None,
            lease_expires_at=None,
            error_detail=_RECLAIM_DETAIL,
        )
        .where(
            MigrationRecord.target_schema == target_schema,
            MigrationRecord.migration_status_type_id == MigrationStatusType.RUNNING,
            MigrationRecord.lease_expires_at < now,
        )
        .returning(MigrationRecord.backend_pid)
    )


def _start_event_insert(start_detail: str | None) -> Insert[MigrationEventRecord]:
    seq_expr = func(
        "pg_get_serial_sequence", f"{PGDORM_SCHEMA}.migration_record", "migration_record_id"
    )
    return (
        insert(MigrationEventRecord)
        .values(
            migration_record_id=func("currval", seq_expr, returns=int),
            migration_event_type_id=int(MigrationEventTypeEnum.START),
            detail=start_detail,
        )
        .allow_unprobeable(
            reason="uses currval() chained to preceding pipelined migration INSERT in 1 RTT"
        )
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class LeaseOptions:
    """Optional lease TTL, managed schemas/roles, and owner tag for `acquire_running`."""

    lease_seconds: int = 300
    managed_schemas: tuple[str, ...] = ()
    managed_roles: tuple[str, ...] | None = None
    locked_by: str | None = None


def prune_stale_failed(
    applied: MigrationRecord | None, failed: MigrationRecord | None
) -> MigrationRecord | None:
    if (
        failed is not None
        and applied is not None
        and failed.migration_record_id <= applied.migration_record_id
    ):
        return None
    return failed


def latest_by_status_query(schema: str) -> Select[MigrationRecord]:
    """Return latest RUNNING, APPLIED, and FAILED rows for `schema` in 1 DISTINCT ON statement."""
    return (
        select(MigrationRecord)
        .distinct(MigrationRecord.migration_status_type_id)
        .where(MigrationRecord.target_schema == schema)
        .order_by(
            MigrationRecord.migration_status_type_id,
            MigrationRecord.migration_record_id.desc(),
        )
    )


def unpack_latest_by_status(
    rows: Sequence[MigrationRecord],
) -> tuple[MigrationRecord | None, MigrationRecord | None, MigrationRecord | None]:
    """Extract `(active_running, latest_applied, latest_failed)` from DISTINCT ON ledger rows."""
    by_status = {r.migration_status_type_id: r for r in rows}
    active = by_status.get(int(MigrationStatusEnum.RUNNING))
    applied = by_status.get(int(MigrationStatusEnum.APPLIED))
    return (
        active,
        applied,
        prune_stale_failed(applied, by_status.get(int(MigrationStatusEnum.FAILED))),
    )


def _raise_if_active_running(active: MigrationRecord | None, target_schema: str) -> None:
    if active is not None:
        raise MigrationLockError(
            f"Active migration '{active.version}' ({active.locked_by or 'unknown'}) "
            f"already holds the lease for schema '{target_schema}'"
        )


async def check_no_active_running(
    pool: Pool, target_schema: str, *, fetch_latest: bool = False
) -> MigrationRecord | None:
    """Reclaim expired leases, reject active runners, and optionally return latest applied."""
    await ensure_pgdorm_schema(pool)
    attempt = 0
    while True:
        try:
            async with pool.pipeline() as pipe:
                h_reclaimed = pipe.add(_reclaim_expired_stmt(target_schema, datetime.now(UTC)))
                h_latest = pipe.add(latest_by_status_query(target_schema))
            reclaimed_rows, latest_rows = h_reclaimed.all(), h_latest.all()
        except Exception as exc:
            if attempt == 0 and _is_missing_or_outdated_ledger_error(exc):
                attempt += 1
                _BOOTSTRAPPED_POOLS.discard(_pool_token(pool))
                await ensure_pgdorm_schema(pool)
                continue
            raise
        await maybe_cancel_reclaimed(pool, reclaimed_rows)
        active, applied, _ = unpack_latest_by_status(latest_rows)
        _raise_if_active_running(active, target_schema)
        return applied if fetch_latest else None


async def _acquire_fast_1rtt(
    pool: Pool,
    *,
    eff_schema: str,
    reclaim_stmt: Returning[tuple[int | None]],
    ins_stmt: Returning[MigrationRecord],
    start_detail: str | None,
) -> int:
    try:
        async with pool.pipeline() as pipe:
            h_reclaimed = pipe.add(reclaim_stmt)
            h_ins = pipe.add(ins_stmt)
            pipe.add(_start_event_insert(start_detail))
        await maybe_cancel_reclaimed(pool, h_reclaimed.all())
        return h_ins.one().migration_record_id
    except Exception as exc:
        if isinstance(exc, PostgresError) and exc.sqlstate == "23505":
            raise MigrationLockError(
                f"Active migration already holds the lease for schema '{eff_schema}'"
            ) from exc
        raise


async def _acquire_with_parent_check(
    pool: Pool,
    *,
    eff_schema: str,
    lock_key: str,
    reclaim_stmt: Returning[tuple[int | None]],
    ins_stmt: Returning[MigrationRecord],
    parent_version: str | None,
    start_detail: str | None,
) -> int:
    async with pool.transaction() as tx:
        async with tx.pipeline() as pipe:
            pipe.add(
                select_expr(
                    func("pg_advisory_xact_lock", func("hashtext", lock_key))
                ).allow_unprobeable(reason="migration lease advisory lock")
            )
            h_reclaimed = pipe.add(reclaim_stmt)
            h_active = pipe.add(
                select(MigrationRecord)
                .where(
                    MigrationRecord.target_schema == eff_schema,
                    MigrationRecord.migration_status_type_id == MigrationStatusType.RUNNING,
                )
                .limit(1, allow_unordered=True, reason="at most one active lease per schema")
            )
            h_latest = pipe.add(
                select(MigrationRecord)
                .columns(MigrationRecord.version)
                .where(
                    MigrationRecord.target_schema == eff_schema,
                    MigrationRecord.migration_status_type_id == MigrationStatusType.APPLIED,
                )
                .order_by(MigrationRecord.migration_record_id.desc())
                .limit(1)
            )
        reclaimed_rows = h_reclaimed.all()
        active = h_active.one_or_none()
        if active is not None:
            raise MigrationLockError(
                f"Active migration '{active.version}' ({active.locked_by or 'unknown'}) "
                f"already holds the lease for schema '{eff_schema}'"
            )
        latest_row = h_latest.one_or_none()
        actual_ver = latest_row[0] if latest_row is not None else None
        if actual_ver != parent_version:
            raise HistoryDivergenceError(
                f"Latest applied version changed for schema '{eff_schema}': "
                f"expected {parent_version!r}, found {actual_ver!r}"
            )
        async with tx.pipeline(commit=True) as pipe2:
            h_ins2 = pipe2.add(ins_stmt)
            pipe2.add(_start_event_insert(start_detail))
    await maybe_cancel_reclaimed(pool, reclaimed_rows)
    return h_ins2.one().migration_record_id


def _running_record_insert(
    plan: MigrationPlan,
    *,
    eff_schema: str,
    mode: MigrationModeEnum,
    parent_version: str | None,
    opts: LeaseOptions,
    owner: str,
    now: datetime,
) -> Returning[MigrationRecord]:
    return (
        insert(MigrationRecord)
        .values(
            target_schema=eff_schema,
            version=plan.version,
            parent_version=parent_version,
            title=plan.title,
            migration_mode_type_id=int(mode),
            migration_status_type_id=int(MigrationStatusEnum.RUNNING),
            checksum=plan.checksum,
            managed_schemas=list(opts.managed_schemas) if opts.managed_schemas else None,
            managed_roles=list(opts.managed_roles) if opts.managed_roles is not None else None,
            before_snapshot_hash=plan.before_snapshot_hash,
            after_snapshot_hash=plan.after_snapshot_hash,
            locked_by=owner,
            lease_expires_at=now + timedelta(seconds=opts.lease_seconds),
            backend_pid=func("pg_backend_pid", returns=int),
        )
        .returning(MigrationRecord)
    )


async def acquire_running(
    pool: Pool,
    plan: MigrationPlan,
    *,
    mode: MigrationModeEnum,
    target_schema: str | None = None,
    parent_version: str | None = None,
    start_detail: str | None = None,
    verify_parent: bool = False,
    lease: LeaseOptions | None = None,
) -> int:
    """Reclaim expired leases, insert `RUNNING` record + `START` event, return record ID."""
    await ensure_pgdorm_schema(pool)
    opts = lease or LeaseOptions()
    eff_schema = target_schema or plan.schema
    owner = opts.locked_by or default_runner_id()
    now = datetime.now(UTC)
    ins_stmt = _running_record_insert(
        plan,
        eff_schema=eff_schema,
        mode=mode,
        parent_version=parent_version,
        opts=opts,
        owner=owner,
        now=now,
    )
    reclaim_stmt = _reclaim_expired_stmt(eff_schema, now)
    lock_key = f"pgdorm:lease:{eff_schema}"
    attempt = 0
    while True:
        try:
            if verify_parent:
                return await _acquire_with_parent_check(
                    pool,
                    eff_schema=eff_schema,
                    lock_key=lock_key,
                    reclaim_stmt=reclaim_stmt,
                    ins_stmt=ins_stmt,
                    parent_version=parent_version,
                    start_detail=start_detail,
                )
            return await _acquire_fast_1rtt(
                pool,
                eff_schema=eff_schema,
                reclaim_stmt=reclaim_stmt,
                ins_stmt=ins_stmt,
                start_detail=start_detail,
            )
        except Exception as exc:
            if attempt == 0 and _is_missing_or_outdated_ledger_error(exc):
                attempt += 1
                _BOOTSTRAPPED_POOLS.discard(_pool_token(pool))
                await ensure_pgdorm_schema(pool)
                continue
            raise
