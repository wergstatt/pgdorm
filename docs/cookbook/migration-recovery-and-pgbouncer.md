# Production Runbook: Migration Crash Recovery & PgBouncer `DualPool`

**Problem:** In production, deploy pods get OOM-killed mid-migration, `CREATE UNIQUE INDEX CONCURRENTLY` aborts on duplicate data leaving an `INVALID` index behind, and application traffic runs behind PgBouncer in transaction-pooling mode where session-scoped locks and `CONCURRENTLY` DDL require clean pool separation.

This operator runbook covers the three production recovery and deployment procedures verified continuously against live PostgreSQL and PgBouncer:

1. **Stale `RUNNING` lease recovery** in `_pgdm.migration_record`
2. **Interrupted `CREATE [UNIQUE] INDEX CONCURRENTLY` (`INVALID` index) recovery**
3. **End-to-end PgBouncer `DualPool` wiring** (`dual.direct` for `MigrationApp` + `dual.tx` for app traffic)

---

## 1. Recovering from a Stale `RUNNING` Lease Row

Every `MigrationApp.upgrade()` / `sync()` / `upgrade_schema()` run records a durable lease row in `_pgdm.migration_record` (`migration_status_type_id = RUNNING`, `locked_by`, `lease_expires_at`, controlled by `pgdm.LockPolicy(lease_seconds=...)`).

### What happens automatically

- While `lease_expires_at > now()`, any concurrent runner fails fast with `pgdm.MigrationLockError` so two deploy pods can never double-apply the same revision.
- If the active runner crashes (OOM kill, node preemption, network partition), as soon as `lease_expires_at <= now()`, the next `MigrationApp.upgrade()` atomically reclaims the expired row — marking it `FAILED` with `error_detail = "Migration lease expired and was reclaimed"` — and proceeds cleanly.

### Operator inspection & manual intervention

Before intervening manually, confirm the original pod (`locked_by`) is genuinely dead (not still running a long `CREATE INDEX CONCURRENTLY` or backfill). Inspect the ledger with typed ORM queries:

- List recent runs: `await pgdm.migration_history(pool, schema="core")`
- Inspect per-step outcomes for a specific record: `await pgdm.migration_steps(pool, migration_record_id=rec.migration_record_id)`
- Inspect lifecycle events (`START`, `STEP_OK`, `STEP_FAIL`, `COMPLETE`): `await pgdm.migration_events(pool, migration_record_id=rec.migration_record_id)`
- If you have confirmed the pod named in `locked_by` is gone and cannot wait for `lease_expires_at` to elapse, expire `lease_expires_at` on that specific `MigrationRecord` row (do **not** delete ledger rows) and re-run `MigrationApp.upgrade()`.

<!-- dorm:test-code tests/integration/migrations/test_crash_recovery_and_dual_pool.py#test_stale_running_lease_recovery_via_migration_app -->
```python title="tests/integration/migrations/test_crash_recovery_and_dual_pool.py · test_stale_running_lease_recovery_via_migration_app"
async def test_stale_running_lease_recovery_via_migration_app(pg_db: TestDB) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    m_add_col = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="add_region_summary",
        ops=(
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="summary", pg_type="text", nullable=True),
            ),
        ),
    )
    app = pgdm.MigrationApp(pgd.Registry(Region), migrations=(m_add_col,))
    init_rec = await app.sync(pg_db, title="init_region")
    assert init_rec is not None
    assert type(init_rec).__name__ == "MigrationRecord"
    assert repr(init_rec).startswith("MigrationRecord(")

    stale_ver = pgdm.new_migration_version()
    stale_row = await pg_db.one(
        pgd.insert(pgdm.MigrationRecord)
        .values(
            pgdm.MigrationRecord(
                target_schema="core",
                version=stale_ver,
                title="crashed_runner",
                migration_mode_type_id=pgdm.MigrationMode.VERSIONED,
                migration_status_type_id=pgdm.MigrationStatus.RUNNING,
                checksum=UUID(int=7),
                locked_by="crashed-pod:42",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
        .returning(pgdm.MigrationRecord)
    )

    # An unexpired RUNNING lease blocks MigrationApp.upgrade().
    with pytest.raises(pgdm.MigrationLockError):
        await app.upgrade(pg_db)

    # Once the lease expires, MigrationApp.upgrade() atomically marks it FAILED and applies cleanly.
    await pg_db.execute(
        pgd.update(pgdm.MigrationRecord)
        .set(lease_expires_at=datetime.now(UTC) - timedelta(minutes=10))
        .where(pgdm.MigrationRecord.migration_record_id == stale_row.migration_record_id)
    )

    applied = await app.upgrade(pg_db)
    assert len(applied) == 1
    fresh = applied[0]
    assert fresh.version == m_add_col.version
    assert fresh.migration_status_type_id is pgdm.MigrationStatus.APPLIED
    assert fresh.locked_by is None
    assert fresh.lease_expires_at is None

    reclaimed = await pg_db.one(
        pgd.select(pgdm.MigrationRecord).where(
            pgdm.MigrationRecord.migration_record_id == stale_row.migration_record_id
        )
    )
    assert reclaimed.migration_status_type_id is pgdm.MigrationStatus.FAILED
    assert reclaimed.finished_at is not None
    assert reclaimed.error_detail == "Migration lease expired and was reclaimed"

    steps = await pgdm.migration_steps(pg_db, migration_record_id=fresh.migration_record_id)
    events = await pgdm.migration_events(pg_db, migration_record_id=fresh.migration_record_id)
    assert len(steps) == 1
    assert steps[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED
    assert [e.migration_event_type_id for e in events] == [
        pgdm.MigrationEventType.START,
        pgdm.MigrationEventType.STEP_OK,
        pgdm.MigrationEventType.COMPLETE,
    ]

    live_snap = await pgdm.introspect_schema(pg_db, "core")
    assert "summary" in live_snap.tables["region"].column_map()
```
<!-- /dorm:test-code -->

---

## 2. Recovering from an Interrupted `CREATE INDEX CONCURRENTLY` (`INVALID` Index)

When `CREATE [UNIQUE] INDEX CONCURRENTLY` aborts midway (e.g., on duplicate rows or a canceled backend), PostgreSQL leaves a catalog stub with `pg_index.indisvalid = false`. That broken index still incurs write amplification on every `INSERT`/`UPDATE` while serving zero reads, and a naive `CREATE INDEX CONCURRENTLY IF NOT EXISTS` silently skips it.

### Operator recovery procedure

1. **Detect**: Run `pgdorm drift` (`await app.check_drift(pool)`). Any invalid index appears in `drift.invalid_indexes` as `(table, index_name)` and blocks unsafe syncs with `pgdm.DriftError`.
2. **Fix the root cause** (for example, deduplicate colliding rows if a unique index build failed with `pgd.errors.UniqueViolationError`).
3. **Retry `MigrationApp.upgrade()` (Mode B) or `MigrationApp.sync(allow_drift=True)` (Mode A)**:
   - Before executing a concurrent `CreateIndex` / `AddUnique` step, `pgdorm.migrate` queries `pg_index.indisvalid`.
   - If an `INVALID` index with that name exists, `pgdorm.migrate` automatically executes `DROP INDEX CONCURRENTLY` and rebuilds a valid index in place.
   - If the index is already `VALID`, it is left untouched (idempotent no-op).
4. **Verify**: Re-run `await app.check_drift(pool)` and confirm `drift.invalid_indexes == ()` and `drift.in_sync is True`.

<!-- dorm:test-code tests/integration/migrations/test_crash_recovery_and_dual_pool.py#test_interrupted_concurrent_index_invalid_recovery -->
```python title="tests/integration/migrations/test_crash_recovery_and_dual_pool.py · test_interrupted_concurrent_index_invalid_recovery"
async def test_interrupted_concurrent_index_invalid_recovery(pg_db: TestDB) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    idx_name = "ix_region_name_uq"
    m_unique_idx = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="add_unique_region_name",
        ops=(
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(name=idx_name, columns=("name",), unique=True),
            ),
        ),
    )
    app = pgdm.MigrationApp(pgd.Registry(Region), migrations=(m_unique_idx,))
    await app.sync(pg_db, title="init_region")
    await pg_db.execute(
        pgd.insert_many(
            Region,
            [
                Region(code="R1", name="Savanna"),
                Region(code="R2", name="Savanna"),
            ],
        )
    )

    with SqlCoverageRecorder(SqlCoverageConfig(sources=("pgdorm.migrate",))) as cov:
        # Step 1: CREATE UNIQUE INDEX CONCURRENTLY fails on duplicates -> leaves an INVALID index.
        with pytest.raises(pgd.errors.UniqueViolationError):
            await app.upgrade(pg_db)

        drift = await app.check_drift(pg_db)
        assert not drift.in_sync
        assert ("region", idx_name) in drift.invalid_indexes

        with pytest.raises(pgdm.DriftError) as drift_exc:
            await app.sync(pg_db, title="blocked_by_invalid_index")
        assert ("region", idx_name) in drift_exc.value.report.invalid_indexes

        # Step 2: deduplicate data and retry MigrationApp.upgrade() -> drops INVALID and rebuilds!
        await pg_db.execute(pgd.update(Region).set(name="Highlands").where(Region.code == "R2"))
        applied = await app.upgrade(pg_db)
        assert len(applied) == 1
        assert applied[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED

        indisvalid = await pg_db.scalar(
            pgd.select(pgm_catalog.PgIndex)
            .columns(pgm_catalog.PgIndex.indisvalid)
            .join(pgdm.PgClass, via=pgm_catalog.PgIndex.indexrelid)
            .join(pgdm.PgNamespace)
            .where((pgdm.PgNamespace.nspname == "core") & (pgdm.PgClass.relname == idx_name))
        )
        assert indisvalid is True
        assert (await app.check_drift(pg_db)).invalid_indexes == ()

        # Uniqueness is genuinely enforced by the rebuilt valid index.
        with pytest.raises(pgd.errors.UniqueViolationError):
            await pg_db.execute(pgd.insert(Region).values(Region(code="R3", name="Savanna")))

        # Step 3: re-applying CreateIndex on an already-VALID index is an idempotent no-op.
        await pgdm.apply_ddl(pg_db, *m_unique_idx.ops, schema="core", online=True)
        still_valid = await pg_db.scalar(
            pgd.select(pgm_catalog.PgIndex)
            .columns(pgm_catalog.PgIndex.indisvalid)
            .join(pgdm.PgClass, via=pgm_catalog.PgIndex.indexrelid)
            .join(pgdm.PgNamespace)
            .where((pgdm.PgNamespace.nspname == "core") & (pgdm.PgClass.relname == idx_name))
        )
        assert still_valid is True

        # Step 4: Mode A sync(allow_drift=True) also cleans up a leftover INVALID index.
        await pg_db.execute(
            pgd.insert(Region).values(Region(code="R4", name="Basin", parent_region_id=1))
        )
        await pg_db.execute(
            pgd.insert(Region).values(Region(code="R5", name="Delta", parent_region_id=1))
        )
        broken_parent_idx = "ix_region_parent_broken"
        with pytest.raises(pgd.errors.UniqueViolationError):
            await pgdm.apply_ddl(
                pg_db,
                pgdm.CreateIndex(
                    table="region",
                    index=pgdm.IndexSnapshot(
                        name=broken_parent_idx, columns=("parent_region_id",), unique=True
                    ),
                ),
                schema="core",
                online=True,
            )
        assert ("region", broken_parent_idx) in (await app.check_drift(pg_db)).invalid_indexes

        sync_rec = await app.sync(
            pg_db, title="recover_invalid_via_sync", policy=pgdm.MigrationPolicy(allow_drift=True)
        )
        assert sync_rec is not None
        assert sync_rec.migration_status_type_id is pgdm.MigrationStatus.APPLIED
        final_drift = await app.check_drift(pg_db)
        assert final_drift.in_sync
        assert final_drift.invalid_indexes == ()

    report = cov.report()
    assert report.probe_error_queries == ()
    assert report.unacknowledged_unprobeable_queries == ()
```
<!-- /dorm:test-code -->

---

## 3. Production PgBouncer `DualPool` Architecture

Behind PgBouncer (or RDS Proxy / Supavisor) in transaction-pooling mode, pair a high-concurrency transaction pool with a small direct admin pool via `pgd.DualPool.connect(tx_dsn, direct_dsn)` (also importable directly as `from pgdorm import DualPool`, as in the integration test below):

| Pool handle | Mode | Sizing | Responsibilities |
| :--- | :--- | :--- | :--- |
| `dual.tx` | `PoolMode.TRANSACTION` | High (`tx_max_size`) | Everyday HTTP/worker reads, transactions, 1-RTT pipelines, `pool.as_role(...)` RLS |
| `dual.direct` | `PoolMode.DIRECT` | Small (`direct_max_size=2`) | `MigrationApp.upgrade()` / `check_drift()`, `pgd.doctor()`, `LISTEN`/`NOTIFY`, session advisory locks |

Because `MigrationApp.upgrade(dual.direct)` runs online DDL (`AddColumn` metadata-only + `CREATE INDEX CONCURRENTLY`) on `dual.direct` with bounded `lock_timeout`, application pods continue serving transactions and 1-RTT pipelines on `dual.tx` throughout the deploy with zero stalls:

<!-- dorm:test-code tests/integration/migrations/test_crash_recovery_and_dual_pool.py#test_dual_pool_concurrent_migrations_and_tx_app_queries -->
```python title="tests/integration/migrations/test_crash_recovery_and_dual_pool.py · test_dual_pool_concurrent_migrations_and_tx_app_queries"
async def test_dual_pool_concurrent_migrations_and_tx_app_queries(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    db_name = pg_db.dsn.rsplit("/", 1)[1]
    direct_dsn = (
        f"{pg_info.admin_dsn.rsplit('/', 1)[0]}/{db_name}" if pg_info.admin_dsn else pg_db.dsn
    )

    m_evolve = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="dual_pool_online_ddl",
        ops=(
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="climate_zone", pg_type="text", nullable=True),
            ),
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(name="ix_region_climate_zone", columns=("climate_zone",)),
            ),
            pgdm.CreateIndex(
                table="dormitory",
                index=pgdm.IndexSnapshot(name="ix_dormitory_opened_on", columns=("opened_on",)),
            ),
        ),
    )
    app = pgdm.MigrationApp(pgd.Registry(Region, Dormitory), migrations=(m_evolve,))

    async with await DualPool.connect(
        pg_db.dsn,
        direct_dsn,
        tx_max_size=4,
        direct_max_size=2,
    ) as dual:
        assert dual.tx.pool_mode is pgd.enums.PoolMode.TRANSACTION
        assert dual.direct.pool_mode is pgd.enums.PoolMode.DIRECT

        await dual.direct.create_schema("core", if_not_exists=True)
        init_rec = await app.sync(dual.direct, title="init_dual_dorm")
        assert init_rec is not None

        reg = await dual.tx.one(
            pgd.insert(Region).values(Region(code="DUAL", name="Dual Savanna")).returning(Region)
        )

        ddl_done = asyncio.Event()

        async def _run_admin_migrations() -> list[pgdm.MigrationRecord]:
            try:
                return await app.upgrade(dual.direct)
            finally:
                ddl_done.set()

        async def _run_tx_app_traffic() -> int:
            iterations = 0
            while not ddl_done.is_set() or iterations < 5:
                iterations += 1
                async with dual.tx.transaction() as tx:
                    await tx.execute(
                        pgd.insert(Dormitory).values(
                            Dormitory(
                                region_id=reg.region_id,
                                code=f"DORM-{iterations}",
                                name=f"Hall {iterations}",
                                city="Nairobi",
                                country="KE",
                                timezone="Africa/Nairobi",
                                opened_on=date(2026, 1, 1),
                            )
                        )
                    )
                    cnt = await tx.scalar(
                        pgd.select(Dormitory)
                        .columns(pgd.fn.count())
                        .where(Dormitory.region_id == reg.region_id)
                    )
                    assert cnt == iterations
                async with dual.tx.pipeline() as pipe:
                    h_reg = pipe.add(pgd.select(Region).where(Region.code == "DUAL"))
                    h_cnt = pipe.scalar(pgd.select(Dormitory).columns(pgd.fn.count()))
                assert h_reg.one().name == "Dual Savanna"
                assert h_cnt.scalar() == iterations
                if iterations >= 25:
                    break
            return iterations

        applied, tx_iters = await asyncio.gather(_run_admin_migrations(), _run_tx_app_traffic())
        assert len(applied) == 1
        assert applied[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED
        assert tx_iters >= 5

        stats = dual.stats()
        assert stats.tx.queries_executed > 0
        assert stats.direct.queries_executed > 0

        hist = await pgdm.migration_history(dual.direct, schema="core")
        assert [r.title for r in hist] == ["init_dual_dorm", "dual_pool_online_ddl"]

        snap = await pgdm.introspect_schema(dual.direct, "core")
        assert "climate_zone" in snap.tables["region"].column_map()
        assert {i.name for i in snap.tables["region"].indexes if i.valid} >= {
            "ix_region_climate_zone"
        }
        assert {i.name for i in snap.tables["dormitory"].indexes if i.valid} >= {
            "ix_dormitory_opened_on"
        }

        total_dorms = await dual.tx.scalar(pgd.select(Dormitory).columns(pgd.fn.count()))
        assert total_dorms == tx_iters
```
<!-- /dorm:test-code -->

See also [Renovations Ch. 5 — Hard Hats, Locks & Power Cuts](../migrations/05_locks_pgbouncer_recovery.md) and [Production Apps & Wiring](../guide/production-apps.md#pgbouncer-deployments-pgddualpool).

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Graph Topology & Shortest Paths](graph-topology-and-paths.md) | [Zero-Mock Testing & Factories →](testing_factories_and_matchers.md) |
<!-- /dorm:nav -->
