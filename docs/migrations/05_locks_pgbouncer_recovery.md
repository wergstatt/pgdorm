# Chapter 5 — Hard Hats, Locks & Power Cuts

<!-- dorm:hero -->
**Renovations · Act II · Chapter 5** · 🕛 Year 2 · Summer · 02:15 · ⏱ 10 min read · 🥜🥜🥜🥜◌

`lock_timeout / lock_retries` · `MigrationLockError` · `PgBouncer leases` · `invalid_indexes` · `unvalidated_constraints`

▶ Run it yourself: [`examples/mig_locks_pgbouncer_recovery.py`](../../examples/mig_locks_pgbouncer_recovery.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Year 2 · Summer, 02:15. A nightly report is holding a read lock on `booking`, Rocco's PgBouncer is juggling Porto's transactions, and someone just tripped over a server rack cable halfway through `CREATE UNIQUE INDEX CONCURRENTLY`.*
>
> **🦏 Rocco (worried):** Careful! In transaction pooling mode, session-level advisory locks leak onto the wrong client the moment a transaction ends!
>
> **🦒 Gerald (worried):** Uh oh… `CREATE UNIQUE INDEX CONCURRENTLY` failed on duplicate rows and left an `INVALID` index behind! Do we have to poke `pg_index` manually?!
>
> **🦛 Otis (smug):** Not on my watch. `pgdorm.migrate` uses `lock_timeout` + retries, PgBouncer-safe ledger leases with expiry reclaim, and self-healing catalog recovery.

## The mission

Real production migrations fail in three classic ways: a long-running query blocks your DDL lock queue, a second deploy pod starts migrating concurrently behind PgBouncer, or an autocommit `CONCURRENTLY` / `NOT VALID` phase aborts midway. In this renovation, Maya proves how `pgdorm.migrate` handles all three automatically:

1. **Self-healing catalog recovery**: detect `indisvalid = false` (`DriftReport.invalid_indexes`) and `convalidated = false` (`DriftReport.unvalidated_constraints`), drop the broken index, and resume `VALIDATE CONSTRAINT`,
2. **PgBouncer-safe lease locking**: prevent concurrent migrators with `_pgdm.migration_record` leases (`locked_by`, `lease_expires_at`, `lease_seconds`) and automatically reclaim expired leases after a crashed pod,
3. **Lock-timeout fast-fail & automatic retries**: guard every DDL step with `lock_timeout="2s"` + `statement_timeout="30s"` + `lock_retries` so a migration never piles production queries up behind an `ACCESS EXCLUSIVE` waiter,
4. **Per-step failure audit**: inspect `FAILED` steps in `_pgdm.migration_step_record` and `STEP_FAIL` events in `_pgdm.migration_event_record` before retrying cleanly.

> [!WARNING]
> **🦒 Gerald's plan**
>
> Run `ALTER TABLE` with no `lock_timeout`: it sits patiently waiting behind a 10-minute analytics query while blocking every incoming `SELECT` and `INSERT` behind its `ACCESS EXCLUSIVE` request until the entire hostel times out.

## 1. Self-healing `INVALID` indexes and unvalidated constraints

When `CREATE UNIQUE INDEX CONCURRENTLY` fails on duplicate data, PostgreSQL leaves a broken index marked `indisvalid = false` in `pg_index` (it still slows down writes while never serving reads). Likewise, a crash between `ADD CONSTRAINT ... NOT VALID` and `VALIDATE CONSTRAINT` leaves `convalidated = false`.

`pgdm.check_drift()` surfaces both, and `pgdm.plan_migration()` automatically schedules `drop_index` + `validate_constraint`:

<!-- dorm:code mig_locks_pgbouncer_recovery#recover_invalid_index_and_constraint -->
```python title="examples/mig_locks_pgbouncer_recovery.py · recover_invalid_index_and_constraint" hl_lines="19 32 34 39 46"
async def recover_invalid_index_and_constraint(pool: pgd.Pool) -> None:
    # Simulate an interrupted CREATE UNIQUE INDEX CONCURRENTLY (leaves indisvalid = false).
    try:
        await pgdm.apply_ddl(
            pool,
            pgdm.CreateIndex(
                table="booking",
                index=pgdm.IndexSnapshot(
                    name="idx_booking_guest_bad",
                    columns=("primary_guest_id",),
                    unique=True,
                ),
            ),
            online=True,
            schema="desk",
        )
    except pgd.errors.UniqueViolationError:
        print("concurrent index failed on duplicate rows (left INVALID)")
        # => concurrent index failed on duplicate rows (left INVALID)

    # Simulate a crash right after step 0 of NOT NULL NOT VALID (leaves convalidated = false).
    nn_plan = pgdm.compile_plan(
        [pgdm.SetNotNull(table="guest", column="phone", constraint_name="guest_phone_not_null")],
        schema="desk",
        online=True,
    )
    await pgdm.execute_step(pool, nn_plan.steps[0])

    # check_drift() detects BOTH broken catalog artifacts immediately!
    drift = await pgdm.check_drift(pool, tables=BASE_TABLES)
    print(f"invalid_indexes={drift.invalid_indexes}")
    # => invalid_indexes=(('desk.booking', 'idx_booking_guest_bad'),)
    print(f"unvalidated_constraints={drift.unvalidated_constraints}")
    # => unvalidated_constraints=(('desk.guest', 'guest_phone_not_null'),)

    # Plan + sync: pgdorm drops the invalid index and validates NOT NULL automatically!
    plan = await pgdm.plan_migration(pool, NOT_NULL_TABLES, title="recover")
    print(f"recovery ops: {[op.op_kind for op in plan.ops]}")
    # => recovery ops: ['drop_index', 'validate_constraint']

    await pgdm.sync_schema(
        pool, NOT_NULL_TABLES, title="recover", policy=pgdm.MigrationPolicy(allow_drift=True)
    )
    clean = await pgdm.check_drift(pool, tables=NOT_NULL_TABLES)
    print(f"recovered in_sync={clean.in_sync} invalid={clean.invalid_indexes}")
    # => recovered in_sync=True invalid=()
```
<!-- /dorm:code -->

## 2. PgBouncer-safe lease locks & expired-lease reclaim

Behind Rocco's PgBouncer (`pool_mode=pgd.enums.PoolMode.TRANSACTION`), session-scoped advisory locks (`pg_advisory_lock`) are forbidden because backend connections rotate after every transaction. `pgdorm.migrate` combines short transaction-scoped `pg_advisory_xact_lock` checks with a durable **lease row** (`status=RUNNING`, `locked_by`, `lease_expires_at`) inside `_pgdm.migration_record`:

<!-- dorm:code mig_locks_pgbouncer_recovery#pgbouncer_lease_lock_and_reclaim -->
```python title="examples/mig_locks_pgbouncer_recovery.py · pgbouncer_lease_lock_and_reclaim" hl_lines="26 40"
async def pgbouncer_lease_lock_and_reclaim(pool: pgd.Pool) -> None:
    (schema_name,) = await pool.one(pgd.select_expr(pgd.fn.current_schema()))
    assert isinstance(schema_name, str)

    # Another runner behind PgBouncer holds an active RUNNING lease in _pgdm.migration_record.
    lease_ver = pgdm.new_migration_version()
    await pool.execute(
        pgd.insert(pgdm.MigrationRecord).values(
            pgdm.MigrationRecord(
                target_schema=schema_name,
                version=lease_ver,
                title="other_runner",
                migration_mode_type_id=pgdm.MigrationMode.SYNC,
                migration_status_type_id=pgdm.MigrationStatus.RUNNING,
                checksum=UUID(int=1),
                locked_by="porto-pod-2:412",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    )

    try:
        await pgdm.sync_schema(pool, WITH_NOTE_TABLES, title="contend")
    except pgdm.MigrationLockError:
        print("blocked by active PgBouncer-safe lease: MigrationLockError")
        # => blocked by active PgBouncer-safe lease: MigrationLockError

    # Once the crashed runner's lease expires, sync_schema reclaims it and completes cleanly!
    await pool.execute(
        pgd.update(pgdm.MigrationRecord)
        .set(lease_expires_at=datetime.now(UTC) - timedelta(minutes=5))
        .where(
            (pgdm.MigrationRecord.target_schema == schema_name)
            & (pgdm.MigrationRecord.version == lease_ver)
        )
    )
    rec = await pgdm.sync_schema(pool, WITH_NOTE_TABLES, title="add_confirmation_note")
    assert rec is not None
    print(f"lease reclaimed -> {rec.slug} status={rec.migration_status_type_id.name}")
    # => lease reclaimed -> <UTC_VER>_add_confirmation_note status=APPLIED
```
<!-- /dorm:code -->

## 3. Lock-timeout fast-fail, retries & per-step failure audit

Every DDL transaction sets `SET LOCAL lock_timeout` and `SET LOCAL statement_timeout`. When a live query holds a conflicting lock, `sync_schema()` / `upgrade_schema()` aborts within `lock_timeout` (releasing its place in the lock queue so normal traffic flows!), sleeps `lock_retry_delay`, and retries up to `lock_retries` times before raising `pgdm.MigrationLockError`:

<!-- dorm:test-code tests/integration/migrations/test_locks_and_recovery.py#test_lock_timeout_fast_fail_and_retry_recovery -->
```python title="tests/integration/migrations/test_locks_and_recovery.py · test_lock_timeout_fast_fail_and_retry_recovery"
async def test_lock_timeout_fast_fail_and_retry_recovery(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    await pgdm.sync_schema(pg_db, (Account,), title="init_account")

    blocker_pool = await pgd.Pool.connect(
        pg_db.dsn, max_size=2, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        async with blocker_pool.transaction() as btx:
            await btx.all(pgd.select(Account))
            with pytest.raises(pgdm.MigrationLockError):
                await pgdm.sync_schema(
                    pg_db,
                    (AccountV2,),
                    title="blocked",
                    policy=pgdm.MigrationPolicy(
                        lock_policy=pgdm.LockPolicy(
                            lock_timeout="50ms",
                            lock_retries=2,
                            lock_retry_delay=0.01,
                        )
                    ),
                )

        gate = asyncio.Event()
        release = asyncio.Event()

        async def _brief_blocker() -> None:
            async with blocker_pool.transaction() as btx:
                await btx.all(pgd.select(Account))
                gate.set()
                await release.wait()

        task = asyncio.create_task(_brief_blocker())
        await gate.wait()

        async def _release_soon() -> None:
            await asyncio.sleep(0.25)
            release.set()

        rel_task = asyncio.create_task(_release_soon())
        rec = await pgdm.sync_schema(
            pg_db,
            (AccountV2,),
            title="retried",
            policy=pgdm.MigrationPolicy(
                lock_policy=pgdm.LockPolicy(
                    lock_timeout="50ms",
                    lock_retries=5,
                    lock_retry_delay=0.08,
                )
            ),
        )
        await asyncio.gather(task, rel_task)
        assert rec is not None
        assert rec.migration_status_type_id is pgdm.MigrationStatus.APPLIED
    finally:
        await blocker_pool.close()
```
<!-- /dorm:test-code -->

And if an autocommit step fails halfway through a multi-step `Migration`, `_pgdm.migration_step_record` records which steps succeeded (`APPLIED`) and which step failed (`FAILED`) alongside `error_detail` and a `STEP_FAIL` event (see also the [Production Runbook: Migration Crash Recovery & PgBouncer `DualPool`](../cookbook/migration-recovery-and-pgbouncer.md)):

<!-- dorm:test-code tests/integration/migrations/test_locks_and_recovery.py#test_partial_failure_step_audit_and_clean_retry -->
```python title="tests/integration/migrations/test_locks_and_recovery.py · test_partial_failure_step_audit_and_clean_retry"
async def test_partial_failure_step_audit_and_clean_retry(pg_db: TestDB) -> None:
    await pg_db.create_schema("core")
    await pgdm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    await pg_db.execute(
        pgd.insert_many(
            Region,
            [
                Region(code="R1", name="Dup"),
                Region(code="R2", name="Dup"),
            ],
        )
    )

    fail_ver = pgdm.new_migration_version()
    m_fail = pgdm.Migration(
        version=fail_ver,
        title="partial_fail",
        ops=(
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="good_col", pg_type="text", nullable=True),
            ),
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(name="idx_dup_fail", columns=("name",), unique=True),
            ),
        ),
    )

    with pytest.raises(pgd.errors.PostgresError):
        await pgdm.upgrade_schema(pg_db, [m_fail], schema="core")

    hist = await pgdm.migration_history(pg_db, schema="core")
    failed = hist[-1]
    assert failed.migration_status_type_id is pgdm.MigrationStatus.FAILED
    assert failed.error_detail is not None
    steps = await pgdm.migration_steps(pg_db, migration_record_id=failed.migration_record_id)
    assert len(steps) == 2
    assert steps[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED
    assert steps[1].migration_status_type_id is pgdm.MigrationStatus.FAILED
    events = await pgdm.migration_events(pg_db, migration_record_id=failed.migration_record_id)
    assert any(e.migration_event_type_id is pgdm.MigrationEventType.STEP_FAIL for e in events)

    m_fixed = pgdm.Migration(
        version=fail_ver,
        title="partial_fail",
        ops=(pgdm.AnalyzeTable(table="region"),),
    )
    applied = await pgdm.upgrade_schema(pg_db, [m_fixed], schema="core")
    assert len(applied) == 1
    assert applied[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED
```
<!-- /dorm:test-code -->

## What PostgreSQL actually received

<!-- dorm:wire mig_locks_pgbouncer_recovery -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 156 statements in 34 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
SELECT pg_index.indexrelid, pg_index.indisvalid
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class ON pg_class.oid = pg_index.indexrelid
JOIN pg_catalog.pg_namespace ON pg_namespace.oid = pg_class.relnamespace
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2;

-- ── round trip 2 ──
CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS idx_booking_guest_bad
  ON desk.booking (primary_guest_id);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23505

-- ── round trip 3 ──
ALTER TABLE desk.guest
  ADD CONSTRAINT guest_phone_not_null NOT NULL phone NOT VALID;

-- ── round trip 4 ──
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3;
-- → 1 row

-- ── round trip 5 · 3 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
-- → 2 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
-- → 8 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 6 · 11 statements pipelined ──
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_collation.collname, coll_ns.nspname AS coll_schema, type_ns.nspname AS type_schema
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace AS type_ns ON pg_type.typnamespace = type_ns.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_attribute.attnum > $3 AND pg_attribute.attisdropped = $4
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC;
-- → 50 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 17 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3;
-- → 70 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 28 rows
SELECT pg_partitioned_table.partrelid, pg_partitioned_table.partstrat, pg_partitioned_table.partattrs, pg_get_partkeydef(pg_partitioned_table.partrelid)
FROM pg_catalog.pg_partitioned_table
JOIN pg_catalog.pg_class ON pg_partitioned_table.partrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
SELECT schemaname, tablename, policyname, permissive, roles, cmd, qual, with_check
FROM pg_catalog.pg_policies
WHERE schemaname = ANY($1);
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = cast($1 AS regclass) AND objoid = ANY($2);
-- → 2 rows
SELECT cast(species_type_id AS TEXT), code
FROM core.species_type;
-- → 4 rows
SELECT cast(loyalty_tier_type_id AS TEXT), code
FROM core.loyalty_tier_type;
-- → 4 rows
SELECT cast(booking_status_type_id AS TEXT), code
FROM core.booking_status_type;
-- → 5 rows
SELECT cast(booking_channel_type_id AS TEXT), code
FROM core.booking_channel_type;
-- → 3 rows

-- ── round trip 7 · 4 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
-- → 2 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
-- → 8 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3;
-- → 1 row

-- ── round trip 8 · 12 statements pipelined ──
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_collation.collname, coll_ns.nspname AS coll_schema, type_ns.nspname AS type_schema
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace AS type_ns ON pg_type.typnamespace = type_ns.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_attribute.attnum > $3 AND pg_attribute.attisdropped = $4
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC;
-- → 50 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 17 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3;
-- → 70 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 28 rows
SELECT pg_partitioned_table.partrelid, pg_partitioned_table.partstrat, pg_partitioned_table.partattrs, pg_get_partkeydef(pg_partitioned_table.partrelid)
FROM pg_catalog.pg_partitioned_table
JOIN pg_catalog.pg_class ON pg_partitioned_table.partrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
SELECT schemaname, tablename, policyname, permissive, roles, cmd, qual, with_check
FROM pg_catalog.pg_policies
WHERE schemaname = ANY($1);
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = cast($1 AS regclass) AND objoid = ANY($2);
-- → 2 rows
SELECT cast(species_type_id AS TEXT), code
FROM core.species_type;
-- → 4 rows
SELECT cast(loyalty_tier_type_id AS TEXT), code
FROM core.loyalty_tier_type;
-- → 4 rows
SELECT cast(booking_status_type_id AS TEXT), code
FROM core.booking_status_type;
-- → 5 rows
SELECT cast(booking_channel_type_id AS TEXT), code
FROM core.booking_channel_type;
-- → 3 rows
SELECT src_ns.nspname, src_cls.relname, pg_constraint.conname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE NOT EXISTS (
  SELECT 1
  FROM pg_catalog.pg_inherits
  WHERE pg_inherits.inhrelid = pg_constraint.conrelid
);
-- → 16 rows

-- ── round trip 9 · 8 statements pipelined ──
BEGIN;
CREATE TEMP TABLE guest (
  guest_id BIGINT,
  public_id UUID DEFAULT uuidv7(),
  email TEXT,
  first_name TEXT,
  last_name TEXT,
  full_name TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL,
  species_type_id INTEGER DEFAULT 1,
  phone TEXT,
  country VARCHAR(2),
  birth_date DATE,
  loyalty_tier_type_id INTEGER DEFAULT 1,
  peanut_points BIGINT DEFAULT 0,
  reinforced_floor BOOLEAN DEFAULT false,
  extra_peanuts BOOLEAN DEFAULT false,
  mud_bath_access BOOLEAN DEFAULT false,
  pillow TEXT,
  marketing_opt_in BOOLEAN DEFAULT false,
  created_at TIMESTAMPTZ DEFAULT now()
) ON COMMIT DROP;
CREATE INDEX _pgd_cix_0_1
  ON pg_temp.guest USING gin ((lower(last_name)) gin_trgm_ops);
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname, pg_attribute.attgenerated
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2) AND pg_attribute.attnum > $3;
-- → 18 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2);
-- → 10 rows
SELECT pg_class.relname, pg_constraint.conname, pg_get_constraintdef(pg_constraint.oid, $1)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relpersistence = $2 AND pg_class.relname = ANY($3);
SELECT tbl_rel.relname AS tbl_relname, idx_rel.relname AS idx_relname, pg_index.indisunique, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE tbl_rel.relpersistence = $1 AND tbl_rel.relname = ANY($2);
-- → 1 row
COMMIT;

-- … 114 more statements in examples/__wire__/mig_locks_pgbouncer_recovery.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Detected and auto-healed an `INVALID` concurrent index (`indisvalid = false`) and unvalidated `NOT NULL` constraint (`convalidated = false`)
> - [x] Verified PgBouncer-safe ledger leases (`MigrationLockError`) and automatic expired-lease reclaim
> - [x] Reviewed `lock_timeout` fast-fail, `lock_retries` backoff, and per-step `FAILED` ledger audit

> [!TIP]
> **🧪 Try it yourself**
>
> Lower `lock_policy=pgdm.LockPolicy(lease_seconds=30)` on `pgdm.sync_schema()` or `pgdm.upgrade_schema()` when running short-lived CI jobs so an interrupted runner releases its lease rapidly without manual SQL cleanup.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/migrations/test_locks_and_recovery.py`](../../tests/integration/migrations/test_locks_and_recovery.py) · [`tests/integration/migrations/test_pool_mode_roundtrip.py`](../../tests/integration/migrations/test_pool_mode_roundtrip.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"The basement survived the power cut! Now let's wire up Act III: retiring `TypeTable` room categories without locks, multi-tenant RLS policies, deferrable circular foreign keys, and partitioned event tables!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 4 · Moving Elephants Mid-Renovation](04_backfills_expand_contract.md) | [Chapter 6 · Wings, Policies & Living Lookups →](06_advanced_pg_evolution.md) |
<!-- /dorm:nav -->
