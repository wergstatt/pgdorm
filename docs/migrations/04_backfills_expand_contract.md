# Chapter 4 — Moving Elephants Mid-Renovation

<!-- dorm:hero -->
**Renovations · Act II · Chapter 4** · 🕛 Year 2 · Summer · 11:30 · ⏱ 9 min read · 🥜🥜🥜◌◌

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
-    guest_id: Col[int] = pgd.pk()
-    public_id: Col[UUID] = pgd.public_id()
-    email: Col[Email] = pgd.col(
+class Guest(
+    pgd.Table, schema="desk", comment="Registered elephant guests across all dormitories."
+):
+    guest_id: pgd.Col[int] = pgd.pk()
+    public_id: pgd.Col[UUID] = pgd.public_id()
+    email: pgd.Col[Email] = pgd.col(
         unique=True, comment="Primary contact email for booking confirmations."
     )
-    first_name: Col[str]
-    last_name: Col[str]
-    full_name: Col[str] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
-    species_type_id: Col[Species] = pgd.col(default=Species.SAVANNA)
-    phone: Col[str | None] = pgd.col(default=None)
-    country: Col[Country | None] = pgd.col(default=None)
-    birth_date: Col[date | None] = pgd.col(default=None)
-    loyalty_tier_type_id: Col[LoyaltyTier] = pgd.col(default=LoyaltyTier.CALF)
-    peanut_points: Col[int] = pgd.col(default=0)
-    reinforced_floor: Col[bool] = pgd.col(default=False)
-    extra_peanuts: Col[bool] = pgd.col(default=False)
-    mud_bath_access: Col[bool] = pgd.col(default=False)
-    pillow: Col[str | None] = pgd.col(default=None)
-    marketing_opt_in: Col[bool] = pgd.col(default=False)
-    created_at: Col[datetime] = pgd.created_at()
+    first_name: pgd.Col[str]
+    last_name: pgd.Col[str]
+    full_name: pgd.Col[str] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
+    species_type_id: pgd.Col[Species] = pgd.col(default=Species.SAVANNA)
+    phone: pgd.Col[str | None] = pgd.col(default=None)
+    phone_e164: pgd.Col[str | None] = pgd.col(default=None)
+    country: pgd.Col[Country | None] = pgd.col(default=None)
+    birth_date: pgd.Col[date | None] = pgd.col(default=None)
+    loyalty_tier_type_id: pgd.Col[LoyaltyTier] = pgd.col(default=LoyaltyTier.CALF)
+    peanut_points: pgd.Col[int] = pgd.col(default=0)
+    reinforced_floor: pgd.Col[bool] = pgd.col(default=False)
+    extra_peanuts: pgd.Col[bool] = pgd.col(default=False)
+    mud_bath_access: pgd.Col[bool] = pgd.col(default=False)
+    pillow: pgd.Col[str | None] = pgd.col(default=None)
+    marketing_opt_in: pgd.Col[bool] = pgd.col(default=False)
+    created_at: pgd.Col[datetime] = pgd.created_at()
 
     @classmethod
```
<!-- /dorm:schema-diff -->

Once backfilled and enforced, contract `Guest` by dropping `phone` and locking down `phone_e164`:

<!-- dorm:schema-diff mig_backfills_expand_contract#AfterExpand.Guest mig_backfills_expand_contract#AfterContract.Guest title="models.py · Guest (Stages 3–4: Enforce & Contract)" -->
```diff title="models.py · Guest (Stages 3–4: Enforce & Contract)"
 class Guest(
     ...
     full_name: pgd.Col[str] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
     species_type_id: pgd.Col[Species] = pgd.col(default=Species.SAVANNA)
-    phone: pgd.Col[str | None] = pgd.col(default=None)
-    phone_e164: pgd.Col[str | None] = pgd.col(default=None)
+    phone_e164: pgd.Col[str] = pgd.col(index=True)
     country: pgd.Col[Country | None] = pgd.col(default=None)
     birth_date: pgd.Col[date | None] = pgd.col(default=None)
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
<summary>🔭 What PostgreSQL received: 155 statements in 43 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 2 statements pipelined ──
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = ANY($2)
ORDER BY migration_record_id ASC;
SELECT pg_constraint.conname, src_ns.nspname, src_cls.relname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1 AND (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($3))) OR ref_ns.nspname = ANY($4) AND (NOT (src_ns.nspname = ANY($5))))
ORDER BY pg_constraint.conname ASC;

-- ── round trip 2 · 4 statements pipelined ──
UPDATE _pgdorm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6;
INSERT INTO _pgdorm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence('_pgdorm.migration_record', 'migration_record_id')), $1, $2, $3, $4);
-- → 1 affected
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3;

-- ── round trip 3 · 7 statements pipelined ──
BEGIN;
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u;
-- → 2 rows
SELECT pg_advisory_xact_lock(hashtext($1)), pg_advisory_xact_lock(hashtext($2));
-- → 1 row
ALTER TABLE desk.guest
  ADD COLUMN phone_e164 TEXT;
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, u.step_index, u.op_kind, u.target_table, u.sql_text, u.lock_mode, u.hazard, u.transactional, $2, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER)
FROM unnest($4, $5, $6, $7, $8, $9, $10) WITH ORDINALITY AS u(step_index, op_kind, target_table, sql_text, lock_mode, hazard, transactional, ord);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, u.step_index, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER), u.detail
FROM unnest($4, $5) WITH ORDINALITY AS u(step_index, detail, ord);
-- → 1 affected
COMMIT;

-- ── round trip 4 · 4 statements pipelined ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;
-- → 2 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
-- → 3 rows
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1 AND classid = $2;
-- → 2 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 5 · 7 statements pipelined ──
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
FROM pg_catalog.pg_attribute
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC;
-- → 23 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 10 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 27 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct, idx_cls.reloptions
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 8 rows
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1);
SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC;
SELECT objoid, objsubid, description
FROM pg_catalog.pg_description
WHERE classoid = $1 AND objoid = ANY($2);
-- → 2 rows

-- ── round trip 6 · 2 statements pipelined ──
UPDATE _pgdorm.migration_record
SET
  migration_status_type_id = $1,
  managed_schemas = $2,
  after_snapshot_hash = $3,
  locked_by = $4,
  lease_expires_at = $5,
  finished_at = $6,
  duration_ms = $7
WHERE migration_record_id = $8 AND migration_status_type_id = $9
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected

-- ── round trip 7 · 4 statements pipelined ──
UPDATE _pgdorm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6;
INSERT INTO _pgdorm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence('_pgdorm.migration_record', 'migration_record_id')), $1, $2, $3, $4);
-- → 1 affected
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3;
-- → 1 row

-- ── round trip 8 · 3 statements pipelined ──
BEGIN;
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u;
-- → 2 rows
SELECT pg_advisory_xact_lock(hashtext($1)), pg_advisory_xact_lock(hashtext($2));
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
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, u.step_index, u.op_kind, u.target_table, u.sql_text, u.lock_mode, u.hazard, u.transactional, $2, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER)
FROM unnest($4, $5, $6, $7, $8, $9, $10) WITH ORDINALITY AS u(step_index, op_kind, target_table, sql_text, lock_mode, hazard, transactional, ord);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, u.step_index, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER), u.detail
FROM unnest($4, $5) WITH ORDINALITY AS u(step_index, detail, ord);
-- → 1 affected
COMMIT;

-- … 115 more statements in examples/__wire__/mig_backfills_expand_contract.sql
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
