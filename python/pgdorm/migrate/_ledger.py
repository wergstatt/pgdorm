import os
import socket
from datetime import UTC, datetime, timedelta
from typing import Any

from pgdorm._pgdorm import UniqueViolationError
from pgdorm.migrate._models import (
    EventSummary,
    MigrationEventTypeEnum,
    MigrationLockError,
    MigrationModeEnum,
    MigrationPlan,
    MigrationStatusEnum,
    MigrationSummary,
    SchemaSnapshot,
    StepSummary,
    qualify_table,
    quote_ident,
)
from pgdorm.migrate._ops import op_to_dict
from pgdorm.migrate._schema import LedgerModels, get_ledger_models
from pgdorm.query import insert, select, update
from pgdorm.runtime import Pool


def _runner_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


class MigrationLedger:
    """PostgreSQL-backed normalized migration ledger dogfooding `pgdorm` models."""

    __slots__ = ("_ensured", "_models", "_pool", "ledger_schema", "target_schema")

    def __init__(self, pool: Pool, *, target_schema: str, ledger_schema: str) -> None:
        self._pool = pool
        self.target_schema = target_schema
        self.ledger_schema = ledger_schema
        self._models: LedgerModels = get_ledger_models(ledger_schema)
        self._ensured = False

    async def ensure(self) -> None:
        if self._ensured:
            return
        ls = self.ledger_schema
        qmig = qualify_table(ls, "pgdorm_migration")
        # Serialize bootstrap across concurrent workers via transaction-scoped advisory lock.
        async with self._pool.transaction() as tx:
            await tx.execute_raw(
                f"SELECT pg_advisory_xact_lock(hashtext('pgdorm_ledger:{ls.replace(chr(39), '')}'))"
            )
            await tx.execute_raw(f"CREATE SCHEMA IF NOT EXISTS {quote_ident(ls)}")
        await self._pool.create_all(*self._models.all_tables)
        async with self._pool.transaction() as tx:
            await tx.execute_raw(
                f"SELECT pg_advisory_xact_lock(hashtext('pgdorm_ledger:{ls.replace(chr(39), '')}'))"
            )
            await tx.execute_raw(
                f"CREATE UNIQUE INDEX IF NOT EXISTS _pgdorm_mig_one_running "
                f"ON {qmig} (target_schema) "
                f"WHERE pgdorm_migration_status_id = {int(MigrationStatusEnum.RUNNING)}"
            )
            await tx.execute_raw(
                f"CREATE UNIQUE INDEX IF NOT EXISTS _pgdorm_mig_one_root "
                f"ON {qmig} (target_schema) "
                f"WHERE parent_version IS NULL "
                f"AND pgdorm_migration_status_id = {int(MigrationStatusEnum.APPLIED)}"
            )
            await tx.execute_raw(
                f"CREATE UNIQUE INDEX IF NOT EXISTS _pgdorm_mig_linear_parent "
                f"ON {qmig} (target_schema, parent_version) "
                f"WHERE parent_version IS NOT NULL "
                f"AND pgdorm_migration_status_id = {int(MigrationStatusEnum.APPLIED)}"
            )
            await tx.execute_raw(
                f"CREATE UNIQUE INDEX IF NOT EXISTS _pgdorm_mig_unique_applied "
                f"ON {qmig} (target_schema, version) "
                f"WHERE pgdorm_migration_status_id = {int(MigrationStatusEnum.APPLIED)}"
            )
        self._ensured = True

    async def _ledger_exists(self) -> bool:
        rows = await self._pool.query_raw(
            "SELECT EXISTS ("
            "SELECT 1 FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            f"WHERE n.nspname = '{self.ledger_schema.replace(chr(39), chr(39) * 2)}' "
            "AND c.relname = 'pgdorm_migration')"
        )
        return bool(rows and rows[0][0])

    async def latest_applied(self) -> tuple[MigrationSummary, SchemaSnapshot] | None:
        if not self._ensured and not await self._ledger_exists():
            return None
        m = self._models.migration
        row = await self._pool.one_or_none(
            select(m)
            .where(
                (m.target_schema == self.target_schema)
                & (m.pgdorm_migration_status_id == MigrationStatusEnum.APPLIED)
            )
            .order_by(m.pgdorm_migration_id.desc())
            .limit(1)
        )
        if row is None:
            return None
        return _to_migration_summary(row), SchemaSnapshot.from_dict(row.schema_snapshot)

    async def list_applied(self) -> list[MigrationSummary]:
        if not self._ensured and not await self._ledger_exists():
            return []
        m = self._models.migration
        rows = await self._pool.all(
            select(m)
            .where(
                (m.target_schema == self.target_schema)
                & (m.pgdorm_migration_status_id == MigrationStatusEnum.APPLIED)
            )
            .order_by(m.pgdorm_migration_id.asc())
        )
        return [_to_migration_summary(r) for r in rows]

    async def list_history(self) -> list[MigrationSummary]:
        if not self._ensured and not await self._ledger_exists():
            return []
        m = self._models.migration
        rows = await self._pool.all(
            select(m)
            .where(m.target_schema == self.target_schema)
            .order_by(m.pgdorm_migration_id.asc())
        )
        return [_to_migration_summary(r) for r in rows]

    async def list_steps(self, *, migration_id: int | None = None) -> list[StepSummary]:
        if not self._ensured and not await self._ledger_exists():
            return []
        s = self._models.step
        m = self._models.migration
        if migration_id is not None:
            rows = await self._pool.all(
                select(s).where(s.pgdorm_migration_id == migration_id).order_by(s.step_index.asc())
            )
        else:
            mids = [r.migration_id for r in await self.list_history()]
            if not mids:
                return []
            _ = m
            rows = await self._pool.all(
                select(s)
                .where(s.pgdorm_migration_id.in_(mids))
                .order_by(s.pgdorm_migration_id.asc(), s.step_index.asc())
            )
        return [_to_step_summary(r) for r in rows]

    async def list_events(self, *, migration_id: int | None = None) -> list[EventSummary]:
        if not self._ensured and not await self._ledger_exists():
            return []
        e = self._models.event
        if migration_id is not None:
            rows = await self._pool.all(
                select(e)
                .where(e.pgdorm_migration_id == migration_id)
                .order_by(e.pgdorm_migration_event_id.asc())
            )
        else:
            mids = [r.migration_id for r in await self.list_history()]
            if not mids:
                return []
            rows = await self._pool.all(
                select(e)
                .where(e.pgdorm_migration_id.in_(mids))
                .order_by(e.pgdorm_migration_event_id.asc())
            )
        return [_to_event_summary(r) for r in rows]

    async def acquire_running(
        self,
        *,
        plan: MigrationPlan,
        mode: MigrationModeEnum,
        parent_version: str | None,
        lease_seconds: int = 300,
        steal_expired_lease: bool = True,
    ) -> int:
        await self.ensure()
        m = self._models.migration
        now_utc = datetime.now(UTC)
        expires = now_utc + timedelta(seconds=lease_seconds)

        if steal_expired_lease:
            # Expire any crashed runner whose lease timestamp is in the past.
            await self._pool.execute(
                update(m)
                .set(
                    pgdorm_migration_status_id=MigrationStatusEnum.FAILED,
                    finished_at=now_utc,
                    error_detail="Migration lease expired and was reclaimed",
                )
                .where(
                    (m.target_schema == self.target_schema)
                    & (m.pgdorm_migration_status_id == MigrationStatusEnum.RUNNING)
                    & (m.lease_expires_at < now_utc)
                )
            )

        ops_payload = [op_to_dict(op) for op in plan.ops]
        row = m(
            target_schema=self.target_schema,
            version=plan.version,
            parent_version=parent_version,
            name=plan.name,
            pgdorm_migration_mode_id=mode,
            pgdorm_migration_status_id=MigrationStatusEnum.RUNNING,
            checksum=plan.checksum,
            ops_json=ops_payload,
            schema_snapshot={},
            locked_by=_runner_id(),
            lease_expires_at=expires,
        )
        try:
            inserted = await self._pool.one(insert(m).values(row).returning(m))
        except UniqueViolationError as exc:
            raise MigrationLockError(
                f"Another migration is currently running for schema {self.target_schema!r}"
            ) from exc
        return int(inserted.pgdorm_migration_id)

    async def record_step(
        self,
        *,
        migration_id: int,
        step_index: int,
        op_kind: str,
        target_table: str | None,
        sql_text: str | None,
        lock_mode: str,
        hazard_level: str,
        transactional: bool,
        status: MigrationStatusEnum,
        duration_ms: int,
        error_detail: str | None = None,
    ) -> None:
        s = self._models.step
        await self._pool.execute(
            insert(s).values(
                s(
                    pgdorm_migration_id=migration_id,
                    step_index=step_index,
                    op_kind=op_kind,
                    target_table=target_table,
                    sql_text=sql_text,
                    lock_mode=lock_mode,
                    hazard_level=hazard_level,
                    transactional=transactional,
                    pgdorm_migration_status_id=status,
                    duration_ms=duration_ms,
                    error_detail=error_detail,
                )
            )
        )

    async def record_event(
        self,
        *,
        migration_id: int,
        event_type: MigrationEventTypeEnum,
        step_index: int | None = None,
        duration_ms: int | None = None,
        detail: str | None = None,
    ) -> None:
        e = self._models.event
        await self._pool.execute(
            insert(e).values(
                e(
                    pgdorm_migration_id=migration_id,
                    pgdorm_migration_event_type_id=event_type,
                    step_index=step_index,
                    duration_ms=duration_ms,
                    detail=detail,
                )
            )
        )

    async def complete(
        self,
        *,
        migration_id: int,
        snapshot: SchemaSnapshot,
        duration_ms: int,
    ) -> MigrationSummary:
        m = self._models.migration
        updated = await self._pool.one(
            update(m)
            .set(
                pgdorm_migration_status_id=MigrationStatusEnum.APPLIED,
                schema_snapshot=snapshot.to_dict(),
                finished_at=datetime.now(UTC),
                duration_ms=duration_ms,
                locked_by=None,
                lease_expires_at=None,
            )
            .where(m.pgdorm_migration_id == migration_id)
            .returning(m)
        )
        return _to_migration_summary(updated)

    async def fail(
        self,
        *,
        migration_id: int,
        duration_ms: int,
        error_detail: str,
    ) -> None:
        m = self._models.migration
        await self._pool.execute(
            update(m)
            .set(
                pgdorm_migration_status_id=MigrationStatusEnum.FAILED,
                finished_at=datetime.now(UTC),
                duration_ms=duration_ms,
                locked_by=None,
                lease_expires_at=None,
                error_detail=error_detail,
            )
            .where(m.pgdorm_migration_id == migration_id)
        )

    async def record_baseline(
        self,
        *,
        version: str,
        name: str,
        checksum: str,
        snapshot: SchemaSnapshot,
    ) -> MigrationSummary:
        await self.ensure()
        m = self._models.migration
        now_utc = datetime.now(UTC)
        row = m(
            target_schema=self.target_schema,
            version=version,
            parent_version=None,
            name=name,
            pgdorm_migration_mode_id=MigrationModeEnum.BASELINE,
            pgdorm_migration_status_id=MigrationStatusEnum.APPLIED,
            checksum=checksum,
            ops_json=[],
            schema_snapshot=snapshot.to_dict(),
            finished_at=now_utc,
            duration_ms=0,
        )
        inserted = await self._pool.one(insert(m).values(row).returning(m))
        await self.record_event(
            migration_id=int(inserted.pgdorm_migration_id),
            event_type=MigrationEventTypeEnum.BASELINE,
            detail=f"Baselined schema {self.target_schema!r} at {version!r}",
        )
        return _to_migration_summary(inserted)


def _to_migration_summary(row: Any) -> MigrationSummary:
    return MigrationSummary(
        migration_id=int(row.pgdorm_migration_id),
        target_schema=str(row.target_schema),
        version=str(row.version),
        parent_version=row.parent_version,
        name=str(row.name),
        mode=MigrationModeEnum(row.pgdorm_migration_mode_id),
        status=MigrationStatusEnum(row.pgdorm_migration_status_id),
        checksum=str(row.checksum),
        started_at=row.started_at,
        finished_at=row.finished_at,
        duration_ms=row.duration_ms,
        error_detail=row.error_detail,
    )


def _to_step_summary(row: Any) -> StepSummary:
    return StepSummary(
        migration_step_id=int(row.pgdorm_migration_step_id),
        migration_id=int(row.pgdorm_migration_id),
        step_index=int(row.step_index),
        op_kind=str(row.op_kind),
        target_table=row.target_table,
        sql_text=row.sql_text,
        lock_mode=str(row.lock_mode),
        hazard_level=str(row.hazard_level),
        transactional=bool(row.transactional),
        status=MigrationStatusEnum(row.pgdorm_migration_status_id),
        duration_ms=row.duration_ms,
        error_detail=row.error_detail,
    )


def _to_event_summary(row: Any) -> EventSummary:
    return EventSummary(
        migration_event_id=int(row.pgdorm_migration_event_id),
        migration_id=int(row.pgdorm_migration_id),
        event_type=MigrationEventTypeEnum(row.pgdorm_migration_event_type_id),
        step_index=row.step_index,
        duration_ms=row.duration_ms,
        detail=row.detail,
        created_at=row.created_at,
    )
