# Chapter 0 — The Internship

<!-- dorm:hero -->
**Renovations · Act I · Chapter 0** · 🕛 Year 2 · Spring · 07:45 · ⏱ 6 min read · 🥜◌◌◌◌

`plan_migration()` · `sync_schema()` · `migration_history()` · `to_svg_erd(focus=…)`

▶ Run it yourself: [`examples/mig_internship.py`](../../examples/mig_internship.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=office -->
> *Year 2 · Spring, 07:45. Maya's first morning as the Dormitory's database intern. The production schema already has 24 tables, and nobody remembers the order they were built in.*
>
> **🦒 Gerald (smug):** Easy! Read the whole `schema.py` top to bottom and memorise it before lunch!
>
> **🦛 Otis (happy):** Nobody learns a building from its full blueprint. Start with one room, add a floor at a time, and look at the plan after every step.
>
> **👩‍💻 Maya (happy):** So each step is a migration, and the diagram shows me where I am?

## The mission

Before the later chapters change live tables, Maya builds the Elephant Dormitory's schema **from an empty database, one migration per step**. Every step:

1. adds a few tables to the ones that already exist, dependencies first,
2. asks `pgdm.plan_migration()` what would change, and applies it with `pgdm.sync_schema()`,
3. ends with a diagram of **where we are now**: the new tables highlighted, their neighbours faded.

The steps reuse the real models from `examples/schema.py`, the same ones the Story uses, so nothing here is a throwaway example.

## 1. The first table

Every schema starts somewhere. The Dormitory starts with `Region`, which points at itself so regions can nest (Lisbon inside Portugal):

<!-- dorm:schema Region -->
<!-- /dorm:schema -->

Plan it, read the plan, then apply it:

<!-- dorm:code mig_internship#first_table -->
```python title="examples/mig_internship.py · first_table" hl_lines="6 9 10 11 16"
async def first_table(pool: pgd.Pool) -> None:
    # Step 1: one table. Ask for a plan first, read it, then apply it.
    title, tables = INTERNSHIP_STEPS[0]
    plan = await pgdm.plan_migration(pool, tables, title=title)
    print(f"plan: {[op.op_kind for op in plan.ops]}")
    # => plan: ['create_schema', 'create_table']
    for step in plan.steps:
        print(f"  {(step.sql or step.description).splitlines()[0].split(' (')[0]}")
    # =>   CREATE SCHEMA IF NOT EXISTS core
    # =>   CREATE TABLE IF NOT EXISTS core.region
    # =>   CREATE INDEX IF NOT EXISTS ix__region__parent_region_id__ihjjnf
    rec = await pgdm.sync_schema(pool, tables, title=title)
    assert rec is not None
    replan = await pgdm.plan_migration(pool, tables)
    print(f"applied {rec.slug}; re-plan empty: {replan.is_empty}")
    # => applied <UTC_VER>_first_table; re-plan empty: True
```
<!-- /dorm:code -->

<!-- dorm:erd intern_1 -->
<!-- /dorm:erd -->

## 2. Growing the schema step by step

Steps 2 through 7 add each domain slice in dependency order — `pgdorm` plans only the delta at every step and infers required PostgreSQL extensions (`pg_trgm`, `btree_gist`) automatically:

<!-- dorm:code mig_internship#grow_step_by_step -->
```python title="examples/mig_internship.py · grow_step_by_step" hl_lines="18 19 20 21 22 23 24 25 26 27"
async def grow_step_by_step(pool: pgd.Pool) -> None:
    # Steps 2-7: every migration targets *all* tables so far; pgdorm plans only the difference.
    so_far: tuple[pgd.AnyTable, ...] = INTERNSHIP_STEPS[0][1]
    for n, (title, new_tables) in enumerate(INTERNSHIP_STEPS[1:], start=2):
        so_far = (*so_far, *new_tables)
        rec = await pgdm.sync_schema(
            pool, so_far, title=title, policy=pgdm.MigrationPolicy(allow_drift=True)
        )
        assert rec is not None
        steps = await pgdm.migration_steps(pool, migration_record_id=rec.migration_record_id)
        kinds = Counter(
            s.op_kind for s in steps if s.op_kind not in {"create_extension", "create_index"}
        )
        print(f"step {n} {title} (+{len(new_tables)}): {dict(sorted(kinds.items()))}")
        # Extensions the schema needs from here on; pgdorm installs any that are missing.
        if needs := pgdm.snapshot_from_tables(*so_far, schema=SCHEMA).extensions:
            print(f"  needs extensions: {list(needs)}")
    # => step 2 lookups (+3): {'create_table': 3, 'sync_type_table': 3}
    # => step 3 buildings (+2): {'create_schema': 1, 'create_table': 2}
    # => step 4 guests (+1): {'create_schema': 1, 'create_table': 1, 'set_comment': 2}
    # =>   needs extensions: ['pg_trgm']
    # => step 5 bookings (+8): {'create_table': 8, 'sync_type_table': 2}
    # =>   needs extensions: ['btree_gist', 'pg_trgm']
    # => step 6 money (+4): {'create_table': 4, 'sync_type_table': 2}
    # =>   needs extensions: ['btree_gist', 'pg_trgm']
    # => step 7 operations (+14): {'create_schema': 1, 'create_table': 14, 'sync_type_table': 1}
    # =>   needs extensions: ['btree_gist', 'pg_trgm']
```
<!-- /dorm:code -->

<details markdown="1">
<summary>Step 2 · Lookups (+3 TypeTables)</summary>

<!-- dorm:erd intern_2 -->
<!-- /dorm:erd -->

</details>

<details markdown="1">
<summary>Step 3 · Buildings (+Dormitory, Room)</summary>

<!-- dorm:erd intern_3 -->
<!-- /dorm:erd -->

</details>

<details markdown="1">
<summary>Step 4 · Guests (+Guest, pg_trgm)</summary>

<!-- dorm:erd intern_4 -->
<!-- /dorm:erd -->

</details>

<details markdown="1">
<summary>Step 5 · Bookings (+8 tables, btree_gist)</summary>

<!-- dorm:erd intern_5 -->
<!-- /dorm:erd -->

</details>

<details markdown="1">
<summary>Step 6 · Money (+Charge, Payment & lookups)</summary>

<!-- dorm:erd intern_6 -->
<!-- /dorm:erd -->

</details>

<details markdown="1">
<summary>Step 7 · Operations & Security (+14 tables, complete schema)</summary>

<!-- dorm:erd intern_7 -->
<!-- /dorm:erd -->

</details>

## 3. Reading the migration ledger

Every step is recorded in `_pgdm`, so the build history is queryable and `check_drift()` confirms zero divergence:

<!-- dorm:code mig_internship#read_the_ledger -->
```python title="examples/mig_internship.py · read_the_ledger" hl_lines="5 9"
async def read_the_ledger(pool: pgd.Pool) -> None:
    # Every step is recorded in pgdorm's own ledger, so the history is queryable.
    history = await pgdm.migration_history(pool)
    print(f"ledger: {len(history)} migrations, {history[0].slug} … {history[-1].slug}")
    # => ledger: 7 migrations, <UTC_VER>_first_table … <UTC_VER>_operations
    everything = tuple(t for _, step in INTERNSHIP_STEPS for t in step)
    report = await pgdm.check_drift(pool, tables=everything)
    print(f"in sync: {report.in_sync}")
    # => in sync: True
```
<!-- /dorm:code -->

<!-- dorm:wire mig_internship -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 434 statements in 67 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 4 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3;

-- ── round trip 2 · 8 statements pipelined ──
BEGIN;
CREATE TEMP TABLE region (
  region_id BIGINT,
  code VARCHAR(8),
  name TEXT,
  parent_region_id BIGINT
) ON COMMIT DROP;
CREATE INDEX _pgd_cix_0_0
  ON pg_temp.region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname, pg_attribute.attgenerated
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2) AND pg_attribute.attnum > $3;
-- → 4 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2);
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

-- ── round trip 3 · 5 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = now(),
  locked_by = $2,
  lease_expires_at = $3,
  error_detail = $4
WHERE target_schema = $5 AND migration_status_type_id = $6 AND lease_expires_at < now()
RETURNING migration_record_id, backend_pid, backend_start;
SELECT DISTINCT ON (migration_status_type_id) migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1
ORDER BY migration_status_type_id ASC, migration_record_id DESC;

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
INSERT INTO _pgdm.migration_record (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, backend_start, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, now() + $13, pg_backend_pid(), (
  SELECT pg_stat_activity.backend_start
  FROM pg_catalog.pg_stat_activity
  WHERE pg_stat_activity.pid = pg_backend_pid()
), $14, $15, $16)
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence($1, $2)), $3, $4, $5, $6);
-- → 1 affected

-- ── round trip 5 · 8 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10));
-- → 1 row
CREATE SCHEMA IF NOT EXISTS core;
CREATE TABLE IF NOT EXISTS core.region (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT,

  CONSTRAINT pk__region__region_id__adiowi PRIMARY KEY (region_id),
  CONSTRAINT uq__region__code__rywsgy UNIQUE (code),
  CONSTRAINT fk__region__parent_region_id__region__nrebes FOREIGN KEY (parent_region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS ix__region__parent_region_id__ihjjnf
  ON core.region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
ORDER BY u.ord;
-- → 3 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4
FROM unnest($1, $2, $3, $4, $5) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, ord)
ORDER BY u.ord;
-- → 3 affected
COMMIT;

-- ── round trip 6 · 3 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
-- → 1 row
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
-- → 1 row
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 7 · 7 statements pipelined ──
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
-- → 4 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3;
-- → 6 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 3 rows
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

-- ── round trip 8 · 4 statements pipelined ──
BEGIN;
UPDATE _pgdm.migration_record
SET
  migration_status_type_id = $1,
  finished_at = now(),
  locked_by = $2,
  lease_expires_at = $3,
  duration_ms = $4,
  after_snapshot_hash = $5
WHERE migration_record_id = $6 AND migration_status_type_id = $7
RETURNING migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, managed_roles, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, backend_start, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, duration_ms, detail)
SELECT migration_record_id, cast($1 AS INTEGER), cast($2 AS INTEGER), cast(NULL AS TEXT)
FROM _pgdm.migration_record
WHERE migration_record_id = $3 AND finished_at = now();
-- → 1 affected
COMMIT;

-- … 392 more statements in examples/__wire__/mig_internship.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Built the Dormitory schema from an empty database in seven reviewed migrations
> - [x] Read each plan before applying it, and proved every re-plan is empty
> - [x] Drew each step with `pgd.to_svg_erd(..., focus=...)`: new tables highlighted, neighbours faded
> - [x] Read the build history back from the `_pgdm` ledger and confirmed zero drift

> [!TIP]
> **🧪 Try it yourself**
>
> Move `Guest` to step 3 and run the script again. The plan for step 3 now creates three tables, and the ledger still tells the full story.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/migrations/test_sync_lifecycle.py`](../../tests/integration/migrations/test_sync_lifecycle.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Lovely build, intern. The blueprints are in the drawer now. Tomorrow you'll learn how to change a schema that guests are already living in."*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← The Renovations Overview](index.md) | [Chapter 1 · Opening the Blueprints →](01_blueprints_and_sync.md) |
<!-- /dorm:nav -->
