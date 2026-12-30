"""Self-hosted `_pgdm` migration ledger bootstrap and lease acquisition."""

import os
import socket
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Protocol, Self, runtime_checkable
from uuid import NAMESPACE_URL, UUID, uuid5

from pgdorm.migrate._catalog import (
    PGDORM_SCHEMA,
    HasEngineProto,
    HistoryDivergenceError,
    MigrationLockError,
    MigrationPlan,
    PgStatActivity,
    SchemaSnapshot,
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
from pgdorm.model import Expr, Int4, TypeTable, cast, func, lit
from pgdorm.query import (
    CompiledQuery,
    Insert,
    Returning,
    Select,
    insert,
    select,
    select_expr,
    subquery,
    update,
)
from pgdorm.query._internal import CompiledDdl, compile_type_table_seed
from pgdorm.runtime import Pool, PostgresError, ReadPool, sqlstate_of

_LEDGER_LAYOUT_VERSION = 8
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


def _pg_now() -> Expr[datetime]:
    return func("now", returns=datetime)


def _pg_lease_deadline(lease_seconds: float) -> Expr[datetime]:
    return _pg_now() + lit(timedelta(seconds=lease_seconds))


def _pg_backend_start_expr() -> Expr[datetime | None]:
    return subquery(
        select(PgStatActivity)
        .columns(PgStatActivity.backend_start)
        .where(PgStatActivity.pid == func("pg_backend_pid", returns=int))
    )


def lease_app_name(rec_id: int) -> str:
    """Deterministic `application_name` tag bound to migration record `rec_id`."""
    return f"pgdorm:mig:{rec_id}"


def _ddl_query(sql: str, params: tuple[object, ...] = ()) -> CompiledQuery:
    return CompiledQuery(sql=sql, params=params, op_tag="ddl", cacheable=False)


async def maybe_cancel_reclaimed(pool: Pool, rows: Sequence[Sequence[object]]) -> None:
    """Cancel backends matching exact `(pid, backend_start, application_name)`, never self."""
    targets = tuple(
        dict.fromkeys(
            (r[0], r[1], r[2])
            for r in rows
            if len(r) >= 3
            and isinstance(r[0], int)
            and isinstance(r[1], int)
            and isinstance(r[2], datetime)
        )
    )
    if not targets:
        return
    async with pool.pipeline() as pipe:
        for rec_id, pid, b_start in targets:
            pipe.add(
                select(PgStatActivity)
                .columns(func("pg_cancel_backend", PgStatActivity.pid))
                .where(
                    PgStatActivity.pid == pid,
                    PgStatActivity.pid != func("pg_backend_pid", returns=int),
                    PgStatActivity.backend_start == b_start,
                    PgStatActivity.application_name == lease_app_name(rec_id),
                )
                .allow_unprobeable(
                    reason="cancel verified stale migration backend via pg_stat_activity"
                )
            )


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
    return [
        _ddl_query(
            CompiledDdl.add_column(
                PGDORM_SCHEMA,
                tbl_snap.name,
                f"{c.name} {c.pg_type}" + (f" DEFAULT {c.default_sql}" if c.default_sql else ""),
                if_not_exists=True,
            ).sql
        )
        for tbl_snap in snap.tables.values()
        for c in tbl_snap.columns
        if c.nullable and not c.primary_key
    ]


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
    ddl_queries = [_ddl_query(CompiledDdl.create_schema(PGDORM_SCHEMA, if_not_exists=True).sql)]
    seed_queries: list[CompiledQuery] = []
    for tbl in PGDORM_LEDGER_TABLES:
        ddl_queries.extend(
            _ddl_query(ddl.sql)
            for ddl in CompiledDdl.create_table_from_ir(tbl._to_ir_spec(), if_not_exists=True)
        )
        if isinstance(tbl, type) and issubclass(tbl, TypeTable):
            seed_queries.append(_ddl_query(*compile_type_table_seed(tbl)))
    if schema_exists:
        ddl_queries.extend(_build_ledger_upgrade_column_ddls())
    layout = LedgerLayout(
        ledger_layout_id=1, layout_version=_LEDGER_LAYOUT_VERSION, fingerprint=expected_fp
    )
    layout_stmt = (
        insert(LedgerLayout)
        .values(layout)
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
        for q in (*ddl_queries, *seed_queries):
            pipe._enqueue(None, q, with_handle=False)
        pipe.add(layout_stmt)
    _BOOTSTRAPPED_POOLS.add(tok)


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


async def _run_with_ledger_retry[T](pool: Pool, fn: Callable[[], Awaitable[T]]) -> T:
    await ensure_pgdorm_schema(pool)
    attempt = 0
    while True:
        try:
            return await fn()
        except Exception as exc:
            if attempt == 0 and _is_missing_or_outdated_ledger_error(exc):
                attempt += 1
                _BOOTSTRAPPED_POOLS.discard(_pool_token(pool))
                await ensure_pgdorm_schema(pool)
                continue
            raise


async def check_no_active_running(
    pool: Pool, target_schema: str, *, fetch_latest: bool = False
) -> MigrationRecord | None:
    """Reclaim expired leases, reject active runners, and optionally return latest applied."""

    async def _run() -> tuple[list[Sequence[object]], list[MigrationRecord]]:
        async with pool.pipeline() as pipe:
            h_reclaimed = pipe.add(MigrationLease.reclaim_stmt(target_schema))
            h_latest = pipe.add(latest_by_status_query(target_schema))
        return list(h_reclaimed.all()), list(h_latest.all())

    reclaimed_rows, latest_rows = await _run_with_ledger_retry(pool, _run)
    await maybe_cancel_reclaimed(pool, reclaimed_rows)
    active, applied, _ = unpack_latest_by_status(latest_rows)
    _raise_if_active_running(active, target_schema)
    return applied if fetch_latest else None


async def _acquire_fast_1rtt(
    pool: Pool,
    *,
    eff_schema: str,
    reclaim_stmt: Returning[tuple[int, int | None, datetime | None]],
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
    reclaim_stmt: Returning[tuple[int, int | None, datetime | None]],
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
            h_latest = pipe.add(latest_by_status_query(eff_schema))
        reclaimed_rows = h_reclaimed.all()
        active, latest_applied_rec, _ = unpack_latest_by_status(h_latest.all())
        _raise_if_active_running(active, eff_schema)
        actual_ver = latest_applied_rec.version if latest_applied_rec is not None else None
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
            lease_expires_at=_pg_lease_deadline(opts.lease_seconds),
            backend_pid=func("pg_backend_pid", returns=int),
            backend_start=_pg_backend_start_expr(),
        )
        .returning(MigrationRecord)
    )


async def complete_migration(
    pool: Pool,
    migration_record_id: int,
    *,
    after_snapshot_hash: str | None = None,
    snapshot: SchemaSnapshot | None = None,
    duration_ms: int | None = None,
    detail: str | None = None,
    snapshot_verified: bool = True,
    error_detail: str | None = None,
) -> MigrationRecord:
    """Mark a RUNNING migration record `APPLIED` and append an audit event in 1 RTT."""
    eff_hash = (
        after_snapshot_hash
        if after_snapshot_hash is not None
        else (snapshot.canonical_hash() if snapshot is not None else None)
    )
    ev_type = (
        int(MigrationEventTypeEnum.COMPLETE)
        if snapshot_verified
        else int(MigrationEventTypeEnum.DRIFT)
    )
    ev_detail = detail if detail is not None else error_detail
    upd = (
        update(MigrationRecord)
        .set(
            migration_status_type_id=int(MigrationStatusEnum.APPLIED),
            finished_at=_pg_now(),
            locked_by=None,
            lease_expires_at=None,
            duration_ms=duration_ms,
            snapshot_verified=snapshot_verified,
            error_detail=error_detail,
            **({"after_snapshot_hash": eff_hash} if eff_hash is not None else {}),
        )
        .where(
            MigrationRecord.migration_record_id == migration_record_id,
            MigrationRecord.migration_status_type_id == MigrationStatusType.RUNNING,
        )
        .returning(MigrationRecord)
    )
    ev_ins = insert(MigrationEventRecord).from_select(
        select(MigrationRecord)
        .columns(
            MigrationRecord.migration_record_id,
            cast(lit(ev_type), Int4),
            cast(lit(duration_ms), Int4),
            cast(lit(ev_detail), "text", returns=str),
        )
        .where(
            MigrationRecord.migration_record_id == migration_record_id,
            MigrationRecord.finished_at == _pg_now(),
        ),
        (
            MigrationEventRecord.migration_record_id,
            MigrationEventRecord.migration_event_type_id,
            MigrationEventRecord.duration_ms,
            MigrationEventRecord.detail,
        ),
    )
    async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_rec = pipe.add(upd)
        pipe.add(ev_ins)
    rec = h_rec.one_or_none()
    if rec is None:
        raise MigrationLockError(
            f"Cannot complete migration record {migration_record_id}: lease no longer RUNNING"
        )
    return rec


async def accept_migration_schema(
    pool: Pool,
    migration_record_id: int,
    *,
    detail: str,
) -> MigrationRecord:
    """Mark an unverified `APPLIED` migration record as verified after operator acceptance."""
    upd = (
        update(MigrationRecord)
        .set(snapshot_verified=True, error_detail=None)
        .where(
            MigrationRecord.migration_record_id == migration_record_id,
            MigrationRecord.migration_status_type_id == MigrationStatusType.APPLIED,
        )
        .returning(MigrationRecord)
    )
    ev_ins = insert(MigrationEventRecord).values(
        migration_record_id=migration_record_id,
        migration_event_type_id=int(MigrationEventTypeEnum.DRIFT),
        detail=detail,
    )
    async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_rec = pipe.add(upd)
        pipe.add(ev_ins)
    rec = h_rec.one_or_none()
    if rec is None:
        raise MigrationLockError(
            f"Cannot accept schema for migration record {migration_record_id}: record not APPLIED"
        )
    return rec


async def fail_migration(
    pool: Pool,
    migration_record_id: int,
    *,
    error_detail: str,
    duration_ms: int | None = None,
) -> MigrationRecord | None:
    """Mark a migration record `FAILED` with diagnostic details and release its lease."""
    return await pool.one_or_none(
        update(MigrationRecord)
        .set(
            migration_status_type_id=int(MigrationStatusEnum.FAILED),
            finished_at=_pg_now(),
            locked_by=None,
            lease_expires_at=None,
            duration_ms=duration_ms,
            error_detail=error_detail,
        )
        .where(MigrationRecord.migration_record_id == migration_record_id)
        .returning(MigrationRecord)
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationLease:
    """Single source of truth for acquiring, renewing, fencing, releasing, and reclaiming leases."""

    rec_id: int
    target_schema: str
    owner: str
    lease_seconds: int = 300

    @property
    def app_name(self) -> str:
        return lease_app_name(self.rec_id)

    @staticmethod
    def reclaim_stmt(
        target_schema: str,
    ) -> Returning[tuple[int, int | None, datetime | None]]:
        return (
            update(MigrationRecord)
            .set(
                migration_status_type_id=int(MigrationStatusEnum.FAILED),
                finished_at=_pg_now(),
                locked_by=None,
                lease_expires_at=None,
                error_detail=_RECLAIM_DETAIL,
            )
            .where(
                MigrationRecord.target_schema == target_schema,
                MigrationRecord.migration_status_type_id == MigrationStatusType.RUNNING,
                MigrationRecord.lease_expires_at < _pg_now(),
            )
            .returning(
                MigrationRecord.migration_record_id,
                MigrationRecord.backend_pid,
                MigrationRecord.backend_start,
            )
        )

    @staticmethod
    async def reclaim(pool: Pool, target_schema: str) -> int:
        rows = await pool.all(MigrationLease.reclaim_stmt(target_schema))
        await maybe_cancel_reclaimed(pool, rows)
        return len(rows)

    @classmethod
    async def acquire(
        cls,
        pool: Pool,
        plan: MigrationPlan,
        *,
        mode: MigrationModeEnum,
        parent_version: str | None = None,
        lease: LeaseOptions | None = None,
    ) -> Self:
        opts = lease or LeaseOptions()
        owner = opts.locked_by or default_runner_id()
        rec_id = await acquire_running(
            pool,
            plan,
            mode=mode,
            parent_version=parent_version,
            lease=replace(opts, locked_by=owner),
        )
        return cls(
            rec_id=rec_id, target_schema=plan.schema, owner=owner, lease_seconds=opts.lease_seconds
        )

    def _fenced_update(self, **fields: object) -> Returning[tuple[int]]:
        return (
            update(MigrationRecord)
            .set(**fields)
            .where(
                MigrationRecord.migration_record_id == self.rec_id,
                MigrationRecord.migration_status_type_id == MigrationStatusType.RUNNING,
                MigrationRecord.locked_by == self.owner,
            )
            .returning(MigrationRecord.migration_record_id)
        )

    def renew_stmt(self) -> Returning[tuple[int]]:
        """Build the single fenced PostgreSQL-clock lease renewal UPDATE."""
        return self._fenced_update(lease_expires_at=_pg_lease_deadline(self.lease_seconds))

    async def renew(self, pool: Pool) -> bool:
        return (await pool.one_or_none(self.renew_stmt())) is not None

    async def attach_backend(
        self, pool: Pool, backend_pid: int, backend_start: datetime | None
    ) -> bool:
        stmt = self._fenced_update(backend_pid=backend_pid, backend_start=backend_start)
        return (await pool.one_or_none(stmt)) is not None

    async def is_alive(self, pool: ReadPool) -> bool:
        row = await pool.one_or_none(
            select(MigrationRecord)
            .columns(MigrationRecord.migration_status_type_id, MigrationRecord.locked_by)
            .where(MigrationRecord.migration_record_id == self.rec_id)
        )
        return (
            row is not None
            and int(row[0]) == int(MigrationStatusEnum.RUNNING)
            and row[1] == self.owner
        )

    async def release(
        self,
        pool: Pool,
        *,
        after_snapshot_hash: str | None = None,
        error_detail: str | None = None,
        duration_ms: int | None = None,
        detail: str | None = None,
        snapshot_verified: bool = True,
    ) -> MigrationRecord | None:
        if error_detail is not None and snapshot_verified:
            return await fail_migration(
                pool, self.rec_id, error_detail=error_detail, duration_ms=duration_ms
            )
        return await complete_migration(
            pool,
            self.rec_id,
            after_snapshot_hash=after_snapshot_hash,
            duration_ms=duration_ms,
            detail=detail,
            snapshot_verified=snapshot_verified,
            error_detail=error_detail,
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
    opts = lease or LeaseOptions()
    eff_schema = target_schema or plan.schema
    owner = opts.locked_by or default_runner_id()
    ins_stmt = _running_record_insert(
        plan,
        eff_schema=eff_schema,
        mode=mode,
        parent_version=parent_version,
        opts=opts,
        owner=owner,
    )
    reclaim_stmt = MigrationLease.reclaim_stmt(eff_schema)
    fn: Callable[[], Awaitable[int]] = (
        (
            lambda: _acquire_with_parent_check(
                pool,
                eff_schema=eff_schema,
                lock_key=f"pgdorm:lease:{eff_schema}",
                reclaim_stmt=reclaim_stmt,
                ins_stmt=ins_stmt,
                parent_version=parent_version,
                start_detail=start_detail,
            )
        )
        if verify_parent
        else (
            lambda: _acquire_fast_1rtt(
                pool,
                eff_schema=eff_schema,
                reclaim_stmt=reclaim_stmt,
                ins_stmt=ins_stmt,
                start_detail=start_detail,
            )
        )
    )
    return await _run_with_ledger_retry(pool, fn)
