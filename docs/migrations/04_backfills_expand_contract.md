# Chapter 4 — Moving Elephants Mid-Renovation

<!-- dorm:hero -->
**Renovations · Act II · Chapter 4** · 🕛 Year 2 · Summer · 11:30 · ⏱ 9 min read · 🥜🥜🥜◌◌

`RunPython` · `add_column() / set_not_null()` · `Expand-Contract` · `apply_ddl()` · `apply_ops()`

▶ Run it yourself: [`examples/mig_backfills_expand_contract.py`](../../examples/mig_backfills_expand_contract.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=closet -->
> *Year 2 · Summer, 11:30. Pip and Bram are sorting room cards in the linen closet when Management drops off a breaking data redesign.*
>
> **📝 Management:** "NORMALIZE `phone` INTO A `NOT NULL`, INDEXED `phone_e164` COLUMN — AND KEEP OLD APP SERVERS WORKING DURING THE ROLLOUT!"
>
> **🐼 Panda (smug):** Easy! Drop `phone`, add `phone_e164 NOT NULL`, and apologize to everyone who tries to check in during the deploy!
>
> **👩‍💻 Maya (happy):** No way — we run **Expand → Backfill → Enforce → Contract** with `RunPython` using 100% typed `pgdorm` queries!

## The mission

Zero-downtime data restructures cannot happen in one giant `ALTER TABLE`. Instead, production PostgreSQL teams ship four small, backward-compatible stages — and `pgdorm.migrate` expresses every single stage with typed Python ops and zero raw SQL:

1. **Expand (`add_phone_e164_col`)**: add nullable `phone_e164` with `pgm.AddColumn(...)`,
2. **Backfill (`backfill_phone_e164`)**: normalize existing rows inside `pgm.RunPython` using typed `pg.select` / `pg.update` (idempotent via `WHERE phone_e164 IS NULL`),
3. **Enforce (`enforce_phone_e164`)**: lock down `pgm.SetNotNull(...)` (`NOT VALID` + `VALIDATE`), `pgm.AddCheck(...)`, `pgm.CreateIndex(...)` (`CONCURRENTLY`), and `pgm.AnalyzeTable(...)`,
4. **Contract (`drop_legacy_phone`)**: drop `phone` with `pgm.DropColumn(...)` (`allow_destructive=True`) once every app instance reads `phone_e164`,
5. **Test in 0 ms**: replay ops purely in memory with `pgm.apply_ops()` (no database required!) and run targeted untracked ops like `ANALYZE` with `pgm.apply_ddl()`.

> [!WARNING]
> **🐼 The Panda's plan**
>
> Add a `NOT NULL` column with a dummy default, drop the old `phone` column in the same deploy, and crash every running app pod still reading `phone` during rolling restarts.

## 1. Editing `Guest` across two milestones (Expand → Contract)

First, expand `Guest` with a nullable `phone_e164` column while keeping `phone` alive for older app instances:

<!-- dorm:schema-diff mig_backfills_expand_contract#AfterExpand.Guest title="models.py · Guest (Stage 1: Expand)" -->
```diff title="models.py · Guest (Stage 1: Expand)"
-class Guest(DeskTable, comment="Registered elephant guests across all dormitories."):
-    guest_id: Col[int] = pg.pk()
+class Guest(pg.Table, schema="desk"):
+    guest_id: Col[int] = pg.pk(default=pg.identity())
     public_id: Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
-    email: Col[Email] = pg.col(
-        unique=True, comment="Primary contact email for booking confirmations."
-    )
+    email: Col[Email] = pg.col(unique=True)
     first_name: Col[str]
     last_name: Col[str]
     ...
     species_type_id: Col[Species] = pg.col(default=Species.SAVANNA)
     phone: Col[str | None] = pg.col(default=None)
+    phone_e164: Col[str | None] = pg.col(default=None)
     country: Col[Country | None] = pg.col(default=None)
     birth_date: Col[date | None] = pg.col(default=None)
     ...
     @classmethod
     def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
-        return (
-            pg.Index(cls.last_name, cls.guest_id),
-            pg.Index(
-                immutable_unaccent(cls.last_name),
-                using=pg.enums.IndexMethod.GIN,
-                opclass="gin_trgm_ops",
-            ),
-        )
+        return (pg.Index(cls.last_name, cls.guest_id),)
```
<!-- /dorm:schema-diff -->

Once backfilled and enforced, contract `Guest` by dropping `phone` and locking down `phone_e164`:

<!-- dorm:schema-diff mig_backfills_expand_contract#AfterExpand.Guest mig_backfills_expand_contract#AfterContract.Guest title="models.py · Guest (Stages 3–4: Enforce & Contract)" -->
```diff title="models.py · Guest (Stages 3–4: Enforce & Contract)"
 class Guest(pg.Table, schema="desk"):
     ...
     full_name: Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
     species_type_id: Col[Species] = pg.col(default=Species.SAVANNA)
-    phone: Col[str | None] = pg.col(default=None)
-    phone_e164: Col[str | None] = pg.col(default=None)
+    phone_e164: Col[str] = pg.col(index=True)
     country: Col[Country | None] = pg.col(default=None)
     birth_date: Col[date | None] = pg.col(default=None)
     ...
     @classmethod
     def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
-        return (pg.Index(cls.last_name, cls.guest_id),)
+        return (
+            pg.Index(cls.last_name, cls.guest_id),
+            pg.Check(pg.func("length", cls.phone_e164, returns=int) > 0),
+        )
```
<!-- /dorm:schema-diff -->

## 2. Zero-raw-SQL data backfills with `RunPython`

A `pgm.RunPython` step receives a live `pg.Transaction` (`tx`), so your backfill uses the exact same typed `pg.select`, `pg.update`, `pg.insert_many`, and `pg.merge` builders as the rest of your app:

<!-- dorm:code mig_backfills_expand_contract#backfill_phone_e164 -->
```python title="examples/mig_backfills_expand_contract.py · backfill_phone_e164"
async def backfill_phone_e164(tx: pg.Transaction) -> None:
    # 100% typed pgdorm queries inside RunPython — zero raw SQL strings, idempotent on re-run!
    pending = await tx.all(
        pg.select(AfterExpand.Guest)
        .where(AfterExpand.Guest.phone_e164.is_null())
        .order_by(AfterExpand.Guest.guest_id.asc())
    )
    for row in pending:
        raw = (row.phone or "").replace(" ", "").replace("-", "")
        normalized = raw if raw.startswith("+") else f"+{raw}"
        await tx.execute(
            pg.update(AfterExpand.Guest)
            .set(phone_e164=normalized)
            .where(AfterExpand.Guest.guest_id == row.guest_id)
        )
```
<!-- /dorm:code -->

## 3. Running all four stages, `apply_ddl()`, and `apply_ops()`

Notice how Stages 1–3 require **neither** `allow_breaking` nor `allow_destructive` — every DDL step expands cleanly into online-safe PostgreSQL statements. Only Stage 4 (`drop_column`) requires `allow_destructive=True`:

<!-- dorm:code mig_backfills_expand_contract#expand_backfill_enforce_contract -->
```python title="examples/mig_backfills_expand_contract.py · expand_backfill_enforce_contract" hl_lines="75 97 99 118"
async def expand_backfill_enforce_contract(pool: pg.Pool) -> None:
    # Seed canonical Guest rows before starting the 4-stage rollout.
    await pgm.sync_schema(pool, BASE_TABLES, title="init_guests")
    await pool.execute(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email="jumbo@savanna.org",
                    first_name="Jumbo",
                    last_name="Kalahari",
                    phone="+267 71-555-010",
                ),
                Guest(
                    email="bram@mammoth.org",
                    first_name="Bram",
                    last_name="Pleistocene",
                    phone="351 91-555-020",
                ),
                Guest(
                    email="pip@borneo.org",
                    first_name="Pip",
                    last_name="Kinabatangan",
                    phone="+60 89-555-030",
                ),
            ],
        )
    )

    # Stage 1 (Expand) + Stage 2 (Backfill) + Stage 3 (Enforce) — zero breaking/destructive ops!
    m_expand = pgm.Migration(
        version=pgm.new_migration_version(),
        title="add_phone_e164_col",
        ops=(
            pgm.AddColumn(
                table="guest",
                column=pgm.ColumnSnapshot(name="phone_e164", pg_type="text", nullable=True),
            ),
        ),
    )
    m_backfill = pgm.Migration(
        version=pgm.new_migration_version(),
        title="backfill_phone_e164",
        ops=(pgm.RunPython(name="normalize_phone_e164", fn=backfill_phone_e164),),
    )
    m_enforce = pgm.Migration(
        version=pgm.new_migration_version(),
        title="enforce_phone_e164",
        ops=(
            pgm.SetNotNull(table="guest", column="phone_e164"),
            pgm.AddCheck(
                table="guest",
                check=pgm.CheckSnapshot(
                    name="guest_phone_e164_nonempty",
                    expr_sql="length(phone_e164) > 0",
                ),
            ),
            pgm.CreateIndex(
                table="guest",
                index=pgm.IndexSnapshot(
                    name="idx_guest_phone_e164",
                    columns=("phone_e164",),
                ),
            ),
            pgm.AnalyzeTable(table="guest"),
        ),
    )
    applied = await pgm.upgrade_schema(
        pool,
        (m_expand, m_backfill, m_enforce),
        schema="desk",
        policy=pgm.MigrationPolicy(schemas=("core", "desk")),
    )
    print(f"stages 1-3 applied: {[r.title for r in applied]}")
    # => stages 1-3 applied: ['add_phone_e164_col', 'backfill_phone_e164', 'enforce_phone_e164']

    # Stage 4 (Contract): drop legacy phone column after all app pods read phone_e164.
    m_contract = pgm.Migration(
        version=pgm.new_migration_version(),
        title="drop_legacy_phone",
        ops=(pgm.DropColumn(table="guest", column="phone"),),
    )
    contracted = await pgm.upgrade_schema(
        pool,
        (m_expand, m_backfill, m_enforce, m_contract),
        tables=FINAL_TABLES,
        allow_destructive=True,
        schema="desk",
        policy=pgm.MigrationPolicy(schemas=("core", "desk")),
    )
    rows = await pool.all(
        pg.select(AfterContract.Guest)
        .columns(AfterContract.Guest.first_name, AfterContract.Guest.phone_e164)
        .order_by(AfterContract.Guest.guest_id.asc())
    )
    print(f"stage 4={[r.slug for r in contracted]}")
    # => stage 4=['<UTC_VER>_drop_legacy_phone']
    print(f"rows={rows}")
    # => rows=[('Jumbo', '+26771555010'), ('Bram', '+35191555020'), ('Pip', '+6089555030')]

    # Untracked targeted DDL helper + batched lock-safe backfill helper + 0-ms snapshot replay!
    await pgm.apply_ddl(pool, pgm.AnalyzeTable(table="guest"), schema="desk")
    batched = await pgm.backfill_batches(
        pool,
        AfterContract.Guest,
        where=AfterContract.Guest.peanut_points == 0,
        set={AfterContract.Guest.peanut_points: 10},
        batch_size=2,
    )
    assert batched == 3
    replayed = pgm.apply_ops(
        pgm.snapshot_from_tables(Guest, schema="desk"),
        (*m_expand.ops, *m_enforce.ops, *m_contract.ops),
    )
    phone_cols = [c.name for c in replayed.tables["guest"].columns if "phone" in c.name]
    drift = await pgm.check_drift(pool, tables=FINAL_TABLES)
    print(f"replay phone cols={phone_cols} live in_sync={drift.in_sync}")
    # => replay phone cols=['phone_e164'] live in_sync=False
```
<!-- /dorm:code -->

> [!TIP]
> **🦀 Ferris' basement: 0-ms migration unit tests with `apply_ops()`**
>
> `pgm.apply_ops(snapshot, ops)` applies your `MigrationOp` sequence directly to an in-memory `SchemaSnapshot` in microseconds — letting you unit-test that your starting snapshot + versioned migrations converge to your target `Guest` model before Docker even starts!

## What PostgreSQL actually received

<!-- dorm:wire mig_backfills_expand_contract -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 311 statements in 62 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 6 statements pipelined ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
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
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1;
-- → 348 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 2 ──
SELECT migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3;

-- ── round trip 3 · 6 statements pipelined ──
BEGIN;
CREATE TEMP TABLE _pgdorm_canon_0 (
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
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2;
-- → 15 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_catalog.pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1);
-- → 7 rows
SELECT pg_class.relname, pg_constraint.conname, pg_catalog.pg_get_constraintdef(pg_constraint.oid)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_constraint.contype = $2;
COMMIT;

-- ── round trip 4 · 10 statements pipelined ──
BEGIN;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS desk;
CREATE OR REPLACE FUNCTION desk.immutable_unaccent(value TEXT)
RETURNS TEXT
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
STRICT
RETURN public.unaccent('public.unaccent', value);
CREATE TABLE IF NOT EXISTS core.species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_vjlybvfa PRIMARY KEY (species_type_id)
);
CREATE TABLE IF NOT EXISTS core.loyalty_tier_type (
  loyalty_tier_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_moawehkq PRIMARY KEY (loyalty_tier_type_id)
);
CREATE TABLE IF NOT EXISTS desk.guest (
  guest_id BIGINT NOT NULL,
  public_id UUID NOT NULL,
  email TEXT NOT NULL,
  first_name TEXT NOT NULL,
  last_name TEXT NOT NULL,
  full_name TEXT NOT NULL,
  species_type_id INTEGER NOT NULL,
  phone TEXT,
  country CHARACTER VARYING(2),
  birth_date DATE,
  loyalty_tier_type_id INTEGER NOT NULL,
  peanut_points BIGINT NOT NULL,
  preferences JSONB NOT NULL,
  marketing_opt_in BOOLEAN NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL,

  CONSTRAINT pk_wseermiz PRIMARY KEY (guest_id)
);
CREATE INDEX IF NOT EXISTS ix_otcfelss
  ON desk.guest USING gin ((desk.immutable_unaccent(last_name)) gin_trgm_ops);

-- ── round trip 5 · 6 statements pipelined ──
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
-- → 3 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_catalog.pg_get_viewdef(pg_class.oid)
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2)
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
-- → 2 rows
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

-- ── round trip 6 · 10 statements pipelined ──
SELECT attrelid, attnum, attname, pg_catalog.format_type(atttypid, atttypmod), attnotnull, attidentity, attgenerated, atttypid, attndims, pg_catalog.col_description(attrelid, attnum)
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC;
-- → 19 rows
SELECT oid, pg_catalog.obj_description(oid, $1)
FROM pg_catalog.pg_class
WHERE oid = ANY($2);
-- → 3 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 19 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 1 row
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
-- → 190 rows
SELECT polrelid, polname, polcmd, polpermissive, pg_catalog.pg_get_expr(polqual, polrelid), pg_catalog.pg_get_expr(polwithcheck, polrelid), cast(polroles AS BIGINT[])
FROM pg_catalog.pg_policy
WHERE polrelid = ANY($1)
ORDER BY polname ASC;
SELECT tgrelid, tgname, pg_catalog.pg_get_triggerdef(oid)
FROM pg_catalog.pg_trigger
WHERE tgrelid = ANY($1) AND tgisinternal = $2
ORDER BY tgrelid ASC, tgname ASC;

-- ── round trip 7 ──
ROLLBACK;

-- … 271 more statements in examples/__wire__/mig_backfills_expand_contract.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Executed a 4-stage **Expand → Backfill → Enforce → Contract** rollout with zero downtime
> - [x] Backfilled live production rows inside `pgm.RunPython` using 100% typed `pgdorm` queries
> - [x] Authored explicit op helpers (`add_column`, `set_not_null`, `add_check`, `create_index`, `analyze_table`, `drop_column`)
> - [x] Verified `pgm.apply_ddl()` for targeted untracked DDL and `pgm.apply_ops()` for 0-ms in-memory snapshot replay

> [!TIP]
> **🧪 Try it yourself**
>
> Run `pgm.diff_snapshots(replayed, pgm.snapshot_from_tables(*FINAL_TABLES, schema="public"))` at the end of the script — verify that your pure in-memory replay converges to zero diff against the final `Guest` schema!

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
