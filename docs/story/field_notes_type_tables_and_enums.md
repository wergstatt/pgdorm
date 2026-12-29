# The Retired Room Category

<!-- dorm:hero -->
**Models, Types & Guardrails** · 🕛 Post-Launch · 15:10 · ⏱ 7 min read · 🥜🥜🥜◌◌

`TypeTable` · `SyncTypeTable` · `LockMode.NONE` · `RESTRICT 23001`

▶ Run it yourself: [`examples/type_table_evolution.py`](../../examples/type_table_evolution.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Post-Launch, 15:10. A neon sticky note from Management is slapped onto the lobby monitor: "Peak check-in! Launch `SUITE` and retire `POD` before the 16:00 herd arrives."*
>
> **👩‍💻 Maya (worried):** Otis, if `room_category` were a PostgreSQL `CREATE TYPE ... AS ENUM`, retiring `POD` at peak check-in would lock the entire table for a rewrite!
>
> **🦛 Otis (smug):** Good thing it isn't. In `pgdorm`, every `pgd.TypeTable` subclasses `IntEnum` directly and lives inside PostgreSQL as a strict 2-column `(room_category_type_id, code)` lookup table with `UNIQUE (code)` and an `ON DELETE RESTRICT` Foreign Key. Adding, renaming, and retiring are plain transactional DML — zero DDL locks, zero rewrites.
>
> **👩‍💻 Maya (happy):** Let's run the whole evolution live and compare it side-by-side against native `pg_enum`.

## Why `pgdorm` uses `TypeTable` instead of `CREATE TYPE ... AS ENUM`

PostgreSQL's native `CREATE TYPE ... AS ENUM` looks tempting at first glance, until a production schema needs to evolve under traffic:

| Operation | Native `CREATE TYPE ... AS ENUM` | `pgdorm` `pgd.TypeTable` (`IntEnum`) |
| :--- | :--- | :--- |
| **Add a value** | `ALTER TYPE ... ADD VALUE` — **cannot be used in the same transaction** (`SQLSTATE 55P04: unsafe use of new value`) | `SyncTypeTable` / `INSERT` (`LockMode.NONE`) — usable immediately in the **same transaction** |
| **Rename a value** | `ALTER TYPE ... RENAME VALUE` (DDL catalog lock) | `UPDATE room_category_type SET code = ...` (1 row, 0 rows touched on `room`) |
| **Remove a value** | **No `ALTER TYPE ... DROP VALUE` exists in PostgreSQL!** Requires a 5-step `CREATE TYPE __new` + `ALTER TABLE ... ALTER COLUMN TYPE ... USING ::text` (**`ACCESS EXCLUSIVE` full table & index rewrite**) | Reassign rows + `DELETE FROM room_category_type` in **1 RTT**; `ON DELETE RESTRICT` (`RestrictViolationError`, SQLSTATE `23001`) blocks orphans automatically |
| **Python ergonomics** | Separate enum & string-cast boilerplate | `class RoomCategoryType(pgd.TypeTable)` *is* the `IntEnum` — columns type as `Col[RoomCategoryType]` and auto-wire `ON DELETE RESTRICT` FKs (including multi-role `<role>_<type>_id` FKs) |

---

## 1. Adding `SUITE` with zero DDL locks

When Management adds `SUITE` on canonical `RoomCategoryType` + `Room`, `pgdm.plan_migration()` emits a single `SyncTypeTable` step with `LockMode.NONE`. Because it is plain DML, you can insert `SUITE` and immediately book a room with it inside the **exact same transaction** — no `55P04` error — while `room` keeps its compact `INT4` foreign key untouched:

<!-- dorm:code type_table_evolution#add_category_lock_free -->
```python title="examples/type_table_evolution.py · add_category_lock_free" hl_lines="52 71 82"
async def add_category_lock_free(pool: pgd.Pool) -> None:
    # 1. Seed canonical V1 categories and three active rooms in Lisbon.
    await pool.create_all(Region, Dormitory, RoomCategoryType, Room)
    dorm = await pool.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS",
                name="The Elephant Dormitory — Lisbon",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2024, 5, 1),
            )
        )
        .returning(Dormitory)
    )
    await pool.execute(
        pgd.insert_many(
            Room,
            [
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="101",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                ),
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="201",
                    floor=2,
                    room_category_type_id=RoomCategory.POD,
                    max_guests=2,
                ),
                Room(
                    dormitory_id=dorm.dormitory_id,
                    number="301",
                    floor=3,
                    room_category_type_id=RoomCategory.PRIVATE,
                    max_guests=3,
                ),
            ],
        )
    )

    # 2. Plan & apply V1 -> V2: adding SUITE is pure DML (SyncTypeTable, LockMode.NONE)
    #    — zero ALTER TYPE, zero ACCESS EXCLUSIVE lock.
    plan = await pgdm.plan_migration(pool, (Region, Dormitory, V2.RoomCategoryType, V2Tables.Room))
    locks = sorted({step.lock_mode.name for step in plan.steps})
    print(f"evolution plan: steps={len(plan.steps)}, locks={locks}")
    # => evolution plan: steps=1, locks=['NONE']

    await pgdm.sync_schema(
        pool, (Region, Dormitory, V2.RoomCategoryType, V2Tables.Room), title="add_suite_category"
    )
    suite = await pool.one(
        pgd.insert(V2Tables.Room)
        .values(
            V2Tables.Room(
                dormitory_id=dorm.dormitory_id,
                number="401",
                floor=4,
                room_category_type_id=V2.RoomCategoryType.SUITE,
                max_guests=4,
            )
        )
        .returning(V2Tables.Room)
    )
    print(f"added category: {suite.number}={suite.room_category_type_id.name}")
    # => added category: 401=SUITE

    # 3. Join Room -> RoomCategoryType via USING (room_category_type_id).
    rows = await pool.all(
        pgd.select(V2Tables.Room)
        .join(V2.RoomCategoryType)
        .columns(V2Tables.Room.number, V2.RoomCategoryType.code)
        .order_by(V2Tables.Room.number.asc())
    )
    board = ", ".join(f"{num}:{code}" for num, code in rows)
    print(f"board: {board}")
    # => board: 101:bunk, 201:pod, 301:private, 401:suite
```
<!-- /dorm:code -->

**What just happened**

- `plan_migration()` reported `locks=['NONE']` — no `ALTER TYPE`, no catalog lock, no table rewrite.
- Room `401` was inserted with `V2.RoomCategoryType.SUITE` in the very same transaction that added the category.
- Room `301` keeps its compact `INT4` foreign key untouched and joins cleanly to `private`.

---

## 2. Retiring `POD` — Foreign Key safety vs. 5-step `ENUM` rewrite

Retiring a category is where native `pg_enum` hurts most: PostgreSQL has **no `ALTER TYPE ... DROP VALUE`**. Dropping a value from a native `ENUM` forces a 5-step migration:

```sql
-- Native pg_enum removal requires an ACCESS EXCLUSIVE full table & index rewrite:
CREATE TYPE room_category_new AS ENUM ('bunk', 'private', 'penthouse', 'suite');
UPDATE room SET category = 'private' WHERE category = 'pod';
ALTER TABLE room
  ALTER COLUMN category TYPE room_category_new USING category::text::room_category_new; -- ACCESS EXCLUSIVE!
DROP TYPE room_category;
ALTER TYPE room_category_new RENAME TO room_category;
```

With a `pgd.TypeTable`, PostgreSQL's own Foreign Key protects you from leaving orphaned rows (`pgd.errors.RestrictViolationError`, `SQLSTATE 23001`), and retiring `POD` is a plain transactional `UPDATE` + `DELETE` with zero table rewrite:

<!-- dorm:code type_table_evolution#retire_category_safely -->
```python title="examples/type_table_evolution.py · retire_category_safely" hl_lines="12 33"
async def retire_category_safely(pool: pgd.Pool) -> None:
    # 1. PostgreSQL's Foreign Key blocks retiring POD while room 201 still references it.
    try:
        await pgdm.sync_schema(
            pool,
            (Region, Dormitory, V3.RoomCategoryType, V3Tables.Room),
            title="retire_pod_blocked",
            policy=pgdm.MigrationPolicy(allow_destructive=True),
        )
    except pgd.errors.RestrictViolationError as exc:
        print(f"orphan blocked: sqlstate={exc.sqlstate} table={exc.table_name}")
        # => orphan blocked: sqlstate=23001 table=room

    # 2. Reassign room 201 to PRIVATE, then sync V3 to prune POD with zero table rewrite.
    await pool.execute(
        pgd.update(V2Tables.Room)
        .set(room_category_type_id=V2.RoomCategoryType.PRIVATE)
        .where(V2Tables.Room.room_category_type_id == V2.RoomCategoryType.POD)
    )
    await pgdm.sync_schema(
        pool,
        (Region, Dormitory, V3.RoomCategoryType, V3Tables.Room),
        title="retire_pod_category",
        policy=pgdm.MigrationPolicy(allow_destructive=True),
    )
    remaining = [
        cat.code
        for cat in await pool.all(
            pgd.select(V3.RoomCategoryType).order_by(V3.RoomCategoryType.pk.asc())
        )
    ]
    print(f"retired POD; active={remaining}")
    # => retired POD; active=['bunk', 'private', 'penthouse', 'suite']
```
<!-- /dorm:code -->

> [!TIP]
> **🦛 Otis's basement: Adopting existing PostgreSQL `ENUM`s**
>
> Inheriting a database that already uses `CREATE TYPE ... AS ENUM`? See [Adopting Existing Databases](../assimilation/index.md) and [Porting Existing Apps](../guide/porting-existing-apps.md) for how to keep legacy enum columns via `pgd.types.CustomType(pg_type=...)` or migrate them cleanly to `pgd.TypeTable` via expand-contract.

---

## What PostgreSQL actually received

<!-- dorm:wire type_table_evolution -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 160 statements in 32 round trips (captured live on PostgreSQL)</summary>

```sql
-- ⚙ schema setup (create_all): 13 statements omitted · full transcript in examples/__wire__/type_table_evolution.sql

-- ── round trip 1 ──
INSERT INTO core.dormitory (region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING dormitory_id, region_id, code, name, city, country, timezone, check_in, check_out, city_tax, opened_on;
-- → 1 row

-- ── round trip 2 ──
INSERT INTO ops.room (dormitory_id, number, floor, room_category_type_id, max_weight_kg, max_guests, amenities, out_of_service)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8), ($9, $10, $11, $12, $13, $14, $15, $16), ($17, $18, $19, $20, $21, $22, $23, $24);
-- → 3 affected

-- ── round trip 3 · 3 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
-- → 2 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
-- → 4 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 4 · 9 statements pipelined ──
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
-- → 26 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 5 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3;
-- → 38 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 12 rows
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
SELECT cast(room_category_type_id AS TEXT), code
FROM core.room_category_type;
-- → 4 rows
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
-- → 4 rows

-- ── round trip 5 · 12 statements pipelined ──
BEGIN;
CREATE TEMP TABLE dormitory (
  dormitory_id BIGINT,
  region_id BIGINT,
  code VARCHAR(8),
  name TEXT,
  city TEXT,
  country VARCHAR(2),
  timezone TEXT,
  check_in TIME DEFAULT '15:00:00'::time,
  check_out TIME DEFAULT '11:00:00'::time,
  city_tax NUMERIC(10, 2) DEFAULT 2.50,
  opened_on DATE
) ON COMMIT DROP;
CREATE INDEX _pgd_cix_0_0
  ON pg_temp.dormitory (region_id)
  WHERE region_id IS NOT NULL;
CREATE TEMP TABLE region (
  region_id BIGINT,
  code VARCHAR(8),
  name TEXT,
  parent_region_id BIGINT
) ON COMMIT DROP;
CREATE INDEX _pgd_cix_1_0
  ON pg_temp.region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;
CREATE TEMP TABLE room (
  room_id BIGINT,
  dormitory_id BIGINT,
  number VARCHAR(8),
  floor SMALLINT,
  room_category_type_id INTEGER,
  max_weight_kg INTEGER DEFAULT 6000,
  max_guests SMALLINT,
  amenities TEXT[],
  out_of_service BOOLEAN DEFAULT false,

  CONSTRAINT ck__room__max_weight_kg_500__ympyuu CHECK (max_weight_kg >= 500),
  CONSTRAINT ck__room__max_guests_between_1_and_8__rklvfl CHECK (max_guests BETWEEN 1 AND 8)
) ON COMMIT DROP;
CREATE INDEX _pgd_cix_2_0
  ON pg_temp.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname, pg_attribute.attgenerated
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2) AND pg_attribute.attnum > $3;
-- → 24 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2);
-- → 5 rows
SELECT pg_class.relname, pg_constraint.conname, pg_get_constraintdef(pg_constraint.oid, $1)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relpersistence = $2 AND pg_class.relname = ANY($3);
-- → 2 rows
SELECT tbl_rel.relname AS tbl_relname, idx_rel.relname AS idx_relname, pg_index.indisunique, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE tbl_rel.relpersistence = $1 AND tbl_rel.relname = ANY($2);
-- → 3 rows
COMMIT;

-- ── round trip 6 · 3 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
-- → 2 rows
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition, pg_class.reloptions
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
-- → 4 rows
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 7 · 9 statements pipelined ──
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
-- → 26 rows
SELECT pg_attrdef.adrelid, pg_attrdef.adnum, pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 5 rows
SELECT pg_constraint.conrelid, pg_constraint.conname, pg_constraint.contype, pg_constraint.conkey, pg_constraint.confrelid, pg_constraint.confkey, pg_constraint.convalidated, pg_constraint.conenforced, pg_constraint.condeferrable, pg_constraint.condeferred, pg_constraint.conperiod, pg_get_constraintdef(pg_constraint.oid, $1), ref_ns.nspname AS ref_schema, ref_cls.relname AS ref_table
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
LEFT JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_namespace.nspname = ANY($2) AND pg_constraint.conparentid = $3;
-- → 38 rows
SELECT pg_index.indrelid, idx_rel.relname, pg_index.indisunique, pg_index.indisprimary, pg_index.indisvalid, pg_index.indnullsnotdistinct, idx_rel.reloptions, pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class AS tbl_rel ON pg_index.indrelid = tbl_rel.oid
JOIN pg_catalog.pg_namespace ON tbl_rel.relnamespace = pg_namespace.oid
JOIN pg_catalog.pg_class AS idx_rel ON pg_index.indexrelid = idx_rel.oid
WHERE pg_namespace.nspname = ANY($1);
-- → 12 rows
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
SELECT cast(room_category_type_id AS TEXT), code
FROM core.room_category_type;
-- → 4 rows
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
-- → 4 rows

-- ── round trip 8 ──
SELECT fingerprint
FROM _pgdm.ledger_layout
LIMIT $1;
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 42P01

-- ── round trip 9 · 28 statements pipelined ──
BEGIN;
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row
CREATE SCHEMA IF NOT EXISTS _pgdm;
CREATE TABLE IF NOT EXISTS _pgdm.migration_mode_type (
  migration_mode_type_id INTEGER NOT NULL,
  code TEXT NOT NULL CONSTRAINT uq__migration_mode_type__code__wlucdl UNIQUE,

  CONSTRAINT pk__migration_mode_type__migration_mode_type_id__egujkm PRIMARY KEY (migration_mode_type_id)
);
CREATE TABLE IF NOT EXISTS _pgdm.migration_status_type (
  migration_status_type_id INTEGER NOT NULL,
  code TEXT NOT NULL CONSTRAINT uq__migration_status_type__code__ybksli UNIQUE,

  CONSTRAINT pk__migration_status_type__migration_status_type_id__ntaslx PRIMARY KEY (migration_status_type_id)
);
CREATE TABLE IF NOT EXISTS _pgdm.migration_event_type (
  migration_event_type_id INTEGER NOT NULL,
  code TEXT NOT NULL CONSTRAINT uq__migration_event_type__code__xxmqtq UNIQUE,

  CONSTRAINT pk__migration_event_type__migration_event_type_id__jgmecq PRIMARY KEY (migration_event_type_id)
);
CREATE TABLE IF NOT EXISTS _pgdm.lock_mode_type (
  lock_mode_type_id INTEGER NOT NULL,
  code TEXT NOT NULL CONSTRAINT uq__lock_mode_type__code__iaukzx UNIQUE,

  CONSTRAINT pk__lock_mode_type__lock_mode_type_id__fpiwcl PRIMARY KEY (lock_mode_type_id)
);
CREATE TABLE IF NOT EXISTS _pgdm.hazard_level_type (
  hazard_level_type_id INTEGER NOT NULL,
  code TEXT NOT NULL CONSTRAINT uq__hazard_level_type__code__emlpvk UNIQUE,

  CONSTRAINT pk__hazard_level_type__hazard_level_type_id__yhwdmm PRIMARY KEY (hazard_level_type_id)
);
CREATE TABLE IF NOT EXISTS _pgdm.ledger_layout (
  ledger_layout_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  layout_version BIGINT NOT NULL,
  fingerprint UUID NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk__ledger_layout__ledger_layout_id__wazncv PRIMARY KEY (ledger_layout_id)
);
CREATE TABLE IF NOT EXISTS _pgdm.migration_record (
  migration_record_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  target_schema TEXT NOT NULL,
  version TEXT NOT NULL,
  parent_version TEXT,
  title TEXT NOT NULL,
  migration_mode_type_id INTEGER NOT NULL,
  migration_status_type_id INTEGER NOT NULL,
  checksum UUID NOT NULL,
  managed_schemas TEXT[],
  managed_roles TEXT[],
  before_snapshot_hash TEXT,
  after_snapshot_hash TEXT,
  locked_by TEXT,
  lease_expires_at TIMESTAMPTZ,
  backend_pid BIGINT,
  backend_start TIMESTAMPTZ,
  started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at TIMESTAMPTZ,
  duration_ms BIGINT,
  error_detail TEXT,

  CONSTRAINT pk__migration_record__migration_record_id__pfjrvb PRIMARY KEY (migration_record_id),
  CONSTRAINT fk__migration_record__migration_mode_type_id__migratio___yxcjfa FOREIGN KEY (migration_mode_type_id)
    REFERENCES _pgdm.migration_mode_type (migration_mode_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk__migration_record__migration_status_type_id__migrat___idsosp FOREIGN KEY (migration_status_type_id)
    REFERENCES _pgdm.migration_status_type (migration_status_type_id) ON DELETE RESTRICT
);
CREATE UNIQUE INDEX IF NOT EXISTS uq__migration_record__running_schema
  ON _pgdm.migration_record (target_schema)
  WHERE migration_status_type_id = 1;
CREATE INDEX IF NOT EXISTS ix__migration_record__migration_mode_type_id__baqard
  ON _pgdm.migration_record (migration_mode_type_id);
CREATE INDEX IF NOT EXISTS ix__migration_record__migration_status_type_id__ajqyax
  ON _pgdm.migration_record (migration_status_type_id);
CREATE TABLE IF NOT EXISTS _pgdm.migration_step_record (
  migration_step_record_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  migration_record_id BIGINT NOT NULL,
  step_index BIGINT NOT NULL,
  op_kind TEXT NOT NULL,
  target_table TEXT,
  sql_text TEXT,
  lock_mode_type_id INTEGER NOT NULL,
  hazard_level_type_id INTEGER NOT NULL,
  transactional BOOLEAN NOT NULL,
  migration_status_type_id INTEGER NOT NULL,
  duration_ms BIGINT NOT NULL DEFAULT 0,
  executed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  error_detail TEXT,

  CONSTRAINT pk__migration_step_record__migration_step_record_id__gpczqs PRIMARY KEY (migration_step_record_id),
  CONSTRAINT fk__migration_step_record__migration_record_id__migrat___bgjztr FOREIGN KEY (migration_record_id)
    REFERENCES _pgdm.migration_record (migration_record_id) ON DELETE CASCADE,
  CONSTRAINT fk__migration_step_record__lock_mode_type_id__lock_mod___gampjp FOREIGN KEY (lock_mode_type_id)
    REFERENCES _pgdm.lock_mode_type (lock_mode_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk__migration_step_record__hazard_level_type_id__hazar___uzquvn FOREIGN KEY (hazard_level_type_id)
    REFERENCES _pgdm.hazard_level_type (hazard_level_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk__migration_step_record__migration_status_type_id__m___ecvreo FOREIGN KEY (migration_status_type_id)
    REFERENCES _pgdm.migration_status_type (migration_status_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix__migration_step_record__migration_record_id__ofvvwc
  ON _pgdm.migration_step_record (migration_record_id);
CREATE INDEX IF NOT EXISTS ix__migration_step_record__lock_mode_type_id__duomvw
  ON _pgdm.migration_step_record (lock_mode_type_id);
CREATE INDEX IF NOT EXISTS ix__migration_step_record__hazard_level_type_id__mczxyo
  ON _pgdm.migration_step_record (hazard_level_type_id);
CREATE INDEX IF NOT EXISTS ix__migration_step_record__migration_status_type_id__vsargt
  ON _pgdm.migration_step_record (migration_status_type_id);
CREATE TABLE IF NOT EXISTS _pgdm.migration_event_record (
  migration_event_record_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  migration_record_id BIGINT NOT NULL,
  migration_event_type_id INTEGER NOT NULL,
  step_index BIGINT,
  duration_ms BIGINT,
  detail TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),

  CONSTRAINT pk__migration_event_record__migration_event_record_id__lhoqnp PRIMARY KEY (migration_event_record_id),
  CONSTRAINT fk__migration_event_record__migration_record_id__migra___hdrqkm FOREIGN KEY (migration_record_id)
    REFERENCES _pgdm.migration_record (migration_record_id) ON DELETE CASCADE,
  CONSTRAINT fk__migration_event_record__migration_event_type_id__m___mfrvbw FOREIGN KEY (migration_event_type_id)
    REFERENCES _pgdm.migration_event_type (migration_event_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix__migration_event_record__migration_record_id__paomxn
  ON _pgdm.migration_event_record (migration_record_id);
CREATE INDEX IF NOT EXISTS ix__migration_event_record__migration_event_type_id__raeupi
  ON _pgdm.migration_event_record (migration_event_type_id);
INSERT INTO _pgdm.migration_mode_type (migration_mode_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (migration_mode_type_id) DO NOTHING;
-- → 3 affected
INSERT INTO _pgdm.migration_status_type (migration_status_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6)
ON CONFLICT (migration_status_type_id) DO NOTHING;
-- → 3 affected
INSERT INTO _pgdm.migration_event_type (migration_event_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8), ($9, $10), ($11, $12), ($13, $14)
ON CONFLICT (migration_event_type_id) DO NOTHING;
-- → 7 affected
INSERT INTO _pgdm.lock_mode_type (lock_mode_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8), ($9, $10), ($11, $12), ($13, $14), ($15, $16), ($17, $18)
ON CONFLICT (lock_mode_type_id) DO NOTHING;
-- → 9 affected
INSERT INTO _pgdm.hazard_level_type (hazard_level_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (hazard_level_type_id) DO NOTHING;
-- → 4 affected
INSERT INTO _pgdm.ledger_layout (ledger_layout_id, layout_version, fingerprint)
VALUES ($1, $2, $3)
ON CONFLICT (ledger_layout_id) DO UPDATE SET
  layout_version = EXCLUDED.layout_version,
  fingerprint = EXCLUDED.fingerprint;
-- → 1 affected
COMMIT;

-- … 93 more statements in examples/__wire__/type_table_evolution.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Planned a `TypeTable` evolution with `LockMode.NONE` (`SyncTypeTable`)
> - [x] Added `SUITE` and used it immediately in the same transaction (impossible with `ALTER TYPE ... ADD VALUE`, `55P04`)
> - [x] Joined existing `room` rows to `room_category_type` cleanly without altering `room`
> - [x] Verified Foreign Key orphan protection (`RestrictViolationError`, `23001`) and retired `POD` after reassigning room `201` with zero table rewrite

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/docs/test_field_notes_enums.py`](../../tests/integration/docs/test_field_notes_enums.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
|  | [Schema Guardrails & UniqueNulls →](field_notes_schema_guardrails.md) |
<!-- /dorm:nav -->
