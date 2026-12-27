# Chapter 4 — Moving Elephants Mid-Renovation

<!-- dorm:hero -->
**Renovations · Act II · Chapter 4** · 🕛 Year 2 · Summer · 11:30 · ⏱ 8 min read · 🥜🥜🥜◌◌

`RunPython` · `add_column() / set_not_null()` · `Expand-Contract` · `apply_ddl()` · `backfill_batches()`

▶ Run it yourself: [`examples/mig_backfills_expand_contract.py`](../../examples/mig_backfills_expand_contract.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=closet -->
> *Year 2 · Summer, 11:30. Pip and Bram are sorting room cards in the linen closet when Management drops off a breaking data redesign.*
>
> **📝 Management:** "NORMALIZE `phone` INTO A `NOT NULL`, INDEXED `phone_e164` COLUMN — AND KEEP OLD APP SERVERS WORKING DURING THE ROLLOUT!"
>
> **🦒 Gerald (smug):** Easy! Drop `phone`, add `phone_e164 NOT NULL`, and apologize to everyone who tries to check in during the deploy!
>
> **👩‍💻 Maya (happy):** No way — we run **Expand → Backfill → Enforce → Contract** with `RunPython` using 100% typed `pgdorm` queries!

## The mission

Zero-downtime data restructures cannot happen in one giant `ALTER TABLE`. Instead, production PostgreSQL teams ship four small, backward-compatible stages — and `pgdorm.migrate` expresses every single stage with typed Python ops (data backfills run through the normal typed query builder inside `pgdm.RunPython`):

1. **Expand (`add_phone_e164_col`)**: add nullable `phone_e164` with `pgdm.AddColumn(...)`,
2. **Backfill (`backfill_phone_e164`)**: normalize existing rows inside `pgdm.RunPython` using typed `pgd.select` / `pgd.update` (idempotent via `WHERE phone_e164 IS NULL`),
3. **Enforce (`enforce_phone_e164`)**: lock down `pgdm.SetNotNull(...)` (`NOT VALID` + `VALIDATE`), `pgdm.AddCheck(...)`, `pgdm.CreateIndex(...)` (`CONCURRENTLY`), and `pgdm.AnalyzeTable(...)`,
4. **Contract (`drop_legacy_phone`)**: drop `phone` with `pgdm.DropColumn(...)` (`pgdm.MigrationPolicy(allow_destructive=True)`) once every app instance reads `phone_e164`,
5. **Targeted DDL & batched backfills**: run untracked maintenance ops like `ANALYZE` with `pgdm.apply_ddl()` and lock-safe batched updates with `pgdm.backfill_batches()`.

> [!WARNING]
> **🦒 Gerald's plan**
>
> Add a `NOT NULL` column with a dummy default, drop the old `phone` column in the same deploy, and crash every running app pod still reading `phone` during rolling restarts.

## 1. Editing `Guest` across two milestones (Expand → Contract)

First, expand `Guest` with a nullable `phone_e164` column while keeping `phone` alive for older app instances:

<!-- dorm:schema-diff mig_backfills_expand_contract#AfterExpand.Guest title="models.py · Guest (Stage 1: Expand)" -->
```diff title="models.py · Guest (Stage 1: Expand)"
-class Guest(DeskTable, comment="Registered elephant guests across all dormitories."):
+class Guest(
+    pgd.Table, schema="desk", comment="Registered elephant guests across all dormitories."
+):
     guest_id: Col[int] = pgd.pk()
     public_id: Col[UUID] = pgd.public_id()
     ...
     species_type_id: Col[Species] = pgd.col(default=Species.SAVANNA)
     phone: Col[str | None] = pgd.col(default=None)
+    phone_e164: Col[str | None] = pgd.col(default=None)
     country: Col[Country | None] = pgd.col(default=None)
     birth_date: Col[date | None] = pgd.col(default=None)
```
<!-- /dorm:schema-diff -->

Once backfilled and enforced, contract `Guest` by dropping `phone` and locking down `phone_e164`:

<!-- dorm:schema-diff mig_backfills_expand_contract#AfterExpand.Guest mig_backfills_expand_contract#AfterContract.Guest title="models.py · Guest (Stages 3–4: Enforce & Contract)" -->
```diff title="models.py · Guest (Stages 3–4: Enforce & Contract)"
 class Guest(
     ...
     full_name: Col[str] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
     species_type_id: Col[Species] = pgd.col(default=Species.SAVANNA)
-    phone: Col[str | None] = pgd.col(default=None)
-    phone_e164: Col[str | None] = pgd.col(default=None)
+    phone_e164: Col[str] = pgd.col(index=True)
     country: Col[Country | None] = pgd.col(default=None)
     birth_date: Col[date | None] = pgd.col(default=None)
     ...
                 using=pgd.enums.IndexMethod.GIN,
             ),
+            pgd.Check(pgd.func("length", cls.phone_e164, returns=int) > 0),
         )
```
<!-- /dorm:schema-diff -->

## 2. Zero-raw-SQL data backfills with `RunPython`

A `pgdm.RunPython` step receives a live `pgd.Transaction` (`tx`), so your backfill uses the exact same typed `pgd.select`, `pgd.update`, `pgd.insert_many`, and `pgd.merge` builders as the rest of your app:

<!-- dorm:code mig_backfills_expand_contract#backfill_phone_e164 -->
```python title="examples/mig_backfills_expand_contract.py · backfill_phone_e164"
async def backfill_phone_e164(tx: pgd.Transaction) -> None:
    # 100% typed pgdorm queries inside RunPython — zero raw SQL strings, idempotent on re-run!
    pending = await tx.all(
        pgd.select(AfterExpand.Guest)
        .where(AfterExpand.Guest.phone_e164.is_null())
        .order_by(AfterExpand.Guest.guest_id.asc())
    )
    for row in pending:
        raw = (row.phone or "").replace(" ", "").replace("-", "")
        normalized = raw if raw.startswith("+") else f"+{raw}"
        await tx.execute(
            pgd.update(AfterExpand.Guest)
            .set(phone_e164=normalized)
            .where(AfterExpand.Guest.guest_id == row.guest_id)
        )
```
<!-- /dorm:code -->

## 3. Running all four stages, `apply_ddl()`, and `backfill_batches()`

Notice how Stages 1–3 require **neither** `allow_breaking` nor `allow_destructive` — every DDL step expands cleanly into online-safe PostgreSQL statements. Only Stage 4 (`drop_column`) requires `pgdm.MigrationPolicy(allow_destructive=True)`:

<!-- dorm:code mig_backfills_expand_contract#expand_backfill_enforce_contract -->
```python title="examples/mig_backfills_expand_contract.py · expand_backfill_enforce_contract" hl_lines="53 74 76 91"
async def expand_backfill_enforce_contract(pool: pgd.Pool) -> None:
    # Stage 1 (Expand) + Stage 2 (Backfill) + Stage 3 (Enforce) — zero breaking/destructive ops!
    phone_idx_name = pgd.index_name(AfterContract.Guest, AfterContract.Guest.phone_e164)
    phone_chk_name = pgd.constraint_name(
        AfterContract.Guest,
        kind=pgd.enums.ConstraintKind.CHECK,
        check=pgd.func("length", AfterContract.Guest.phone_e164, returns=int) > 0,
    )
    m_expand = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="add_phone_e164_col",
        ops=(
            pgdm.AddColumn(
                table="guest",
                column=pgdm.ColumnSnapshot(name="phone_e164", pg_type="text", nullable=True),
            ),
        ),
    )
    m_backfill = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="backfill_phone_e164",
        ops=(pgdm.RunPython(name="normalize_phone_e164", fn=backfill_phone_e164),),
    )
    m_enforce = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="enforce_phone_e164",
        ops=(
            pgdm.SetNotNull(table="guest", column="phone_e164"),
            pgdm.AddCheck(
                table="guest",
                check=pgdm.CheckSnapshot(
                    name=phone_chk_name,
                    expr_sql="length(phone_e164) > 0",
                ),
            ),
            pgdm.CreateIndex(
                table="guest",
                index=pgdm.IndexSnapshot(
                    name=phone_idx_name,
                    columns=("phone_e164",),
                ),
            ),
            pgdm.AnalyzeTable(table="guest"),
        ),
    )
    applied = await pgdm.upgrade_schema(
        pool,
        (m_expand, m_backfill, m_enforce),
        schema="desk",
        policy=pgdm.MigrationPolicy(schemas=("core", "desk")),
    )
    print(f"stages 1-3 applied: {[r.title for r in applied]}")
    # => stages 1-3 applied: ['add_phone_e164_col', 'backfill_phone_e164', 'enforce_phone_e164']

    # Stage 4 (Contract): drop legacy phone column after all app pods read phone_e164.
    m_contract = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="drop_legacy_phone",
        ops=(pgdm.DropColumn(table="guest", column="phone"),),
    )
    contracted = await pgdm.upgrade_schema(
        pool,
        (m_expand, m_backfill, m_enforce, m_contract),
        tables=FINAL_TABLES,
        schema="desk",
        policy=pgdm.MigrationPolicy(schemas=("core", "desk"), allow_destructive=True),
    )
    rows = await pool.all(
        pgd.select(AfterContract.Guest)
        .columns(AfterContract.Guest.first_name, AfterContract.Guest.phone_e164)
        .order_by(AfterContract.Guest.guest_id.asc())
    )
    print(f"stage 4={[r.slug for r in contracted]}")
    # => stage 4=['<UTC_VER>_drop_legacy_phone']
    print(f"rows={rows}")
    # => rows=[('Jumbo', '+26771555010'), ('Bram', '+35191555020'), ('Pip', '+6089555030')]

    # Untracked targeted DDL helper + batched lock-safe backfill helper + live drift verification.
    await pgdm.apply_ddl(pool, pgdm.AnalyzeTable(table="guest"), schema="desk")
    batched = await pgdm.backfill_batches(
        pool,
        AfterContract.Guest,
        where=AfterContract.Guest.peanut_points == 0,
        values={AfterContract.Guest.peanut_points: 10},
        batch_size=2,
    )
    assert batched == 3
    drift = await pgdm.check_drift(pool, tables=FINAL_TABLES, schema="desk")
    assert drift.in_sync
    print(f"batched={batched} live in_sync={drift.in_sync}")
    # => batched=3 live in_sync=True
```
<!-- /dorm:code -->

> [!TIP]
> **🦛 Otis's basement: Lock-safe batched backfills with `backfill_batches()`**
>
> For large tables, `pgdm.backfill_batches(..., values={...})` fuses each primary-key-ordered batch claim (`SELECT ... FOR UPDATE LIMIT $n`), `UPDATE ... FROM claimed RETURNING pk`, and active lease renewal into **1 RTT per batch** with a short `lock_timeout` — retrying lock contention without skipping rows and keeping production traffic unblocked.

## What PostgreSQL actually received

<!-- dorm:wire mig_backfills_expand_contract -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 140 statements in 42 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 2 statements pipelined ──
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1
ORDER BY migration_record_id ASC;
SELECT src_ns.nspname, src_cls.relname, pg_constraint.conname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid;
-- → 11 rows

-- ── round trip 2 · 3 statements pipelined ──
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  locked_by = $3,
  lease_expires_at = $4,
  error_detail = $5
WHERE target_schema = $6 AND migration_status_type_id = $7 AND lease_expires_at < $8
RETURNING backend_pid;
INSERT INTO _pgdm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, pg_backend_pid(), $13, $14, $15)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence($1, $2)), $3, $4, $5, $6);
-- → 1 affected

-- ── round trip 3 · 6 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, $3), set_config($4, $5, $6), pg_advisory_xact_lock(hashtext($7)), pg_advisory_xact_lock(hashtext($8));
-- → 1 row
ALTER TABLE desk.guest
  ADD COLUMN phone_e164 TEXT;
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11);
-- → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected
COMMIT;

-- ── round trip 4 · 3 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
-- → 2 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
-- → 3 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 5 · 7 statements pipelined ──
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
-- → 23 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 10 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3;
-- → 27 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 11 rows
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

-- ── round trip 6 · 2 statements pipelined ──
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  locked_by = $3,
  lease_expires_at = $4,
  duration_ms = $5,
  after_snapshot_hash = $6
WHERE migration_record_id = $7 AND migration_status_type_id = $8
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected

-- ── round trip 7 · 3 statements pipelined ──
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  locked_by = $3,
  lease_expires_at = $4,
  error_detail = $5
WHERE target_schema = $6 AND migration_status_type_id = $7 AND lease_expires_at < $8
RETURNING backend_pid;
INSERT INTO _pgdm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, pg_backend_pid(), $13, $14, $15)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence($1, $2)), $3, $4, $5, $6);
-- → 1 affected

-- ── round trip 8 · 2 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, $3), set_config($4, $5, $6), pg_advisory_xact_lock(hashtext($7)), pg_advisory_xact_lock(hashtext($8));
-- → 1 row

-- ── round trip 9 ──
SELECT guest_id, public_id, email, first_name, last_name, full_name, species_type_id, phone, phone_e164, country, birth_date, loyalty_tier_type_id, peanut_points, reinforced_floor, extra_peanuts, mud_bath_access, pillow, marketing_opt_in, created_at
FROM desk.guest
WHERE phone_e164 IS NULL
ORDER BY guest_id ASC;
-- → 3 rows

-- ── round trip 10 ──
UPDATE desk.guest
SET phone_e164 = $1
WHERE guest_id = $2;
-- → 1 affected

-- ── round trip 11 ──
UPDATE desk.guest
SET phone_e164 = $1
WHERE guest_id = $2;
-- → 1 affected

-- ── round trip 12 ──
UPDATE desk.guest
SET phone_e164 = $1
WHERE guest_id = $2;
-- → 1 affected

-- ── round trip 13 · 3 statements pipelined ──
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11);
-- → 1 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected
COMMIT;

-- ── round trip 14 · 3 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
-- → 2 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
-- → 3 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 15 · 7 statements pipelined ──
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
-- → 23 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 10 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3;
-- → 27 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 11 rows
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

-- … 95 more statements in examples/__wire__/mig_backfills_expand_contract.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Executed a 4-stage **Expand → Backfill → Enforce → Contract** rollout with zero downtime
> - [x] Backfilled live production rows inside `pgdm.RunPython` using typed `pgdorm` queries
> - [x] Authored explicit op dataclasses (`AddColumn`, `SetNotNull`, `AddCheck`, `CreateIndex`, `AnalyzeTable`, `DropColumn`)
> - [x] Verified `pgdm.apply_ddl()` for targeted untracked DDL and `pgdm.backfill_batches()` for lock-safe batched updates

> [!TIP]
> **🧪 Try it yourself**
>
> Run `pgdm.check_drift(pool, tables=FINAL_TABLES, schema="desk")` after Stage 4 — verify that the live database converges to zero drift against the final `Guest` schema!

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/migrations/test_data_preservation.py`](../../tests/integration/migrations/test_data_preservation.py) · [`tests/integration/migrations/test_versioned_and_evolution.py`](../../tests/integration/migrations/test_versioned_and_evolution.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"02:15 ALERT! A slow analytics query is holding a table lock, Rocco's PgBouncer is pooling Porto, and someone tripped over the power cable mid-`CONCURRENTLY` index! Make migrations survive!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 3 · Signed Work Orders](03_versioned_migrations.md) | [Chapter 5 · Hard Hats, Locks & Power Cuts →](05_locks_pgbouncer_recovery.md) |
<!-- /dorm:nav -->
