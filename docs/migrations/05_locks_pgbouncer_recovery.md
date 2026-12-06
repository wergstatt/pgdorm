# Chapter 5 — Hard Hats, Locks & Power Cuts

<!-- dorm:hero -->
**Path 1 · Chapter 5** · 🕛 Year 2 · Summer · 02:15 · ⏱ 12 min read · 🥜🥜🥜🥜◌

`lock_timeout / lock_retries` · `MigrationLockError` · `PgBouncer leases` · `invalid_indexes` · `unvalidated_constraints`

▶ Run it yourself: [`examples/242_mig_locks_pgbouncer_recovery.py`](../../examples/242_mig_locks_pgbouncer_recovery.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Year 2 · Summer, 02:15. A nightly report is holding a read lock on `booking`, Rocco's PgBouncer is juggling Porto's transactions, and someone just tripped over a server rack cable halfway through `CREATE UNIQUE INDEX CONCURRENTLY`.*
>
> **🦏 Rocco (worried):** Careful! In transaction pooling mode, session-level advisory locks leak onto the wrong client the moment a transaction ends!
>
> **🐼 Panda (worried):** Uh oh… `CREATE UNIQUE INDEX CONCURRENTLY` failed on duplicate rows and left an `INVALID` index behind! Do we have to poke `pg_index` manually?!
>
> **🦀 Ferris (smug):** Not on my watch. `pgdorm.migrate` uses `lock_timeout` + retries, PgBouncer-safe ledger leases with expiry reclaim, and self-healing catalog recovery.

## The mission

Real production migrations fail in three classic ways: a long-running query blocks your DDL lock queue, a second deploy pod starts migrating concurrently behind PgBouncer, or an autocommit `CONCURRENTLY` / `NOT VALID` phase aborts midway. In this renovation, Maya proves how `pgdorm.migrate` handles all three automatically:

1. **Self-healing catalog recovery**: detect `indisvalid = false` (`DriftReport.invalid_indexes`) and `convalidated = false` (`DriftReport.unvalidated_constraints`), drop the broken index, and resume `VALIDATE CONSTRAINT`,
2. **PgBouncer-safe lease locking**: prevent concurrent migrators with `_pgdorm.migration` leases (`locked_by`, `lease_expires_at`, `lease_seconds`) and automatically reclaim expired leases after a crashed pod,
3. **Lock-timeout fast-fail & automatic retries**: guard every DDL step with `lock_timeout="2s"` + `statement_timeout="30s"` + `lock_retries` so a migration never piles production queries up behind an `ACCESS EXCLUSIVE` waiter,
4. **Per-step failure audit**: inspect `FAILED` steps in `_pgdorm.migration_step` and `STEP_FAIL` events in `_pgdorm.migration_event` before retrying cleanly.

> [!WARNING]
> **🐼 The Panda's plan**
>
> Run `ALTER TABLE` with no `lock_timeout`: it sits patiently waiting behind a 10-minute analytics query while blocking every incoming `SELECT` and `INSERT` behind its `ACCESS EXCLUSIVE` request until the entire hostel times out.

## 1. Self-healing `INVALID` indexes and unvalidated constraints

When `CREATE UNIQUE INDEX CONCURRENTLY` fails on duplicate data, PostgreSQL leaves a broken index marked `indisvalid = false` in `pg_index` (it still slows down writes while never serving reads). Likewise, a crash between `ADD CONSTRAINT ... NOT VALID` and `VALIDATE CONSTRAINT` leaves `convalidated = false`.

`pgm.check_drift()` surfaces both, and `pgm.plan_migration()` automatically schedules `drop_index` + `validate_constraint`:

<!-- dorm:code mig_locks_pgbouncer_recovery#recover_invalid_index_and_constraint -->
```python title="examples/242_mig_locks_pgbouncer_recovery.py · recover_invalid_index_and_constraint" hl_lines="66 79 81 86 91"
async def recover_invalid_index_and_constraint(pool: pg.Pool) -> None:
    await pgm.sync_schema(pool, BASE_TABLES, title="init_bookings")
    (dorm_id,) = await pool.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS-01",
                name="Tagus House",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2024, 5, 1),
            )
        )
        .returning(Dormitory.dormitory_id)
    )
    (guest_id,) = await pool.one(
        pg.insert(Guest)
        .values(
            Guest(
                email="jumbo@savanna.org",
                first_name="Jumbo",
                last_name="Kalahari",
                phone="+26771555010",
            )
        )
        .returning(Guest.guest_id)
    )
    await pool.execute(
        pg.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=dorm_id,
                    primary_guest_id=guest_id,
                    stay=pg.Range(lower=date(2026, 6, 1), upper=date(2026, 6, 4)),
                    reference_code="BK-1001",
                ),
                Booking(
                    dormitory_id=dorm_id,
                    primary_guest_id=guest_id,
                    stay=pg.Range(lower=date(2026, 6, 5), upper=date(2026, 6, 8)),
                    reference_code="BK-1002",
                ),
            ],
        )
    )

    # Simulate an interrupted CREATE UNIQUE INDEX CONCURRENTLY (leaves indisvalid = false).
    try:
        await pgm.apply_ddl(
            pool,
            pgm.CreateIndex(
                table="booking",
                index=pgm.IndexSnapshot(
                    name="idx_booking_guest_bad",
                    columns=("primary_guest_id",),
                    unique=True,
                ),
            ),
            online=True,
            schema="desk",
        )
    except pg.UniqueViolationError:
        print("concurrent index failed on duplicate rows (left INVALID)")
        # => concurrent index failed on duplicate rows (left INVALID)

    # Simulate a crash right after step 0 of NOT NULL NOT VALID (leaves convalidated = false).
    nn_plan = pgm.compile_plan(
        [pgm.SetNotNull(table="guest", column="phone", constraint_name="guest_phone_not_null")],
        schema="desk",
        online=True,
    )
    await pgm.execute_step(pool, nn_plan.steps[0])

    # check_drift() detects BOTH broken catalog artifacts immediately!
    drift = await pgm.check_drift(pool, tables=BASE_TABLES)
    print(f"invalid_indexes={drift.invalid_indexes}")
    # => invalid_indexes=(('desk.booking', 'idx_booking_guest_bad'),)
    print(f"unvalidated_constraints={drift.unvalidated_constraints}")
    # => unvalidated_constraints=(('desk.guest', 'guest_phone_not_null'),)

    # Plan + sync: pgdorm drops the invalid index and validates NOT NULL automatically!
    plan = await pgm.plan_migration(pool, NOT_NULL_TABLES, title="recover")
    print(f"recovery ops: {[op.op_kind for op in plan.ops]}")
    # => recovery ops: ['drop_index', 'validate_constraint', 'drop_index']

    await pgm.sync_schema(pool, NOT_NULL_TABLES, title="recover", allow_drift=True)
    clean = await pgm.check_drift(pool, tables=NOT_NULL_TABLES)
    print(f"recovered in_sync={clean.in_sync} invalid={clean.invalid_indexes}")
    # => recovered in_sync=True invalid=()
```
<!-- /dorm:code -->

## 2. PgBouncer-safe lease locks & expired-lease reclaim

Behind Rocco's PgBouncer (`pool_mode=pg.enums.PoolMode.TRANSACTION`), session-scoped advisory locks (`pg_advisory_lock`) are forbidden because backend connections rotate after every transaction. `pgdorm.migrate` combines short transaction-scoped `pg_advisory_xact_lock` checks with a durable **lease row** (`status=RUNNING`, `locked_by`, `lease_expires_at`) inside `_pgdorm.migration`:

<!-- dorm:code mig_locks_pgbouncer_recovery#pgbouncer_lease_lock_and_reclaim -->
```python title="examples/242_mig_locks_pgbouncer_recovery.py · pgbouncer_lease_lock_and_reclaim" hl_lines="28 42"
async def pgbouncer_lease_lock_and_reclaim(pool: pg.Pool) -> None:
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)

    # Another runner behind PgBouncer holds an active RUNNING lease in _pgdorm.migration.
    lease_ver = pgm.new_migration_version()
    await pool.execute(
        pg.insert(pgm.MigrationRecord).values(
            pgm.MigrationRecord(
                target_schema=schema_name,
                version=lease_ver,
                title="other_runner",
                migration_mode_type_id=pgm.MigrationMode.SYNC,
                migration_status_type_id=pgm.MigrationStatus.RUNNING,
                checksum=UUID(int=1),
                ops_json=[],
                schema_snapshot={},
                locked_by="porto-pod-2:412",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    )

    try:
        await pgm.sync_schema(pool, WITH_NOTE_TABLES, title="contend")
    except pgm.MigrationLockError:
        print("blocked by active PgBouncer-safe lease: MigrationLockError")
        # => blocked by active PgBouncer-safe lease: MigrationLockError

    # Once the crashed runner's lease expires, sync_schema reclaims it and completes cleanly!
    await pool.execute(
        pg.update(pgm.MigrationRecord)
        .set(lease_expires_at=datetime.now(UTC) - timedelta(minutes=5))
        .where(
            (pgm.MigrationRecord.target_schema == schema_name)
            & (pgm.MigrationRecord.version == lease_ver)
        )
    )
    rec = await pgm.sync_schema(pool, WITH_NOTE_TABLES, title="add_confirmation_note")
    assert rec is not None
    print(f"lease reclaimed -> {rec.slug} status={rec.migration_status_type_id.name}")
    # => lease reclaimed -> <UTC_VER>_add_confirmation_note status=APPLIED
```
<!-- /dorm:code -->

## 3. Lock-timeout fast-fail, retries & per-step failure audit

Every DDL transaction sets `SET LOCAL lock_timeout` and `SET LOCAL statement_timeout`. When a live query holds a conflicting lock, `sync_schema()` / `upgrade_schema()` aborts within `lock_timeout` (releasing its place in the lock queue so normal traffic flows!), sleeps `lock_retry_delay`, and retries up to `lock_retries` times before raising `pgm.MigrationLockError`:

<!-- dorm:test-code tests/integration/migrations/test_locks_and_recovery.py#test_lock_timeout_fast_fail_and_retry_recovery -->
```python title="tests/integration/migrations/test_locks_and_recovery.py · test_lock_timeout_fast_fail_and_retry_recovery"
async def test_lock_timeout_fast_fail_and_retry_recovery(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    await pgm.sync_schema(pg_db, (Account,), title="init_account")

    class _VAdd:
        class Account(pg.Table, schema="public"):
            account_id: pg.Col[int] = pg.pk(default=pg.identity())
            email: pg.Col[Annotated[str, pg.MaxLen(length=120)]] = pg.col(unique=True)
            full_name: pg.Col[str] = pg.col()
            active: pg.Col[bool] = pg.col(default=True)
            created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)
            bio: pg.Col[str | None] = pg.col(default=None)

    AccountAdd = _VAdd.Account

    blocker_pool = await pg.Pool.connect(
        pg_db.dsn, max_size=2, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        async with blocker_pool.transaction() as btx:
            await btx.all(pg.select(Account))
            with pytest.raises(pgm.MigrationLockError):
                await pgm.sync_schema(
                    pg_db,
                    (AccountAdd,),
                    title="blocked",
                    lock_timeout="50ms",
                    lock_retries=2,
                    lock_retry_delay=0.01,
                )

        gate = asyncio.Event()
        release = asyncio.Event()

        async def _brief_blocker() -> None:
            async with blocker_pool.transaction() as btx:
                await btx.all(pg.select(Account))
                gate.set()
                await release.wait()

        task = asyncio.create_task(_brief_blocker())
        await gate.wait()

        async def _release_soon() -> None:
            await asyncio.sleep(0.25)
            release.set()

        rel_task = asyncio.create_task(_release_soon())
        rec = await pgm.sync_schema(
            pg_db,
            (AccountAdd,),
            title="retried",
            lock_timeout="50ms",
            lock_retries=5,
            lock_retry_delay=0.08,
        )
        await asyncio.gather(task, rel_task)
        assert rec is not None
        assert rec.migration_status_type_id is pgm.MigrationStatus.APPLIED
    finally:
        await blocker_pool.close()
```
<!-- /dorm:test-code -->

And if an autocommit step fails halfway through a multi-step `Migration`, `_pgdorm.migration_step` records which steps succeeded (`APPLIED`) and which step failed (`FAILED`) alongside `error_detail` and a `STEP_FAIL` event:

<!-- dorm:test-code tests/integration/migrations/test_locks_and_recovery.py#test_partial_failure_step_audit_and_clean_retry -->
```python title="tests/integration/migrations/test_locks_and_recovery.py · test_partial_failure_step_audit_and_clean_retry"
async def test_partial_failure_step_audit_and_clean_retry(pg_db: TestDB) -> None:
    await pgm.sync_schema(pg_db, (Account,), title="init_account")
    await pg_db.execute(
        pg.insert_many(
            Account,
            [
                Account(email="dup1@example.com", full_name="Dup"),
                Account(email="dup2@example.com", full_name="Dup"),
            ],
        )
    )

    fail_ver = pgm.new_migration_version()
    m_fail = pgm.Migration(
        version=fail_ver,
        title="partial_fail",
        ops=(
            pgm.AddColumn(
                table="account",
                column=pgm.ColumnSnapshot(name="good_col", pg_type="text", nullable=True),
            ),
            pgm.CreateIndex(
                table="account",
                index=pgm.IndexSnapshot(name="idx_dup_fail", columns=("full_name",), unique=True),
            ),
        ),
    )

    with pytest.raises(pg.PostgresError):
        await pgm.upgrade_schema(pg_db, [m_fail])

    hist = await pgm.migration_history(pg_db)
    failed = hist[-1]
    assert failed.migration_status_type_id is pgm.MigrationStatus.FAILED
    assert failed.error_detail is not None
    steps = await pgm.migration_steps(pg_db, migration_id=failed.migration_id)
    assert len(steps) == 2
    assert steps[0].migration_status_type_id is pgm.MigrationStatus.APPLIED
    assert steps[1].migration_status_type_id is pgm.MigrationStatus.FAILED
    events = await pgm.migration_events(pg_db, migration_id=failed.migration_id)
    assert any(e.migration_event_type_id is pgm_exec.MigrationEventType.STEP_FAIL for e in events)

    m_fixed = pgm.Migration(
        version=fail_ver,
        title="partial_fail",
        ops=(pgm.AnalyzeTable(table="account"),),
    )
    applied = await pgm.upgrade_schema(pg_db, [m_fixed])
    assert len(applied) == 1
    assert applied[0].migration_status_type_id is pgm.MigrationStatus.APPLIED
```
<!-- /dorm:test-code -->

## What PostgreSQL actually received

<!-- dorm:wire mig_locks_pgbouncer_recovery -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 543 statements in 122 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;

-- ── round trip 2 ──
SELECT migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3;

-- ── round trip 3 ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;

-- ── round trip 4 · 4 statements pipelined ──
BEGIN;
CREATE TEMP TABLE _pgdorm_canon_0 (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country CHARACTER VARYING(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME WITHOUT TIME ZONE NOT NULL,
  check_out TIME WITHOUT TIME ZONE NOT NULL,
  city_tax NUMERIC(10,2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL
) ON COMMIT DROP;
CREATE TEMP TABLE _pgdorm_canon_1 (
  guest_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  public_id UUID NOT NULL DEFAULT uuidv7(),
  email TEXT NOT NULL,
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL,
  full_name TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL,
  species_type_id INTEGER NOT NULL DEFAULT 1,
  phone TEXT,
  country CHARACTER VARYING(2),
  birth_date DATE,
  loyalty_tier_type_id INTEGER NOT NULL DEFAULT 1,
  peanut_points BIGINT NOT NULL DEFAULT 0,
  preferences JSONB NOT NULL,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
) ON COMMIT DROP;
CREATE TEMP TABLE _pgdorm_canon_2 (
  booking_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  primary_guest_id BIGINT NOT NULL,
  booking_status_type_id INTEGER NOT NULL DEFAULT 2,
  booking_channel_type_id INTEGER NOT NULL DEFAULT 1,
  stay DATERANGE NOT NULL,
  reference_code TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
) ON COMMIT DROP;

-- ── round trip 5 · 3 statements pipelined ──
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2;
-- → 35 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_catalog.pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1);
-- → 12 rows
SELECT pg_class.relname, pg_constraint.conname, pg_catalog.pg_get_constraintdef(pg_constraint.oid)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_constraint.contype = $2;

-- ── round trip 6 ──
ROLLBACK;

-- ── round trip 7 ──
SELECT migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3;

-- ── round trip 8 · 3 statements pipelined ──
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6;
INSERT INTO _pgdorm.migration (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)
RETURNING migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence('_pgdorm.migration', 'migration_id')), $1, $2, $3, $4);
-- → 1 affected

-- ── round trip 9 · 95 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, true);
-- → 1 row
SELECT set_config($1, $2, true);
-- → 1 row
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS desk;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE TABLE IF NOT EXISTS core.booking_channel_type (
  booking_channel_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_syomxykx PRIMARY KEY (booking_channel_type_id),
  CONSTRAINT uq_ejhlwkrw UNIQUE (code)
);
INSERT INTO core.booking_channel_type (booking_channel_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (booking_channel_type_id) DO NOTHING;
-- → 3 affected
CREATE TABLE IF NOT EXISTS core.booking_status_type (
  booking_status_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_tvoondlt PRIMARY KEY (booking_status_type_id),
  CONSTRAINT uq_dqtlqyuy UNIQUE (code)
);
INSERT INTO core.booking_status_type (booking_status_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8), ($9, $10)
ON CONFLICT (booking_status_type_id) DO NOTHING;
-- → 5 affected
CREATE TABLE IF NOT EXISTS core.loyalty_tier_type (
  loyalty_tier_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_moawehkq PRIMARY KEY (loyalty_tier_type_id),
  CONSTRAINT uq_jharczyy UNIQUE (code)
);
INSERT INTO core.loyalty_tier_type (loyalty_tier_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (loyalty_tier_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.region (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT,

  CONSTRAINT pk_rjsydubt PRIMARY KEY (region_id),
  CONSTRAINT uq_mkyshoqo UNIQUE (code),
  CONSTRAINT fk_czwvplpn FOREIGN KEY (parent_region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS ix_oplurktf
  ON core.region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS core.species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_vjlybvfa PRIMARY KEY (species_type_id),
  CONSTRAINT uq_gctslywg UNIQUE (code)
);
INSERT INTO core.species_type (species_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (species_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.dormitory (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country CHARACTER VARYING(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME WITHOUT TIME ZONE NOT NULL,
  check_out TIME WITHOUT TIME ZONE NOT NULL,
  city_tax NUMERIC(10,2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL,

  CONSTRAINT pk_urpuwojh PRIMARY KEY (dormitory_id),
  CONSTRAINT uq_ivjxbpoj UNIQUE (code),
  CONSTRAINT fk_hemmicsd FOREIGN KEY (region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_injmsxfq
  ON core.dormitory (region_id)
  WHERE region_id IS NOT NULL;
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;
CREATE OR REPLACE FUNCTION desk.immutable_unaccent(value TEXT)
RETURNS TEXT
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
STRICT
RETURN public.unaccent('public.unaccent', value);
COMMENT ON FUNCTION desk.immutable_unaccent(TEXT) IS 'unaccent dictionary is pinned to public.unaccent';
CREATE TABLE IF NOT EXISTS desk.guest (
  guest_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  public_id UUID NOT NULL DEFAULT uuidv7(),
  email TEXT NOT NULL,
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL,
  full_name TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL,
  species_type_id INTEGER NOT NULL DEFAULT 1,
  phone TEXT,
  country CHARACTER VARYING(2),
  birth_date DATE,
  loyalty_tier_type_id INTEGER NOT NULL DEFAULT 1,
  peanut_points BIGINT NOT NULL DEFAULT 0,
  preferences JSONB NOT NULL,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),

  CONSTRAINT pk_wseermiz PRIMARY KEY (guest_id),
  CONSTRAINT uq_euqhjqyj UNIQUE (email),
  CONSTRAINT uq_nrhxillz UNIQUE (public_id),
  CONSTRAINT fk_gxlavurt FOREIGN KEY (loyalty_tier_type_id)
    REFERENCES core.loyalty_tier_type (loyalty_tier_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_tfsdyncw FOREIGN KEY (species_type_id)
    REFERENCES core.species_type (species_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_ebqgezgc
  ON desk.guest (species_type_id);
CREATE INDEX IF NOT EXISTS ix_hlopfaiy
  ON desk.guest (last_name, guest_id);
CREATE INDEX IF NOT EXISTS ix_rgcvnxex
  ON desk.guest USING gin ((desk.immutable_unaccent(last_name)) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS ix_zklspgrt
  ON desk.guest (loyalty_tier_type_id);
CREATE TABLE IF NOT EXISTS desk.booking (
  booking_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  primary_guest_id BIGINT NOT NULL,
  booking_status_type_id INTEGER NOT NULL DEFAULT 2,
  booking_channel_type_id INTEGER NOT NULL DEFAULT 1,
  stay DATERANGE NOT NULL,
  reference_code TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),

  CONSTRAINT pk_pqoixbdn PRIMARY KEY (booking_id),
  CONSTRAINT uq_jdwdrdoy UNIQUE (reference_code),
  CONSTRAINT fk_ehvcwbxj FOREIGN KEY (booking_status_type_id)
    REFERENCES core.booking_status_type (booking_status_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_kmdrxfhm FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_txdzmfwe FOREIGN KEY (primary_guest_id)
    REFERENCES desk.guest (guest_id) ON DELETE RESTRICT,
  CONSTRAINT fk_yvntgxmo FOREIGN KEY (booking_channel_type_id)
    REFERENCES core.booking_channel_type (booking_channel_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_anoydxhl
  ON desk.booking (primary_guest_id);
CREATE INDEX IF NOT EXISTS ix_mlojkudg
  ON desk.booking (booking_status_type_id);
CREATE INDEX IF NOT EXISTS ix_tzapozhe
  ON desk.booking (booking_channel_type_id);
CREATE INDEX IF NOT EXISTS ix_ypybwupj
  ON desk.booking (dormitory_id);
COMMENT ON TABLE desk.guest IS 'Registered elephant guests across all dormitories.';
COMMENT ON COLUMN desk.guest.email IS 'Primary contact email for booking confirmations.';
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
COMMIT;

-- … 433 more statements in examples/__wire__/mig_locks_pgbouncer_recovery.sql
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
> Lower `lease_seconds=30` on `pgm.sync_schema()` or `pgm.upgrade_schema()` when running short-lived CI jobs so an interrupted runner releases its lease rapidly without manual SQL cleanup.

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
