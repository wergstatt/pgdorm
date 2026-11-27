import asyncio
import time
from collections.abc import Sequence
from datetime import UTC, datetime

from pgdorm._pgdorm import PostgresError
from pgdorm.migrate._diff import detect_drift, diff_snapshots
from pgdorm.migrate._introspect import introspect_schema, snapshot_from_tables
from pgdorm.migrate._ledger import MigrationLedger
from pgdorm.migrate._models import (
    LEDGER_TABLE_NAMES,
    ChecksumMismatchError,
    DriftError,
    DriftReport,
    EventSummary,
    HazardLevel,
    HistoryDivergenceError,
    MigrationEventTypeEnum,
    MigrationLockError,
    MigrationModeEnum,
    MigrationPlan,
    MigrationStatusEnum,
    MigrationStep,
    MigrationSummary,
    SchemaSnapshot,
    StepSummary,
    UnsafeMigrationError,
)
from pgdorm.migrate._ops import Migration, MigrationOp, compute_checksum
from pgdorm.migrate._planner import compile_plan, render_python_migration
from pgdorm.runtime import Pool
from pgdorm.schema import Table

_LOCK_NOT_AVAILABLE_SQLSTATE = "55P03"


def _normalize_migration(
    item: type[Migration] | Migration,
) -> tuple[str, str, tuple[MigrationOp, ...]]:
    version = item.version
    name = item.name or (item.__name__ if isinstance(item, type) else type(item).__name__)
    ops = tuple(item.ops)
    if not version:
        raise ValueError(f"Migration {name!r} must declare a non-empty `version`")
    return version, name, ops


def _group_steps(
    steps: tuple[MigrationStep, ...],
) -> list[tuple[bool, list[tuple[int, MigrationStep]]]]:
    """Batch contiguous tx steps while respecting `separate_tx` and `transactional=False`."""
    groups: list[tuple[bool, list[tuple[int, MigrationStep]]]] = []
    cur_tx: list[tuple[int, MigrationStep]] = []

    def _flush() -> None:
        nonlocal cur_tx
        if cur_tx:
            groups.append((True, cur_tx))
            cur_tx = []

    for idx, step in enumerate(steps):
        if not step.transactional:
            _flush()
            groups.append((False, [(idx, step)]))
        elif step.separate_tx:
            _flush()
            groups.append((True, [(idx, step)]))
        else:
            cur_tx.append((idx, step))
    _flush()
    return groups


class Migrator:
    """PostgreSQL 18+ pure-Python, DB-encoded migration engine (accepts write `Pool` only)."""

    __slots__ = (
        "_ledger",
        "_pool",
        "_tables",
        "_type_table_specs",
        "ledger_schema",
        "lock_retries",
        "lock_retry_delay",
        "lock_timeout",
        "online",
        "schema",
        "statement_timeout",
    )

    def __init__(
        self,
        pool: Pool,
        *,
        tables: Sequence[type[Table]] = (),
        schema: str | None = None,
        ledger_schema: str | None = None,
        online: bool = True,
        lock_timeout: str = "2s",
        statement_timeout: str = "30s",
        lock_retries: int = 3,
        lock_retry_delay: float = 0.2,
    ) -> None:
        if not isinstance(pool, Pool):
            raise TypeError("Migrator requires a read-write `pgdorm.Pool`, not `ReadPool`")
        self._pool = pool
        self._tables = tuple(tables)
        self.schema = schema or pool._search_path or "public"
        # Default to target schema when isolated via search_path (e.g. tests), else `pgdorm_meta`.
        self.ledger_schema = (
            ledger_schema
            if ledger_schema is not None
            else (pool._search_path if pool._search_path else "pgdorm_meta")
        )
        self.online = online
        self.lock_timeout = lock_timeout
        self.statement_timeout = statement_timeout
        self.lock_retries = lock_retries
        self.lock_retry_delay = lock_retry_delay
        self._type_table_specs = tuple(
            (t.__pg_table__, f"{t.__pg_table__}_id")
            for t in self._tables
            if t.__pg_is_type_table__ and not t.__pg_abstract__
        )
        self._ledger = MigrationLedger(
            pool,
            target_schema=self.schema,
            ledger_schema=self.ledger_schema,
        )

    def desired_snapshot(self) -> SchemaSnapshot:
        return snapshot_from_tables(*self._tables, schema=self.schema)

    async def introspect(self) -> SchemaSnapshot:
        ignore = LEDGER_TABLE_NAMES if self.ledger_schema == self.schema else frozenset()
        return await introspect_schema(
            self._pool,
            self.schema,
            ignore_tables=ignore,
            type_tables=self._type_table_specs,
        )

    async def drift(self) -> DriftReport:
        live = await self.introspect()
        latest = await self._ledger.latest_applied()
        if latest is None:
            return DriftReport(
                schema=self.schema,
                items=(),
                invalid_indexes=live.invalid_indexes,
                unvalidated_constraints=live.unvalidated_constraints,
            )
        _, recorded = latest
        return detect_drift(recorded, live)

    async def plan(
        self,
        *,
        name: str = "sync",
        version: str | None = None,
    ) -> MigrationPlan:
        live = await self.introspect()
        desired = self.desired_snapshot()
        ops = diff_snapshots(live, desired)
        ver = version or datetime.now(UTC).strftime("%Y%m%d%H%M%S%f")
        return compile_plan(
            ops,
            schema=self.schema,
            version=ver,
            name=name,
            online=self.online,
            target_snapshot=desired,
        )

    def render_python(self, plan: MigrationPlan, *, class_name: str | None = None) -> str:
        return render_python_migration(plan, class_name=class_name)

    def _enforce_hazards(
        self,
        plan: MigrationPlan,
        *,
        allow_destructive: bool,
        allow_breaking: bool,
    ) -> None:
        blocked = tuple(
            h
            for h in plan.hazards
            if (h.level is HazardLevel.DESTRUCTIVE and not allow_destructive)
            or (h.level is HazardLevel.BREAKING and not allow_breaking)
        )
        if blocked:
            lines = [f"Migration {plan.version!r} ({plan.name}) blocked by safety hazards:"]
            for h in blocked:
                hint = f" ({h.suggestion})" if h.suggestion else ""
                lines.append(f"  - [{h.level.value.upper()}] {h.code}: {h.message}{hint}")
            raise UnsafeMigrationError("\n".join(lines), hazards=blocked)

    async def _run_tx_group(
        self,
        migration_id: int,
        group: list[tuple[int, MigrationStep]],
    ) -> None:
        needs_retry = any(step.retry_on_lock_timeout for _, step in group)
        attempts = max(1, self.lock_retries) if needs_retry else 1
        advisory_key = self.schema.replace("'", "")

        for attempt in range(1, attempts + 1):
            t0 = time.monotonic()
            try:
                async with self._pool.transaction(
                    local_settings={
                        "lock_timeout": self.lock_timeout,
                        "statement_timeout": self.statement_timeout,
                    }
                ) as tx:
                    await tx.execute_raw(
                        f"SELECT pg_advisory_xact_lock(hashtext('pgdorm_ddl:{advisory_key}'))"
                    )
                    for _, step in group:
                        if step.python_fn is not None:
                            await step.python_fn(tx)
                        elif step.sql is not None:
                            await tx.execute_raw(step.sql)
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                for idx, step in group:
                    await self._ledger.record_step(
                        migration_id=migration_id,
                        step_index=idx,
                        op_kind=step.op_kind,
                        target_table=step.target_table,
                        sql_text=step.sql,
                        lock_mode=step.lock_mode.value,
                        hazard_level=step.hazard_level.value,
                        transactional=True,
                        status=MigrationStatusEnum.APPLIED,
                        duration_ms=elapsed_ms,
                    )
                    await self._ledger.record_event(
                        migration_id=migration_id,
                        event_type=MigrationEventTypeEnum.STEP_OK,
                        step_index=idx,
                        duration_ms=elapsed_ms,
                        detail=step.description,
                    )
                return
            except PostgresError as exc:
                if exc.sqlstate == _LOCK_NOT_AVAILABLE_SQLSTATE:
                    if attempt < attempts:
                        await asyncio.sleep(self.lock_retry_delay * attempt)
                        continue
                    failed_idx, failed_step = group[0]
                    elapsed_ms = int((time.monotonic() - t0) * 1000)
                    await self._record_step_failure(
                        migration_id, failed_idx, failed_step, elapsed_ms, str(exc)
                    )
                    raise MigrationLockError(
                        f"Lock timeout ({self.lock_timeout}) exceeded after {attempts} attempt(s) "
                        f"running {failed_step.description!r}: {exc}"
                    ) from exc
                failed_idx, failed_step = group[0]
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                await self._record_step_failure(
                    migration_id, failed_idx, failed_step, elapsed_ms, str(exc)
                )
                raise
            except BaseException as exc:
                failed_idx, failed_step = group[0]
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                await self._record_step_failure(
                    migration_id, failed_idx, failed_step, elapsed_ms, str(exc)
                )
                raise

    async def _run_non_tx_step(
        self,
        migration_id: int,
        idx: int,
        step: MigrationStep,
    ) -> None:
        t0 = time.monotonic()
        try:
            assert step.sql is not None
            await self._pool.execute_raw(step.sql)
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            await self._ledger.record_step(
                migration_id=migration_id,
                step_index=idx,
                op_kind=step.op_kind,
                target_table=step.target_table,
                sql_text=step.sql,
                lock_mode=step.lock_mode.value,
                hazard_level=step.hazard_level.value,
                transactional=False,
                status=MigrationStatusEnum.APPLIED,
                duration_ms=elapsed_ms,
            )
            await self._ledger.record_event(
                migration_id=migration_id,
                event_type=MigrationEventTypeEnum.STEP_OK,
                step_index=idx,
                duration_ms=elapsed_ms,
                detail=step.description,
            )
        except BaseException as exc:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            await self._record_step_failure(migration_id, idx, step, elapsed_ms, str(exc))
            raise

    async def _record_step_failure(
        self,
        migration_id: int,
        idx: int,
        step: MigrationStep,
        duration_ms: int,
        detail: str,
    ) -> None:
        await self._ledger.record_step(
            migration_id=migration_id,
            step_index=idx,
            op_kind=step.op_kind,
            target_table=step.target_table,
            sql_text=step.sql,
            lock_mode=step.lock_mode.value,
            hazard_level=step.hazard_level.value,
            transactional=step.transactional,
            status=MigrationStatusEnum.FAILED,
            duration_ms=duration_ms,
            error_detail=detail,
        )
        await self._ledger.record_event(
            migration_id=migration_id,
            event_type=MigrationEventTypeEnum.STEP_FAIL,
            step_index=idx,
            duration_ms=duration_ms,
            detail=detail,
        )

    async def _execute_plan(
        self,
        plan: MigrationPlan,
        *,
        mode: MigrationModeEnum,
        parent_version: str | None,
        allow_destructive: bool,
        allow_breaking: bool,
        lease_seconds: int = 300,
    ) -> MigrationSummary:
        self._enforce_hazards(
            plan,
            allow_destructive=allow_destructive,
            allow_breaking=allow_breaking,
        )
        started = time.monotonic()
        migration_id = await self._ledger.acquire_running(
            plan=plan,
            mode=mode,
            parent_version=parent_version,
            lease_seconds=lease_seconds,
        )
        await self._ledger.record_event(
            migration_id=migration_id,
            event_type=MigrationEventTypeEnum.START,
            detail=f"Starting {mode.name.lower()} migration {plan.version} ({plan.name})",
        )
        try:
            for is_tx, group in _group_steps(plan.steps):
                if is_tx:
                    await self._run_tx_group(migration_id, group)
                else:
                    idx, step = group[0]
                    await self._run_non_tx_step(migration_id, idx, step)
            live_after = await self.introspect()
            total_ms = int((time.monotonic() - started) * 1000)
            summary = await self._ledger.complete(
                migration_id=migration_id,
                snapshot=live_after,
                duration_ms=total_ms,
            )
            await self._ledger.record_event(
                migration_id=migration_id,
                event_type=MigrationEventTypeEnum.COMPLETE,
                duration_ms=total_ms,
                detail=f"Completed {len(plan.steps)} step(s)",
            )
            return summary
        except BaseException as exc:
            total_ms = int((time.monotonic() - started) * 1000)
            await self._ledger.fail(
                migration_id=migration_id,
                duration_ms=total_ms,
                error_detail=str(exc),
            )
            raise

    async def sync(
        self,
        *,
        name: str = "sync",
        version: str | None = None,
        allow_destructive: bool = False,
        allow_breaking: bool = False,
        allow_drift: bool = False,
        lease_seconds: int = 300,
    ) -> MigrationSummary | None:
        """Mode A: zero-file declarative sync encoding ops, steps, events & snapshot in PG."""
        if not allow_drift:
            report = await self.drift()
            # Invalid concurrent indexes / unvalidated constraints are repairable by sync itself.
            if report.items:
                raise DriftError(
                    f"Out-of-band schema drift detected in {self.schema!r} "
                    f"({len(report.items)} difference(s)); inspect migrator.drift() or pass "
                    "allow_drift=True.",
                    report=report,
                )
        plan = await self.plan(name=name, version=version)
        if plan.is_empty:
            return None
        latest = await self._ledger.latest_applied()
        parent_version = latest[0].version if latest is not None else None
        return await self._execute_plan(
            plan,
            mode=MigrationModeEnum.SYNC,
            parent_version=parent_version,
            allow_destructive=allow_destructive,
            allow_breaking=allow_breaking,
            lease_seconds=lease_seconds,
        )

    async def upgrade(
        self,
        migrations: Sequence[type[Migration] | Migration],
        *,
        allow_destructive: bool = False,
        allow_breaking: bool = False,
        verify_checksums: bool = True,
        lease_seconds: int = 300,
    ) -> list[MigrationSummary]:
        """Mode B: apply ordered code-defined `pg.Migration`s with checksum & baseline checks."""
        applied = await self._ledger.list_applied()
        applied_versioned = [rec for rec in applied if rec.mode is MigrationModeEnum.VERSIONED]
        baseline_rec = next(
            (rec for rec in reversed(applied) if rec.mode is MigrationModeEnum.BASELINE),
            None,
        )

        normalized = [_normalize_migration(m) for m in migrations]
        local_by_version = {ver: (ver, nm, ops) for ver, nm, ops in normalized}

        # Verify checksums and ordering of previously applied versioned migrations.
        for rec in applied_versioned:
            if rec.version not in local_by_version:
                raise HistoryDivergenceError(
                    f"Applied migration {rec.version!r} ({rec.name}) is missing from local "
                    "migrations list."
                )
            ver, nm, ops = local_by_version[rec.version]
            expected_sum = compute_checksum(ver, nm, ops)
            if verify_checksums and expected_sum != rec.checksum:
                raise ChecksumMismatchError(
                    f"Checksum mismatch for already-applied migration {ver!r} ({nm}): "
                    f"DB has {rec.checksum[:12]}..., local has {expected_sum[:12]}..."
                )

        # Skip migrations up through the baseline version (if present) or already applied.
        applied_versions = {rec.version for rec in applied}
        start_idx = 0
        if baseline_rec is not None:
            for idx, (ver, _, _) in enumerate(normalized):
                if ver <= baseline_rec.version:
                    start_idx = idx + 1

        pending = [
            (ver, nm, ops) for ver, nm, ops in normalized[start_idx:] if ver not in applied_versions
        ]

        results: list[MigrationSummary] = []
        latest = await self._ledger.latest_applied()
        parent_version = latest[0].version if latest is not None else None
        for ver, nm, ops in pending:
            plan = compile_plan(
                ops,
                schema=self.schema,
                version=ver,
                name=nm,
                online=self.online,
            )
            summary = await self._execute_plan(
                plan,
                mode=MigrationModeEnum.VERSIONED,
                parent_version=parent_version,
                allow_destructive=allow_destructive,
                allow_breaking=allow_breaking,
                lease_seconds=lease_seconds,
            )
            results.append(summary)
            parent_version = summary.version
        return results

    async def baseline(
        self,
        *,
        version: str = "0000_baseline",
        name: str = "baseline",
    ) -> MigrationSummary:
        """Adopt an existing schema (e.g. from `create_all()`) into the DB migration ledger."""
        existing = await self._ledger.list_applied()
        if existing:
            raise HistoryDivergenceError(
                f"Cannot baseline schema {self.schema!r}: already has {len(existing)} applied "
                "migration(s)."
            )
        live = await self.introspect()
        checksum = compute_checksum(version, name, ())
        return await self._ledger.record_baseline(
            version=version,
            name=name,
            checksum=checksum,
            snapshot=live,
        )

    async def history(self) -> list[MigrationSummary]:
        return await self._ledger.list_history()

    async def steps(self, *, migration_id: int | None = None) -> list[StepSummary]:
        return await self._ledger.list_steps(migration_id=migration_id)

    async def events(self, *, migration_id: int | None = None) -> list[EventSummary]:
        return await self._ledger.list_events(migration_id=migration_id)
