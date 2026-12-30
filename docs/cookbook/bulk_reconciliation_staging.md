# 1-RTT Bulk Reconciliation, Staging & NOT ENFORCED

**Problem:** An external OTA partner delivers a nightly batch of guest updates and newcomer registrations. You need to reconcile the batch into `Guest` in a single round trip without N+1 queries, clamp loyalty point adjustments between bounds, hydrate `MERGE ... RETURNING` deltas straight into typed Pydantic models, upsert a batch audit watermark, and promote a `NOT ENFORCED` foreign key once data hygiene is confirmed.

---

## Architecture at a glance

- **`temp=pgd.enums.OnCommit.DROP` + `pipe.stage(..., pgd.StageOptions(index_on=..., analyze=True))`** streams the batch into an ephemeral `pg_temp` table via `UNNEST(...) WITH ORDINALITY`, indexes the join key, runs `ANALYZE`, and fuses the `MERGE` and `COMMIT` into **1 RTT**.
- **`pgd.fn.least` & `pgd.fn.greatest`** clamp point balances inside SQL before hydration into **`ReconciliationDelta` (`BaseModel`)** via `.into(ReconciliationDelta)`.
- **`pgt.Assign` & `pgd.excluded`** express type-checked `ON CONFLICT DO UPDATE` high-water-mark updates on `ReconciliationBatch`.
- **`pgd.FkOptions(enforced=False)` & `AlterConstraintEnforced`** defer foreign-key enforcement during ingestion and promote the constraint to `ENFORCED` once verified.

---

## 1. Stage, merge, and hydrate Pydantic deltas in 1 RTT

<!-- dorm:code cookbook_bulk_reconciliation_staging#reconcile_guest_feed -->
```python title="examples/cookbook_bulk_reconciliation_staging.py · reconcile_guest_feed" hl_lines="68 71 72 74"
async def reconcile_guest_feed(pool: pgd.Pool) -> int:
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
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(
            last_name=StageGuestFeed.last_name,
            peanut_points=StageGuestFeed.peanut_points,
        )
        .when_not_matched_insert(by_name=True)
        .returning(
            pgd.fn.merge_action(),
            Guest.email,
            pgd.old(Guest.last_name),
            pgd.new(Guest.peanut_points),
        )
        .into(ReconciliationDelta)
        .tag("cookbook.reconcile_guest_feed")
    )

    # Clamp all guest peanut_points to [0, 1000] with least/greatest in the same 1-RTT pipeline.
    clamp_stmt = (
        pgd.update(Guest)
        .set(
            peanut_points=pgd.fn.least(
                pgd.fn.greatest(Guest.peanut_points, pgd.lit(0)), pgd.lit(1000)
            )
        )
        .where(Guest.peanut_points > 1000)
        .returning(Guest.email, Guest.peanut_points)
    )

    # Fuse pg_temp staging (TEMP + UNNEST + INDEX + ANALYZE), MERGE, clamp, and COMMIT into 1 RTT.
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(
            StageGuestFeed,
            feed_rows,
            pgd.StageOptions(index_on=(StageGuestFeed.email,), analyze=True),
        )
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
```python title="examples/cookbook_bulk_reconciliation_staging.py · record_batch_and_enforce_fk" hl_lines="24 54"
async def record_batch_and_enforce_fk(pool: pgd.Pool, dorm: Dormitory, processed_rows: int) -> None:
    # Upsert the batch audit row with typed Assign, excluded, and greatest for a high-water mark.
    keep_high_water: pgt.Assign[ReconciliationBatch] = ReconciliationBatch.row_count.to(
        pgd.fn.greatest(
            ReconciliationBatch.row_count,
            pgd.excluded(ReconciliationBatch.row_count),
        )
    )
    batch_code = f"OTA-{date(2026, 9, 1).isoformat()}"
    upsert_q = (
        pgd.insert(ReconciliationBatch)
        .values(
            ReconciliationBatch(
                dormitory_id=dorm.dormitory_id,
                batch_code=batch_code,
                row_count=processed_rows,
            )
        )
        .on_conflict_do_update(ReconciliationBatch.batch_code, assignments=keep_high_water)
        .returning(ReconciliationBatch.batch_code, ReconciliationBatch.row_count)
    )
    code, count = await pool.one(upsert_q)
    print(f"batch recorded: {code} rows={count}")
    # => batch recorded: OTA-2026-09-01 rows=2

    # Promote the PG 18 NOT ENFORCED foreign key to ENFORCED once the batch is verified clean.
    desired = pgdm.snapshot_from_tables(ReconciliationBatch, schema="desk")
    fk_name = desired.tables["reconciliation_batch"].foreign_keys[0].name
    enforce_mig = pgdm.Migration(
        version="20260901_aaaaaa",
        title="enforce_reconciliation_batch_fk",
        ops=(pgdm.AlterConstraintEnforced(table=ReconciliationBatch, name=fk_name, enforced=True),),
    )
    await pgdm.upgrade_schema(
        pool,
        (enforce_mig,),
        schema="desk",
        policy=pgdm.MigrationPolicy(schemas=("core", "desk", "ops")),
    )

    # Confirm the promoted FK now rejects orphan dormitory_id references.
    try:
        await pool.execute(
            pgd.insert(ReconciliationBatch).values(
                ReconciliationBatch(
                    dormitory_id=999_999,
                    batch_code="OTA-ORPHAN",
                    row_count=1,
                )
            )
        )
    except pgd.errors.ForeignKeyViolationError as exc:
        print(f"enforced FK rejected orphan batch: {exc.sqlstate}")
        # => enforced FK rejected orphan batch: 23503
```
<!-- /dorm:code -->

**Key takeaways**

- Staging rows into `pg_temp` with `pgd.StageOptions(index_on=(StageGuestFeed.email,), analyze=True)` lets PostgreSQL choose a clean join plan for `MERGE` while keeping the entire transaction in 1 RTT.
- Promoting a `NOT ENFORCED` foreign key with `AlterConstraintEnforced(..., enforced=True)` validates existing rows and enforces referential integrity for all future writes.

---

## Live wire transcript

<!-- dorm:wire cookbook_bulk_reconciliation_staging -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 39 statements in 9 round trips (captured live on PostgreSQL)</summary>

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
  reinforced_floor BOOLEAN NOT NULL DEFAULT false,
  extra_peanuts BOOLEAN NOT NULL DEFAULT false,
  mud_bath_access BOOLEAN NOT NULL DEFAULT false,
  pillow TEXT,
  marketing_opt_in BOOLEAN NOT NULL DEFAULT false
) ON COMMIT DROP;
INSERT INTO pg_temp.stage_guest_feed (email, first_name, last_name, species_type_id, country, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10, u.c11
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, c11, ord)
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
  INSERT (email, first_name, last_name, species_type_id, country, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in)
  VALUES (s.email, s.first_name, s.last_name, s.species_type_id, s.country, s.loyalty_tier_type_id, s.peanut_points, s.reinforced_floor, s.extra_peanuts, s.mud_bath_access, s.pillow, s.marketing_opt_in)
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

-- ── round trip 3 · 3 statements pipelined ──
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = now(),
  locked_by = $2,
  lease_expires_at = $3,
  error_detail = $4
WHERE target_schema = $5 AND migration_status_type_id = $6 AND lease_expires_at < now()
RETURNING migration_record_id, backend_pid, backend_start;
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1
ORDER BY migration_record_id ASC;
SELECT src_ns.nspname, src_cls.relname, pg_constraint.conname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1;
-- → 15 rows

-- ── round trip 4 · 3 statements pipelined ──
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = now(),
  locked_by = $2,
  lease_expires_at = $3,
  error_detail = $4
WHERE target_schema = $5 AND migration_status_type_id = $6 AND lease_expires_at < now()
RETURNING migration_record_id, backend_pid, backend_start;
INSERT INTO _pgdm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, now() + $14, pg_backend_pid(), (
  SELECT pg_stat_activity.backend_start
  FROM pg_catalog.pg_stat_activity
  WHERE pg_stat_activity.pid = pg_backend_pid()
), $15, $16, $17)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence($1, $2)), $3, $4, $5, $6);
-- → 1 affected

-- ── round trip 5 · 6 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11)), pg_advisory_xact_lock(hashtext($12));
-- → 1 row
ALTER TABLE desk.reconciliation_batch
  ALTER CONSTRAINT fk__reconciliation_batch__dormitory_id__dormitory__elhrrs ENFORCED;
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11);
-- → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected
COMMIT;

-- ── round trip 6 · 3 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
-- → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
-- → 8 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 7 · 10 statements pipelined ──
SELECT set_config($1, current_setting($2), $3), set_config($4, $5, $6);
-- → 1 row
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
-- → 52 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 16 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3;
-- → 73 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 26 rows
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
SELECT pg_trigger.tgrelid, pg_trigger.tgname, pg_trigger.tgenabled, pg_trigger.tgtype, pg_trigger.tgfoid, pg_proc.proname, proc_ns.nspname AS proc_schema, pg_proc.prosrc
FROM pg_catalog.pg_trigger
JOIN pg_catalog.pg_class AS trg_tbl ON pg_trigger.tgrelid = trg_tbl.oid
JOIN pg_catalog.pg_namespace AS trg_ns ON trg_tbl.relnamespace = trg_ns.oid
JOIN pg_catalog.pg_proc ON pg_trigger.tgfoid = pg_proc.oid
JOIN pg_catalog.pg_namespace AS proc_ns ON pg_proc.pronamespace = proc_ns.oid
WHERE trg_ns.nspname = ANY($1) AND pg_trigger.tgisinternal = $2;
SELECT set_config($1, current_setting($2), $3);
-- → 1 row

-- ── round trip 8 · 4 statements pipelined ──
BEGIN;
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = now(),
  locked_by = $2,
  lease_expires_at = $3,
  duration_ms = $4,
  snapshot_verified = $5,
  error_detail = $6,
  after_snapshot_hash = $7
WHERE migration_record_id = $8 AND migration_status_type_id = $9
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, snapshot_verified, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, duration_ms, detail)
SELECT migration_record_id, cast($1 AS INTEGER), cast($2 AS INTEGER), cast(NULL AS TEXT)
FROM _pgdm.migration_record
WHERE migration_record_id = $3 AND finished_at IS NOT DISTINCT FROM now();
-- → 1 affected
COMMIT;

-- ── round trip 9 ──
INSERT INTO desk.reconciliation_batch (dormitory_id, batch_code, row_count)
VALUES ($1, $2, $3);
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 23503
```

</details>
<!-- /dorm:wire -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Occupancy Gaps & Percentiles](occupancy_gaps_and_windows.md) | [Optimistic Concurrency & Algebra →](optimistic_concurrency_and_algebra.md) |
<!-- /dorm:nav -->
