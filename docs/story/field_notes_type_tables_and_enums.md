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
> **🦛 Otis (smug):** Good thing it isn't. In `pgdorm`, every `pg.TypeTable` subclasses `IntEnum` directly and lives inside PostgreSQL as a strict 2-column `(room_category_type_id, code)` lookup table with `UNIQUE (code)` and an `ON DELETE RESTRICT` Foreign Key. Adding, renaming, and retiring are plain transactional DML — zero DDL locks, zero rewrites.
>
> **👩‍💻 Maya (happy):** Let's run the whole evolution live and compare it side-by-side against native `pg_enum`.

## Why `pgdorm` uses `TypeTable` instead of `CREATE TYPE ... AS ENUM`

PostgreSQL's native `CREATE TYPE ... AS ENUM` looks tempting at first glance, until a production schema needs to evolve under traffic:

| Operation | Native `CREATE TYPE ... AS ENUM` | `pgdorm` `pg.TypeTable` (`IntEnum`) |
| :--- | :--- | :--- |
| **Add a value** | `ALTER TYPE ... ADD VALUE` — **cannot be used in the same transaction** (`SQLSTATE 55P04: unsafe use of new value`) | `SyncTypeTable` / `INSERT` (`LockMode.NONE`) — usable immediately in the **same transaction** |
| **Rename a value** | `ALTER TYPE ... RENAME VALUE` (DDL catalog lock) | `UPDATE room_category_type SET code = ...` (1 row, 0 rows touched on `room`) |
| **Remove a value** | **No `ALTER TYPE ... DROP VALUE` exists in PostgreSQL!** Requires a 5-step `CREATE TYPE __new` + `ALTER TABLE ... ALTER COLUMN TYPE ... USING ::text` (**`ACCESS EXCLUSIVE` full table & index rewrite**) | Reassign rows + `DELETE FROM room_category_type` in **1 RTT**; `ON DELETE RESTRICT` (`RestrictViolationError`, SQLSTATE `23001`) blocks orphans automatically |
| **Python ergonomics** | Separate enum & string-cast boilerplate | `class RoomCategoryType(pg.TypeTable)` *is* the `IntEnum` — columns type as `Col[RoomCategoryType]` and auto-wire `ON DELETE RESTRICT` FKs (including multi-role `<role>_<type>_id` FKs) |

---

## 1. Adding `SUITE` with zero DDL locks

When Management adds `SUITE` on canonical `RoomCategoryType` + `Room`, `pgm.plan_migration()` emits a single `SyncTypeTable` step with `LockMode.NONE`. Because it is plain DML, you can insert `SUITE` and immediately book a room with it inside the **exact same transaction** — no `55P04` error — while `room` keeps its compact `INT4` foreign key untouched:

<!-- dorm:code type_table_evolution#add_category_lock_free -->
```python title="examples/type_table_evolution.py · add_category_lock_free" hl_lines="52 71 82"
async def add_category_lock_free(pool: pg.Pool) -> None:
    # 1. Seed canonical V1 categories and three active rooms in Lisbon.
    await pool.create_all(Region, Dormitory, RoomCategoryType, Room)
    dorm = await pool.one(
        pg.insert(Dormitory)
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
        pg.insert_many(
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
    plan = await pgm.plan_migration(pool, (Region, Dormitory, V2.RoomCategoryType, V2Tables.Room))
    locks = sorted({step.lock_mode.name for step in plan.steps})
    print(f"evolution plan: steps={len(plan.steps)}, locks={locks}")
    # => evolution plan: steps=1, locks=['NONE']

    await pgm.sync_schema(
        pool, (Region, Dormitory, V2.RoomCategoryType, V2Tables.Room), title="add_suite_category"
    )
    suite = await pool.one(
        pg.insert(V2Tables.Room)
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
        pg.select(V2Tables.Room)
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

With a `pg.TypeTable`, PostgreSQL's own Foreign Key protects you from leaving orphaned rows (`pg.RestrictViolationError`, `SQLSTATE 23001`), and retiring `POD` is a plain transactional `UPDATE` + `DELETE` with zero table rewrite:

<!-- dorm:code type_table_evolution#retire_category_safely -->
```python title="examples/type_table_evolution.py · retire_category_safely" hl_lines="12 33"
async def retire_category_safely(pool: pg.Pool) -> None:
    # 1. PostgreSQL's Foreign Key blocks retiring POD while room 201 still references it.
    try:
        await pgm.sync_schema(
            pool,
            (Region, Dormitory, V3.RoomCategoryType, V3Tables.Room),
            title="retire_pod_blocked",
            policy=pgm.MigrationPolicy(allow_destructive=True),
        )
    except pg.RestrictViolationError as exc:
        print(f"orphan blocked: sqlstate={exc.sqlstate} table={exc.table_name}")
        # => orphan blocked: sqlstate=23001 table=room

    # 2. Reassign room 201 to PRIVATE, then sync V3 to prune POD with zero table rewrite.
    await pool.execute(
        pg.update(V2Tables.Room)
        .set(room_category_type_id=V2.RoomCategoryType.PRIVATE)
        .where(V2Tables.Room.room_category_type_id == V2.RoomCategoryType.POD)
    )
    await pgm.sync_schema(
        pool,
        (Region, Dormitory, V3.RoomCategoryType, V3Tables.Room),
        title="retire_pod_category",
        policy=pgm.MigrationPolicy(allow_destructive=True),
    )
    remaining = [
        cat.code
        for cat in await pool.all(
            pg.select(V3.RoomCategoryType).order_by(V3.RoomCategoryType.pk.asc())
        )
    ]
    print(f"retired POD; active={remaining}")
    # => retired POD; active=['bunk', 'private', 'penthouse', 'suite']
```
<!-- /dorm:code -->

> [!TIP]
> **🦛 Otis's basement: Adopting existing PostgreSQL `ENUM`s**
>
> Inheriting a database that already uses `CREATE TYPE ... AS ENUM`? See [Adopting Existing Databases](../assimilation/index.md) and [Porting Existing Apps](../guide/porting-existing-apps.md) for how to keep legacy enum columns via `pg.CustomType(pg_type=...)` or migrate them cleanly to `pg.TypeTable` via expand-contract.

---

## What PostgreSQL actually received

<!-- dorm:wire type_table_evolution -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 176 statements in 40 round trips (captured live on PostgreSQL)</summary>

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

-- ── round trip 3 · 4 statements pipelined ──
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
-- → 4 rows
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1 AND classid = $2;
-- → 2 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 4 · 8 statements pipelined ──
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
FROM pg_catalog.pg_attribute
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC;
-- → 26 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 3 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 38 rows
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
SELECT cast(room_category_type_id AS INTEGER), code
FROM core.room_category_type
ORDER BY room_category_type_id ASC;
-- → 4 rows

-- ── round trip 5 ──
SELECT pg_constraint.conname, src_ns.nspname, src_cls.relname, ref_ns.nspname, ref_cls.relname
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class AS src_cls ON pg_constraint.conrelid = src_cls.oid
JOIN pg_catalog.pg_namespace AS src_ns ON src_cls.relnamespace = src_ns.oid
JOIN pg_catalog.pg_class AS ref_cls ON pg_constraint.confrelid = ref_cls.oid
JOIN pg_catalog.pg_namespace AS ref_ns ON ref_cls.relnamespace = ref_ns.oid
WHERE pg_constraint.conparentid = $1 AND (src_ns.nspname = ANY($2) AND (NOT (ref_ns.nspname = ANY($3))) OR ref_ns.nspname = ANY($4) AND (NOT (src_ns.nspname = ANY($5))))
ORDER BY pg_constraint.conname ASC;

-- ── round trip 6 · 12 statements pipelined ──
BEGIN;
CREATE TEMP TABLE _pgdorm_canon_0 (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT
) ON COMMIT DROP;
CREATE TEMP TABLE _pgdorm_canon_1 (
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
CREATE TEMP TABLE _pgdorm_canon_2 (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number CHARACTER VARYING(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT ck__room__max_guests_between_1_and_8__pudrvr CHECK (max_guests BETWEEN 1 AND 8),
  CONSTRAINT ck__room__max_weight_kg_500__zbetsi CHECK (max_weight_kg >= 500)
) ON COMMIT DROP;
CREATE INDEX IF NOT EXISTS _pgdorm_cix_0_0
  ON pg_temp._pgdorm_canon_0 (parent_region_id)
  WHERE parent_region_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS _pgdorm_cix_1_0
  ON pg_temp._pgdorm_canon_1 (region_id)
  WHERE region_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS _pgdorm_cix_2_0
  ON pg_temp._pgdorm_canon_2 (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2;
-- → 24 rows
SELECT pg_class.relname, pg_attrdef.adnum, pg_catalog.pg_get_expr(pg_attrdef.adbin, pg_attrdef.adrelid)
FROM pg_catalog.pg_attrdef
JOIN pg_catalog.pg_class ON pg_attrdef.adrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1);
-- → 3 rows
SELECT pg_class.relname, pg_constraint.conname, pg_catalog.pg_get_constraintdef(pg_constraint.oid)
FROM pg_catalog.pg_constraint
JOIN pg_catalog.pg_class ON pg_constraint.conrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_constraint.contype = $2;
-- → 2 rows
SELECT pg_class.relname, idx_cls.relname, pg_index.indkey, pg_index.indnkeyatts, pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid), pg_catalog.pg_get_indexdef(pg_index.indexrelid)
FROM pg_catalog.pg_index
JOIN pg_catalog.pg_class ON pg_index.indrelid = pg_class.oid
JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1);
-- → 3 rows
COMMIT;

-- ── round trip 7 · 4 statements pipelined ──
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
-- → 4 rows
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1 AND classid = $2;
-- → 2 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 8 · 8 statements pipelined ──
SELECT pg_attribute.attrelid, pg_attribute.attnum, pg_attribute.attname, pg_catalog.format_type(pg_attribute.atttypid, pg_attribute.atttypmod), pg_attribute.attnotnull, pg_attribute.attidentity, pg_attribute.attgenerated, pg_attribute.atttypid, pg_attribute.attndims, pg_namespace.nspname, pg_collation.collname, coll_ns.nspname
FROM pg_catalog.pg_attribute
LEFT JOIN pg_catalog.pg_type ON pg_attribute.atttypid = pg_type.oid
LEFT JOIN pg_catalog.pg_namespace ON pg_type.typnamespace = pg_namespace.oid
LEFT JOIN pg_catalog.pg_collation ON pg_attribute.attcollation = pg_collation.oid
LEFT JOIN pg_catalog.pg_namespace AS coll_ns ON pg_collation.collnamespace = coll_ns.oid
WHERE pg_attribute.attrelid = ANY($1) AND pg_attribute.attnum > $2 AND pg_attribute.attisdropped = $3
ORDER BY pg_attribute.attrelid ASC, pg_attribute.attnum ASC;
-- → 26 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 3 rows
SELECT conrelid, conname, contype, convalidated, conkey, confrelid, confkey, confdeltype, confdelsetcols, conindid, pg_catalog.pg_get_constraintdef(oid), condeferrable, condeferred, conenforced, conperiod
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 38 rows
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
SELECT cast(room_category_type_id AS INTEGER), code
FROM core.room_category_type
ORDER BY room_category_type_id ASC;
-- → 4 rows

-- ── round trip 9 ──
SELECT ledger_layout_id, fingerprint
FROM _pgdorm.ledger_layout;
-- ✗ PostgreSQL rejected this round trip: SQLSTATE 42P01

-- … 136 more statements in examples/__wire__/type_table_evolution.sql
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
| [← Stability & SemVer Policy](../guide/stability-and-semver.md) | [Schema Guardrails & UniqueNulls →](field_notes_schema_guardrails.md) |
<!-- /dorm:nav -->
