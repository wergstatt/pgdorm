# Chapter 0 — The Internship

<!-- dorm:hero -->
**Act I · Chapter 0** · 🕛 Year 2 · Spring · 07:45 · ⏱ 3 min read · 🥜◌◌◌◌

`plan_migration()` · `sync_schema()` · `migration_history()` · `to_svg_erd(focus=…)`

▶ Run it yourself: [`examples/082_mig_internship.py`](../../examples/082_mig_internship.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=office -->
> *Year 2 · Spring, 07:45. Maya's first morning as the Dormitory's database intern. The production schema already has 24 tables, and nobody remembers the order they were built in.*
>
> **🐼 Panda (smug):** Easy! Read the whole `schema.py` top to bottom and memorise it before lunch!
>
> **🦀 Ferris (happy):** Nobody learns a building from its full blueprint. Start with one room, add a floor at a time, and look at the plan after every step.
>
> **👩‍💻 Maya (happy):** So each step is a migration, and the diagram shows me where I am?

## The mission

Before the later chapters change live tables, Maya builds the Elephant Dormitory's schema **from an empty database, one migration per step**. Every step:

1. adds a few tables to the ones that already exist, dependencies first,
2. asks `pgm.plan_migration()` what would change, and applies it with `pgm.sync_schema()`,
3. ends with a diagram of **where we are now**: the new tables highlighted, their neighbours faded.

The steps reuse the real models from `examples/schema.py`, the same ones the Story uses, so nothing here is a throwaway example.

## 1. The first table

Every schema starts somewhere. The Dormitory starts with `Region`, which points at itself so regions can nest (Lisbon inside Portugal):

<!-- dorm:schema Region -->
```python title="examples/schema.py · Region"
class Region(pg.Table):
    region_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[Code] = pg.col(unique=True)
    name: Col[str]
    parent_region_id: Col[int | None] = pg.col(default=None)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.ForeignKey(
                local_refs=(cls.parent_region_id,),
                ref_cols=(cls.region_id,),
                on_delete=pg.enums.OnDelete.SET_NULL,
                deferrable=True,
                initially_deferred=True,
            ),
        )
```
<!-- /dorm:schema -->

Plan it, read the plan, then apply it:

<!-- dorm:code mig_internship#first_table -->
```python title="examples/082_mig_internship.py · first_table" hl_lines="6 9 10 15"
async def first_table(pool: pg.Pool) -> None:
    # Step 1: one table. Ask for a plan first, read it, then apply it.
    title, tables = INTERNSHIP_STEPS[0]
    plan = await pgm.plan_migration(pool, tables, title=title)
    print(f"plan: {[op.op_kind for op in plan.ops]}")
    # => plan: ['create_table']
    for step in plan.steps:
        print(f"  {(step.sql or step.description).splitlines()[0].split(' (')[0]}")
    # =>   CREATE TABLE IF NOT EXISTS region
    # =>   CREATE INDEX IF NOT EXISTS ix_oplurktf
    rec = await pgm.sync_schema(pool, tables, title=title)
    assert rec is not None
    replan = await pgm.plan_migration(pool, tables)
    print(f"applied {rec.slug}; re-plan empty: {replan.is_empty}")
    # => applied <UTC_VER>_first_table; re-plan empty: True
```
<!-- /dorm:code -->

<!-- dorm:wire mig_internship -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 693 statements in 124 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
SELECT pg_class.oid, pg_class.relname, pg_class.relnamespace, pg_class.relkind, pg_class.relispartition, pg_class.relam, pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC;

-- ── round trip 2 ──
SELECT pg_class.oid, pg_class.relname, pg_class.relnamespace, pg_class.relkind, pg_class.relispartition, pg_class.relam, pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC;

-- ── round trip 3 ──
SELECT migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3;

-- ── round trip 4 ──
SELECT pg_class.oid, pg_class.relname, pg_class.relnamespace, pg_class.relkind, pg_class.relispartition, pg_class.relam, pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC;

-- ── round trip 5 ──
SELECT migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3;

-- ── round trip 6 · 3 statements pipelined ──
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6;
INSERT INTO _pgdorm.migration (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, locked_by, lease_expires_at, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence('_pgdorm.migration', 'migration_id')), $1, $2, $3, $4);
-- → 1 affected

-- ── round trip 7 · 11 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, true);
-- → 1 row
SELECT set_config($1, $2, true);
-- → 1 row
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row
CREATE TABLE IF NOT EXISTS region (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT,

  CONSTRAINT pk_rjsydubt PRIMARY KEY (region_id),
  CONSTRAINT uq_mkyshoqo UNIQUE (code),
  CONSTRAINT fk_czwvplpn FOREIGN KEY (parent_region_id)
    REFERENCES region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS ix_oplurktf
  ON region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;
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

-- ── round trip 8 ──
SELECT pg_class.oid, pg_class.relname, pg_class.relnamespace, pg_class.relkind, pg_class.relispartition, pg_class.relam, pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC;
-- → 1 row

-- ── round trip 9 · 7 statements pipelined ──
SELECT attrelid, attnum, attname, pg_catalog.format_type(atttypid, atttypmod), attnotnull, attidentity, attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC;
-- → 4 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 6 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 2 rows
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1);
SELECT view_nsp.nspname, view_cls.relname, view_cls.relkind, pg_depend.refobjid, pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4));
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 10 · 2 statements pipelined ──
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  schema_snapshot = $2,
  locked_by = $3,
  lease_expires_at = $4,
  finished_at = $5,
  duration_ms = $6
WHERE migration_id = $7
RETURNING migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected

-- ── round trip 11 ──
SELECT pg_class.oid, pg_class.relname, pg_class.relnamespace, pg_class.relkind, pg_class.relispartition, pg_class.relam, pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC;
-- → 1 row

-- ── round trip 12 · 7 statements pipelined ──
SELECT attrelid, attnum, attname, pg_catalog.format_type(atttypid, atttypmod), attnotnull, attidentity, attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC;
-- → 4 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 6 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 2 rows
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1);
SELECT view_nsp.nspname, view_cls.relname, view_cls.relkind, pg_depend.refobjid, pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4));
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 13 ──
SELECT pg_class.oid, pg_class.relname, pg_class.relnamespace, pg_class.relkind, pg_class.relispartition, pg_class.relam, pg_class.relrowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC;
-- → 1 row

-- ── round trip 14 · 7 statements pipelined ──
SELECT attrelid, attnum, attname, pg_catalog.format_type(atttypid, atttypmod), attnotnull, attidentity, attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC;
-- → 4 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 6 rows
SELECT pg_index.indrelid, pg_index.indexrelid, idx_cls.relname, pg_index.indkey, pg_index.indnatts, pg_index.indnkeyatts, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_am.amname, pg_catalog.pg_get_indexdef(pg_index.indexrelid), pg_index.indoption, pg_index.indnullsnotdistinct
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 2 rows
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1);
SELECT view_nsp.nspname, view_cls.relname, view_cls.relkind, pg_depend.refobjid, pg_depend.refobjsubid
FROM pg_catalog.pg_depend
JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4));
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- … 648 more statements in examples/__wire__/mig_internship.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Built the Dormitory schema from an empty database in seven reviewed migrations
> - [x] Read each plan before applying it, and proved every re-plan is empty
> - [x] Drew each step with `pg.to_svg_erd(..., focus=...)`: new tables highlighted, neighbours faded
> - [x] Read the build history back from the `_pgdorm` ledger and confirmed zero drift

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
| [← Act I · Blueprints & Guardrails](act1/index.md) | [Chapter 1 · Opening the Blueprints →](01_blueprints_and_sync.md) |
<!-- /dorm:nav -->
