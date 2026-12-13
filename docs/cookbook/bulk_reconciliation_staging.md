# 1-RTT Bulk Reconciliation, Staging & NOT ENFORCED

**Problem:** An external OTA partner delivers a nightly batch of guest updates and newcomer registrations. You need to reconcile the batch into `Guest` in a single round trip without N+1 queries, clamp loyalty point adjustments between bounds, hydrate `MERGE ... RETURNING` deltas straight into typed Pydantic models, upsert a batch audit watermark, and promote a `NOT ENFORCED` foreign key once data hygiene is confirmed.

---

## Architecture at a glance

- **`temp=True` + `pipe.stage(..., index_on=..., analyze=True)`** streams the batch into an ephemeral `pg_temp` table via `UNNEST(...) WITH ORDINALITY`, indexes the join key, runs `ANALYZE`, and fuses the `MERGE` and `COMMIT` into **1 RTT**.
- **`pg.least` & `pg.greatest`** clamp point balances inside SQL before hydration into **`ReconciliationDelta` (`BaseModel`)** via `.into(ReconciliationDelta)`.
- **`pg.Assign` & `pg.excluded`** express type-checked `ON CONFLICT DO UPDATE` high-water-mark updates on `ReconciliationBatch`.
- **`Check(..., enforced=False)` & `AlterConstraintEnforced`** defer constraint enforcement during ingestion and promote the foreign key to `ENFORCED` once verified.

---

## 1. Stage, merge, and hydrate Pydantic deltas in 1 RTT

<!-- dorm:code cookbook_bulk_reconciliation_staging#reconcile_guest_feed -->
```python title="examples/cookbook_bulk_reconciliation_staging.py · reconcile_guest_feed" hl_lines="60 63 64 66"
async def reconcile_guest_feed(pool: pg.Pool) -> int:
    # Build the inbound OTA batch and stage it for 1-RTT MERGE + point clamping.
    feed_rows = [
        StageGuestFeed(
            email="jumbo@savanna.org",
            first_name="Jumbo",
            last_name="Kalahari-Okavango",
            species_type_id=Species.SAVANNA,
            country="BW",
            peanut_points=1500,
        ),
        StageGuestFeed(
            email="nala@serengeti.org",
            first_name="Nala",
            last_name="Serengeti",
            species_type_id=Species.SAVANNA,
            country="TZ",
            peanut_points=250,
        ),
    ]

    # Hydrate MERGE ... RETURNING deltas directly into typed ReconciliationDelta Pydantic models.
    merge_stmt = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(
            last_name=StageGuestFeed.last_name,
            peanut_points=StageGuestFeed.peanut_points,
        )
        .when_not_matched_insert(by_name=True)
        .returning(
            pg.merge_action(),
            Guest.email,
            pg.old(Guest.last_name),
            pg.new(Guest.peanut_points),
        )
        .into(ReconciliationDelta)
        .tag("cookbook.reconcile_guest_feed")
    )

    # Clamp all guest peanut_points to [0, 1000] with least/greatest in the same 1-RTT pipeline.
    clamp_stmt = (
        pg.update(Guest)
        .set(peanut_points=pg.least(pg.greatest(Guest.peanut_points, pg.lit(0)), pg.lit(1000)))
        .where(Guest.peanut_points > 1000)
        .returning(Guest.email, Guest.peanut_points)
    )

    # Fuse pg_temp staging (TEMP + UNNEST + INDEX + ANALYZE), MERGE, clamp, and COMMIT into 1 RTT.
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(StageGuestFeed, feed_rows, index_on=(StageGuestFeed.email,), analyze=True)
        h_deltas = pipe.add(merge_stmt)
        h_clamped = pipe.add(clamp_stmt)

    deltas = sorted(h_deltas.all(), key=lambda d: d.email)
    clamped = h_clamped.all()
    assert tr.rtts == 1
    print(f"reconciled {len(deltas)} rows in {tr.rtts} RTT ({tr.statement_count} stmts):")
    # => reconciled 2 rows in 1 RTT (8 stmts):
    for d in deltas:
        print(f"  {d.merge_action} {d.email}: prev_last={d.last_name} pts={d.peanut_points}")
        # =>   UPDATE jumbo@savanna.org: prev_last=Kalahari pts=1500
        # =>   INSERT nala@serengeti.org: prev_last=None pts=250
    print(f"clamped over-cap guests: {[(email, pts) for email, pts in clamped]}")
    # => clamped over-cap guests: [('jumbo@savanna.org', 1000)]
    return len(deltas)
```
<!-- /dorm:code -->

---

## 2. Upsert the batch watermark and promote the NOT ENFORCED FK

<!-- dorm:code cookbook_bulk_reconciliation_staging#record_batch_and_enforce_fk -->
```python title="examples/cookbook_bulk_reconciliation_staging.py · record_batch_and_enforce_fk" hl_lines="24 56"
async def record_batch_and_enforce_fk(pool: pg.Pool, dorm: Dormitory, processed_rows: int) -> None:
    # Upsert the batch audit row with typed Assign, excluded, and greatest for a high-water mark.
    keep_high_water: pg.Assign = ReconciliationBatch.row_count.to(
        pg.greatest(
            ReconciliationBatch.row_count,
            pg.excluded(ReconciliationBatch.row_count),
        )
    )
    batch_code = f"OTA-{date(2026, 9, 1).isoformat()}"
    upsert_q = (
        pg.insert(ReconciliationBatch)
        .values(
            ReconciliationBatch(
                dormitory_id=dorm.dormitory_id,
                batch_code=batch_code,
                row_count=processed_rows,
            )
        )
        .on_conflict_do_update(ReconciliationBatch.batch_code, assignments=(keep_high_water,))
        .returning(ReconciliationBatch.batch_code, ReconciliationBatch.row_count)
    )
    code, count = await pool.one(upsert_q)
    print(f"batch recorded: {code} rows={count}")
    # => batch recorded: OTA-2026-09-01 rows=2

    # Promote the PG 18 NOT ENFORCED foreign key to ENFORCED once the batch is verified clean.
    desired = pgm.snapshot_from_tables(ReconciliationBatch, schema="desk")
    fk_name = desired.tables["reconciliation_batch"].foreign_keys[0].name
    enforce_mig = pgm.Migration(
        version="20260901_aaaaaa",
        title="enforce_reconciliation_batch_fk",
        ops=(
            pgm.AlterConstraintEnforced(table="reconciliation_batch", name=fk_name, enforced=True),
        ),
    )
    await pgm.upgrade_schema(
        pool,
        (enforce_mig,),
        schema="desk",
        policy=pgm.MigrationPolicy(schemas=("core", "desk", "ops")),
    )

    # Confirm the promoted FK now rejects orphan dormitory_id references.
    try:
        await pool.execute(
            pg.insert(ReconciliationBatch).values(
                ReconciliationBatch(
                    dormitory_id=999_999,
                    batch_code="OTA-ORPHAN",
                    row_count=1,
                )
            )
        )
    except pg.ForeignKeyViolationError as exc:
        print(f"enforced FK rejected orphan batch: {exc.sqlstate}")
        # => enforced FK rejected orphan batch: 23503
```
<!-- /dorm:code -->

**Key takeaways**

- Staging rows into `pg_temp` with `index_on=(StageGuestFeed.email,)` and `analyze=True` lets PostgreSQL choose a clean join plan for `MERGE` while keeping the entire transaction in 1 RTT.
- Promoting a `NOT ENFORCED` foreign key with `AlterConstraintEnforced(..., enforced=True)` validates existing rows and enforces referential integrity for all future writes.

---

## Live wire transcript

<!-- dorm:wire cookbook_bulk_reconciliation_staging -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 42 statements in 11 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 8 statements pipelined ──
BEGIN;
CREATE TEMP TABLE IF NOT EXISTS stage_guest_feed (
  email TEXT NOT NULL,
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL,
  species_type_id INTEGER NOT NULL,
  country TEXT,
  loyalty_tier_type_id INTEGER NOT NULL DEFAULT 1,
  peanut_points BIGINT NOT NULL DEFAULT 0,
  preferences JSONB NOT NULL,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false
) ON COMMIT DROP;
INSERT INTO pg_temp.stage_guest_feed (email, first_name, last_name, species_type_id, country, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, ord)
ORDER BY u.ord;
-- → 2 affected
CREATE INDEX IF NOT EXISTS idx_stage_guest_feed_email
  ON pg_temp.stage_guest_feed (email);
ANALYZE pg_temp.stage_guest_feed;
MERGE INTO desk.guest AS t
USING pg_temp.stage_guest_feed AS s
ON t.email = s.email
WHEN MATCHED THEN
  UPDATE SET
    last_name = s.last_name,
    peanut_points = s.peanut_points
WHEN NOT MATCHED THEN
  INSERT (email, first_name, last_name, species_type_id, country, loyalty_tier_type_id, peanut_points, preferences, marketing_opt_in)
  VALUES (s.email, s.first_name, s.last_name, s.species_type_id, s.country, s.loyalty_tier_type_id, s.peanut_points, s.preferences, s.marketing_opt_in)
RETURNING
  merge_action(),
  t.email,
  OLD.last_name,
  NEW.peanut_points
/* op:cookbook.reconcile_guest_feed */;
-- → 2 rows
UPDATE desk.guest
SET peanut_points = least(greatest(peanut_points, $1), $2)
WHERE peanut_points > $3
RETURNING email, peanut_points;
-- → 1 row
COMMIT;

-- ── round trip 2 ──
INSERT INTO desk.reconciliation_batch (dormitory_id, batch_code, row_count)
VALUES ($1, $2, $3)
ON CONFLICT (batch_code) DO UPDATE SET row_count = greatest(reconciliation_batch.row_count, EXCLUDED.row_count)
RETURNING batch_code, row_count;
-- → 1 row

-- ── round trip 3 ──
SELECT migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = ANY($2)
ORDER BY migration_id ASC;

-- ── round trip 4 ──
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
-- → 8 rows

-- ── round trip 5 ──
SELECT conname, conrelid, confrelid
FROM pg_catalog.pg_constraint
WHERE contype = $1 AND conparentid = $2 AND (conrelid = ANY($3) OR confrelid = ANY($4))
ORDER BY conname ASC;
-- → 7 rows

-- ── round trip 6 · 3 statements pipelined ──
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

-- ── round trip 7 · 8 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, true);
-- → 1 row
SELECT set_config($1, $2, true);
-- → 1 row
SELECT cast(CASE WHEN pg_try_advisory_xact_lock(hashtext($1)) AND pg_try_advisory_xact_lock(hashtext($2)) AND pg_try_advisory_xact_lock(hashtext($3)) THEN $4 ELSE $5 END AS INTEGER);
-- → 1 row
ALTER TABLE desk.reconciliation_batch
  ALTER CONSTRAINT fk_itmiqxck ENFORCED;
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
COMMIT;

-- ── round trip 8 · 6 statements pipelined ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;
-- → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
-- → 8 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_catalog.pg_get_viewdef(pg_class.oid)
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
SELECT pg_namespace.nspname, pg_proc.proname, pg_catalog.pg_get_function_identity_arguments(pg_proc.oid), pg_catalog.pg_get_functiondef(pg_proc.oid)
FROM pg_catalog.pg_proc
JOIN pg_catalog.pg_namespace ON pg_proc.pronamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_proc.prokind = ANY($2) AND NOT EXISTS (
  SELECT 1
  FROM pg_catalog.pg_depend AS ext_proc_dep
  WHERE ext_proc_dep.objid = pg_proc.oid AND ext_proc_dep.deptype = $3
)
ORDER BY pg_namespace.nspname ASC, pg_proc.proname ASC, pg_proc.oid ASC;
-- → 1 row
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1;
-- → 354 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 5 rows

-- ── round trip 9 · 10 statements pipelined ──
SELECT attrelid, attnum, attname, pg_catalog.format_type(atttypid, atttypmod), attnotnull, attidentity, attgenerated, atttypid, attndims, pg_catalog.col_description(attrelid, attnum)
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC;
-- → 49 rows
SELECT oid, pg_catalog.obj_description(oid, $1)
FROM pg_catalog.pg_class
WHERE oid = ANY($2);
-- → 8 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 11 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 71 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 18 rows
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1);
SELECT view_nsp.nspname, view_cls.relname, view_cls.relkind, pg_depend.refobjid, pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3);
SELECT pg_type.oid, pg_namespace.nspname
FROM pg_catalog.pg_type
JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
WHERE pg_namespace.nspname <> $1;
-- → 200 rows
SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC;
SELECT tgrelid, tgname, pg_catalog.pg_get_triggerdef(oid)
FROM pg_catalog.pg_trigger
WHERE tgrelid = ANY($1) AND tgisinternal = $2
ORDER BY tgrelid ASC, tgname ASC;

-- ── round trip 10 · 2 statements pipelined ──
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  schema_snapshot = $2,
  after_snapshot_hash = $3,
  locked_by = $4,
  lease_expires_at = $5,
  finished_at = $6,
  duration_ms = $7
WHERE migration_id = $8
RETURNING migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected

-- … 1 more statements in examples/__wire__/cookbook_bulk_reconciliation_staging.sql
```

</details>
<!-- /dorm:wire -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Occupancy Gaps & Percentiles](occupancy_gaps_and_windows.md) | [Optimistic Concurrency & Algebra →](optimistic_concurrency_and_algebra.md) |
<!-- /dorm:nav -->
