# Chapter 5 — Hard Hats, Locks & Power Cuts

<!-- dorm:hero -->
**Act II · Chapter 5** · 🕛 Year 2 · Summer · 02:15 · ⏱ 10 min read · 🥜🥜🥜🥜◌

`lock_timeout / lock_retries` · `MigrationLockError` · `PgBouncer leases` · `invalid_indexes` · `unvalidated_constraints`

▶ Run it yourself: [`examples/151_mig_locks_pgbouncer_recovery.py`](../../examples/151_mig_locks_pgbouncer_recovery.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Year 2 · Summer, 02:15. A nightly report is holding a read lock on `dorm_tag`, Rocco's PgBouncer is juggling Porto's transactions, and someone just tripped over a server rack cable halfway through `CREATE UNIQUE INDEX CONCURRENTLY`.*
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
```python title="examples/151_mig_locks_pgbouncer_recovery.py · recover_invalid_index_and_constraint" hl_lines="24 39 41 47 54"
async def recover_invalid_index_and_constraint(pool: pg.Pool) -> None:
    await pgm.sync_schema(pool, (V1.DormTag,), version="0001_init", name="init_tags")
    await pool.execute(
        pg.insert_many(
            V1.DormTag,
            [
                V1.DormTag(slug="quiet", label="Quiet Wing"),
                V1.DormTag(slug="quiet", label="Duplicate Wing"),
            ],
        )
    )

    # Simulate an interrupted CREATE UNIQUE INDEX CONCURRENTLY (leaves indisvalid = false).
    try:
        await pgm.apply_ddl(
            pool,
            pgm.create_index(
                V1.DormTag, V1.DormTag.slug, name="idx_dorm_tag_slug_bad", unique=True
            ),
            online=True,
        )
    except pg.UniqueViolationError:
        print("concurrent index failed on duplicate rows (left INVALID)")
        # => concurrent index failed on duplicate rows (left INVALID)

    # Simulate a crash right after step 0 of NOT NULL NOT VALID (leaves convalidated = false).
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)
    nn_plan = pgm.compile_plan(
        [pgm.set_not_null(V1.DormTag.label, constraint_name="dorm_tag_label_not_null")],
        schema=schema_name,
        online=True,
    )
    await pgm.execute_step(pool, nn_plan.steps[0])

    # check_drift() detects BOTH broken catalog artifacts immediately!
    drift = await pgm.check_drift(pool, tables=(V1.DormTag,))
    print(f"invalid_indexes={drift.invalid_indexes}")
    # => invalid_indexes=(('dorm_tag', 'idx_dorm_tag_slug_bad'),)
    print(f"unvalidated_constraints={drift.unvalidated_constraints}")
    # => unvalidated_constraints=(('dorm_tag', 'dorm_tag_label_not_null'),)

    # Fix duplicate data, then plan + sync: pgdorm drops the invalid index and validates NOT NULL!
    await pool.execute(pg.delete(V1.DormTag).where(V1.DormTag.dorm_tag_id == 2))
    plan = await pgm.plan_migration(pool, (V2.DormTag,), version="0002_recover", name="recover")
    print(f"recovery ops: {[op.op_kind for op in plan.ops]}")
    # => recovery ops: ['drop_index', 'validate_constraint']

    await pgm.sync_schema(
        pool, (V2.DormTag,), version="0002_recover", name="recover", allow_drift=True
    )
    clean = await pgm.check_drift(pool, tables=(V2.DormTag,))
    print(f"recovered in_sync={clean.in_sync} invalid={clean.invalid_indexes}")
    # => recovered in_sync=True invalid=()
```
<!-- /dorm:code -->

## 2. PgBouncer-safe lease locks & expired-lease reclaim

Behind Rocco's PgBouncer (`pool_mode=pg.enums.PoolMode.TRANSACTION`), session-scoped advisory locks (`pg_advisory_lock`) are forbidden because backend connections rotate after every transaction. `pgdorm.migrate` combines short transaction-scoped `pg_advisory_xact_lock` checks with a durable **lease row** (`status=RUNNING`, `locked_by`, `lease_expires_at`) inside `_pgdorm.migration`:

<!-- dorm:code mig_locks_pgbouncer_recovery#pgbouncer_lease_lock_and_reclaim -->
```python title="examples/151_mig_locks_pgbouncer_recovery.py · pgbouncer_lease_lock_and_reclaim" hl_lines="27 41"
async def pgbouncer_lease_lock_and_reclaim(pool: pg.Pool) -> None:
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)

    # Another runner behind PgBouncer holds an active RUNNING lease in _pgdorm.migration.
    await pool.execute(
        pg.insert(pgm.MigrationRecord).values(
            pgm.MigrationRecord(
                target_schema=schema_name,
                version="0003_active_lease",
                name="other_runner",
                migration_mode_id=pgm.MigrationModeEnum.SYNC,
                migration_status_id=pgm.MigrationStatusEnum.RUNNING,
                checksum="lease-demo",
                ops_json=[],
                schema_snapshot={},
                locked_by="porto-pod-2:412",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    )

    try:
        await pgm.sync_schema(pool, (V3.DormTag,), version="0003_contend")
    except pgm.MigrationLockError:
        print("blocked by active PgBouncer-safe lease: MigrationLockError")
        # => blocked by active PgBouncer-safe lease: MigrationLockError

    # Once the crashed runner's lease expires, sync_schema reclaims it and completes cleanly!
    await pool.execute(
        pg.update(pgm.MigrationRecord)
        .set(lease_expires_at=datetime.now(UTC) - timedelta(minutes=5))
        .where(
            (pgm.MigrationRecord.target_schema == schema_name)
            & (pgm.MigrationRecord.version == "0003_active_lease")
        )
    )
    rec = await pgm.sync_schema(pool, (V3.DormTag,), version="0003_reclaimed", name="add_color")
    assert rec is not None
    print(f"lease reclaimed -> {rec.version} status={rec.migration_status_id.name}")
    # => lease reclaimed -> 0003_reclaimed status=APPLIED
```
<!-- /dorm:code -->

## 3. Lock-timeout fast-fail, retries & per-step failure audit

Every DDL transaction sets `SET LOCAL lock_timeout` and `SET LOCAL statement_timeout`. When a live query holds a conflicting lock, `sync_schema()` / `upgrade_schema()` aborts within `lock_timeout` (releasing its place in the lock queue so normal traffic flows!), sleeps `lock_retry_delay`, and retries up to `lock_retries` times before raising `pgm.MigrationLockError`:

<!-- dorm:test-code tests/integration/migrations/test_locks_and_recovery.py#test_lock_timeout_fast_fail_and_retry_recovery -->
```python title="tests/integration/migrations/test_locks_and_recovery.py · test_lock_timeout_fast_fail_and_retry_recovery"
async def test_lock_timeout_fast_fail_and_retry_recovery(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    await pgm.sync_schema(pg_db, (Account,), version="0001")

    class _VAdd:
        class Account(pg.Table):
            account_id: pg.Col[int] = pg.pk(default=pg.identity())
            email: pg.Col[Annotated[str, pg.MaxLen(length=120)]] = pg.col(unique=True)
            full_name: pg.Col[str] = pg.col()
            active: pg.Col[bool] = pg.col(default=True)
            created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)
            bio: pg.Col[str | None] = pg.col(default=None)

    AccountAdd = _VAdd.Account

    blocker_pool = await pg.Pool.connect(
        pg_info.dsn, max_size=2, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        async with blocker_pool.transaction() as btx:
            await btx.all(pg.select(Account))
            with pytest.raises(pgm.MigrationLockError):
                await pgm.sync_schema(
                    pg_db,
                    (AccountAdd,),
                    version="0002_blocked",
                    lock_timeout="100ms",
                    lock_retries=1,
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
            version="0002_retried",
            lock_timeout="50ms",
            lock_retries=5,
            lock_retry_delay=0.08,
        )
        await asyncio.gather(task, rel_task)
        assert rec is not None
        assert rec.migration_status_id is pgm.MigrationStatusEnum.APPLIED
    finally:
        await blocker_pool.close()
```
<!-- /dorm:test-code -->

And if an autocommit step fails halfway through a multi-step `Migration`, `_pgdorm.migration_step` records which steps succeeded (`APPLIED`) and which step failed (`FAILED`) alongside `error_detail` and a `STEP_FAIL` event:

<!-- dorm:test-code tests/integration/migrations/test_locks_and_recovery.py#test_partial_failure_step_audit_and_clean_retry -->
```python title="tests/integration/migrations/test_locks_and_recovery.py · test_partial_failure_step_audit_and_clean_retry"
async def test_partial_failure_step_audit_and_clean_retry(pg_db: TestDB) -> None:
    await pgm.sync_schema(pg_db, (Account,), version="0001")
    await pg_db.execute(
        pg.insert_many(
            Account,
            [
                Account(email="dup1@example.com", full_name="Dup"),
                Account(email="dup2@example.com", full_name="Dup"),
            ],
        )
    )

    m_fail = pgm.Migration(
        version="0002",
        name="partial_fail",
        ops=(
            pgm.AddColumn(
                table="account",
                column=pgm.ColumnSnapshot(name="good_col", pg_type="text", nullable=True),
            ),
            pgm.create_index(Account, Account.full_name, name="idx_dup_fail", unique=True),
        ),
    )

    with pytest.raises(pg.PostgresError):
        await pgm.upgrade_schema(pg_db, [m_fail])

    hist = await pgm.migration_history(pg_db)
    failed = hist[-1]
    assert failed.migration_status_id is pgm.MigrationStatusEnum.FAILED
    assert failed.error_detail is not None
    steps = await pgm.migration_steps(pg_db, migration_id=failed.migration_id)
    assert len(steps) == 2
    assert steps[0].migration_status_id is pgm.MigrationStatusEnum.APPLIED
    assert steps[1].migration_status_id is pgm.MigrationStatusEnum.FAILED
    events = await pgm.migration_events(pg_db, migration_id=failed.migration_id)
    assert any(e.migration_event_type_id is pgm.MigrationEventTypeEnum.STEP_FAIL for e in events)

    m_fixed = pgm.Migration(
        version="0002",
        name="partial_fail",
        ops=(pgm.analyze_table(Account),),
    )
    applied = await pgm.upgrade_schema(pg_db, [m_fixed])
    assert len(applied) == 1
    assert applied[0].migration_status_id is pgm.MigrationStatusEnum.APPLIED
```
<!-- /dorm:test-code -->

## What PostgreSQL actually received

<!-- dorm:wire mig_locks_pgbouncer_recovery -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 241 statements in 118 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC;

-- ── round trip 2 ──
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2;
-- → 1 row

-- ── round trip 3 ──
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3;

-- ── round trip 4 ──
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC;

-- ── round trip 5 ──
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2;
-- → 1 row

-- ── round trip 6 ──
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3;

-- ── round trip 7 · 2 statements pipelined ──
BEGIN;
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row

-- ── round trip 8 ──
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1;
-- → 1 row

-- ── round trip 9 ──
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC;
-- → 8 rows

-- ── round trip 10 · 12 statements pipelined ──
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC;
-- → 46 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1);
-- → 3 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC;
-- → 54 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC;
-- → 17 rows
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1);
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4));
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC;
-- → 3 rows
SELECT "migration_mode_type_id", "code"
FROM "_pgdorm"."migration_mode_type"
ORDER BY "migration_mode_type_id" ASC;
-- → 3 rows
SELECT "migration_status_type_id", "code"
FROM "_pgdorm"."migration_status_type"
ORDER BY "migration_status_type_id" ASC;
-- → 4 rows
SELECT "migration_event_type_id", "code"
FROM "_pgdorm"."migration_event_type"
ORDER BY "migration_event_type_id" ASC;
-- → 7 rows
SELECT "hazard_level_type_id", "code"
FROM "_pgdorm"."hazard_level_type"
ORDER BY "hazard_level_type_id" ASC;
-- → 4 rows
SELECT "lock_mode_type_id", "code"
FROM "_pgdorm"."lock_mode_type"
ORDER BY "lock_mode_type_id" ASC;
-- → 5 rows

-- ── round trip 11 ──
DROP INDEX IF EXISTS "_pgdorm"."ix_keivrgpc";

-- ── round trip 12 ──
DROP INDEX IF EXISTS "_pgdorm"."ix_nyynhort";

-- ── round trip 13 ──
CREATE UNIQUE INDEX IF NOT EXISTS "ix_keivrgpc" ON "_pgdorm"."migration" ("target_schema") WHERE parent_version IS NULL AND migration_status_id = 2;

-- ── round trip 14 ──
CREATE UNIQUE INDEX IF NOT EXISTS "ix_nyynhort" ON "_pgdorm"."migration" ("target_schema", "parent_version") WHERE parent_version IS NOT NULL AND migration_status_id = 2;

-- ── round trip 15 ──
COMMIT;

-- ── round trip 16 ──
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6;

-- ── round trip 17 ──
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail";
-- → 1 row

-- ── round trip 18 ──
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected

-- ── round trip 19 · 4 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, true);
-- → 1 row
SELECT set_config($1, $2, true);
-- → 1 row
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row

-- ── round trip 20 ──
CREATE TABLE IF NOT EXISTS "dorm_tag" ("dorm_tag_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "slug" TEXT NOT NULL, "label" TEXT, CONSTRAINT "pk_gnicqzuu" PRIMARY KEY ("dorm_tag_id"));

-- ── round trip 21 ──
COMMIT;

-- ── round trip 22 ──
INSERT INTO "_pgdorm"."migration_step" ("migration_id", "step_index", "op_kind", "target_table", "sql_text", "lock_mode_id", "hazard_level_id", "transactional", "migration_status_id", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11);
-- → 1 affected

-- ── round trip 23 ──
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected

-- ── round trip 24 ──
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC;
-- → 1 row

-- ── round trip 25 · 7 statements pipelined ──
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC;
-- → 3 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1);
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC;
-- → 3 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC;
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1);
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4));
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC;
-- → 3 rows

-- … 195 more statements in examples/__wire__/mig_locks_pgbouncer_recovery.sql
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
| [← Chapter 4 · Moving Elephants Mid-Renovation](04_backfills_expand_contract.md) | [Act III · The Whole Estate →](act3/index.md) |
<!-- /dorm:nav -->
