# Field Note 2 — The Retired Room Category

<!-- dorm:hero -->
**Field Notes · ORM Design** · 🕛 Post-Launch · 15:10 · ⏱ 7 min read · 🥜🥜🥜◌◌

`TypeTable` · `SyncTypeTable` · `LockMode.NONE` · `RESTRICT 23001` · `assimilate_enums`

▶ Run it yourself: [`examples/210_type_table_evolution.py`](../../examples/210_type_table_evolution.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=basement -->
> *Post-Launch, 15:10. A neon sticky note from Management is slapped onto the lobby monitor: "Peak check-in! Launch `SUITE` and retire `POD` before the 16:00 herd arrives."*
>
> **👩‍💻 Maya (worried):** Ferris, if `room_category` were a PostgreSQL `CREATE TYPE ... AS ENUM`, retiring `POD` at peak check-in would lock the entire table for a rewrite!
>
> **🦀 Ferris (smug):** Good thing it isn't. In `pgdorm`, every `pg.TypeTable` subclasses `IntEnum` directly and lives inside PostgreSQL as a strict 2-column `(room_category_type_id, code)` lookup table with `UNIQUE (code)` and an `ON DELETE RESTRICT` Foreign Key. Adding, renaming, and retiring are plain transactional DML — zero DDL locks, zero rewrites.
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
```python title="examples/210_type_table_evolution.py · add_category_lock_free" hl_lines="52 71 82"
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
- Room `401` was inserted with `RoomCategoryV2.ICE_GROTTO` in the very same transaction that created the category.
- Room `301` still holds `category = 3`, which now joins to `thermal_suite`.

---

## 2. Retiring `POD` — Foreign Key safety vs. 5-step `ENUM` rewrite

Retiring a category is where native `pg_enum` hurts most: PostgreSQL has **no `ALTER TYPE ... DROP VALUE`**. Dropping a value from a native `ENUM` forces a 5-step migration:

```sql
-- Native pg_enum removal requires an ACCESS EXCLUSIVE full table & index rewrite:
CREATE TYPE room_category_new AS ENUM ('bunk', 'thermal_suite', 'penthouse', 'ice_grotto');
UPDATE room SET category = 'thermal_suite' WHERE category = 'pod';
ALTER TABLE room
  ALTER COLUMN category TYPE room_category_new USING category::text::room_category_new; -- ACCESS EXCLUSIVE!
DROP TYPE suite_tier;
ALTER TYPE suite_tier_new RENAME TO suite_tier;
```

With a `pg.TypeTable`, PostgreSQL's own Foreign Key protects you from leaving orphaned rows (`SQLSTATE 23503`), and retiring `HAMMOCK_LOFT` is a 1-RTT pipelined `UPDATE` + `DELETE`:

<!-- dorm:code type_table_evolution#retire_category_safely -->
```python title="examples/210_type_table_evolution.py · retire_category_safely" hl_lines="11 29"
async def retire_category_safely(pool: pg.Pool) -> None:
    # 1. PostgreSQL's Foreign Key blocks retiring POD while room 201 still references it.
    try:
        await pgm.sync_schema(
            pool,
            (Region, Dormitory, V3.RoomCategoryType, V3Tables.Room),
            title="retire_pod_blocked",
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
        pool, (Region, Dormitory, V3.RoomCategoryType, V3Tables.Room), title="retire_pod_category"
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
> **🦀 Ferris' basement: Migrating off existing PostgreSQL `ENUM`s**
>
> Inheriting a legacy database that already uses `CREATE TYPE ... AS ENUM`? Pass `assimilate_enums=True` to `pgm.scaffold_from_db(pool, mode=pgm.enums.ScaffoldMode.ASSIMILATE, assimilate_enums=True)` (see [Field Note 4](field_notes_legacy_assimilation.md)) to generate `IntEnum` + `pg.TypeTable` definitions automatically.

---

## What PostgreSQL actually received

<!-- dorm:wire type_table_evolution -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 224 statements in 112 round trips (captured live on PostgreSQL)</summary>

```sql
-- ⚙ schema setup (create_all): 6 statements omitted · full transcript in examples/__wire__/type_table_evolution.sql

-- ── round trip 1 ──
INSERT INTO room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (room_category_type_id) DO NOTHING;
-- → 4 affected

-- ── round trip 2 ──
CREATE TABLE IF NOT EXISTS room (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number VARCHAR(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk_firfkjph PRIMARY KEY (room_id),
  CONSTRAINT uq_shlxfdur UNIQUE (dormitory_id, number),
  CONSTRAINT fk_jwckuaya FOREIGN KEY (dormitory_id) REFERENCES dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk_bychcyoy FOREIGN KEY (room_category_type_id) REFERENCES room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500),
  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8)
);

-- ── round trip 3 ──
CREATE INDEX IF NOT EXISTS ix_cgjpzwul
  ON room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;

-- ── round trip 4 ──
CREATE INDEX IF NOT EXISTS ix_hmmggazq
  ON room (room_category_type_id);

-- ── round trip 5 ──
COMMIT;

-- ── round trip 6 ──
INSERT INTO dormitory (
  region_id,
  code,
  name,
  city,
  country,
  timezone,
  check_in,
  check_out,
  city_tax,
  opened_on
)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
RETURNING
  dormitory_id,
  region_id,
  code,
  name,
  city,
  country,
  timezone,
  check_in,
  check_out,
  city_tax,
  opened_on;
-- → 1 row

-- ── round trip 7 ──
INSERT INTO room (
  dormitory_id,
  number,
  floor,
  room_category_type_id,
  max_weight_kg,
  max_guests,
  amenities,
  out_of_service
)
VALUES
  ($1, $2, $3, $4, $5, $6, $7, $8),
  ($9, $10, $11, $12, $13, $14, $15, $16),
  ($17, $18, $19, $20, $21, $22, $23, $24);
-- → 3 affected

-- ── round trip 8 ──
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
INNER JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC;
-- → 4 rows

-- ── round trip 9 · 8 statements pipelined ──
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC;
-- → 26 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 3 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 38 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
FROM pg_catalog.pg_index
INNER JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
INNER JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 8 rows
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1);
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
INNER JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
INNER JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
INNER JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4));
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC;
-- → 4 rows

-- ── round trip 10 · 2 statements pipelined ──
BEGIN;
CREATE TEMP TABLE _pgdorm_canon_0 (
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

-- ── round trip 11 ──
CREATE TEMP TABLE _pgdorm_canon_1 (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number CHARACTER VARYING(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8),
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500)
) ON COMMIT DROP;

-- ── round trip 12 ──
SELECT
  oid,
  relname,
  relnamespace,
  relkind,
  relispartition,
  relam,
  relrowsecurity
FROM pg_catalog.pg_class
WHERE relnamespace = pg_catalog.pg_my_temp_schema() AND relname = ANY($1);
-- → 2 rows

-- ── round trip 13 ──
SELECT attrelid, attnum, attname
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3;
-- → 20 rows

-- ── round trip 14 ──
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 3 rows

-- ── round trip 15 ──
SELECT conrelid, conname, pg_catalog.pg_get_constraintdef(oid)
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND contype = $2;
-- → 2 rows

-- ── round trip 16 ──
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
INNER JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC;
-- → 4 rows

-- ── round trip 17 · 8 statements pipelined ──
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC;
-- → 26 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 3 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 38 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
FROM pg_catalog.pg_index
INNER JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
INNER JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 8 rows
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1);
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
INNER JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
INNER JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
INNER JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4));
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC;
-- → 4 rows

-- ── round trip 18 ──
SELECT pg_class.relname
FROM pg_catalog.pg_class
INNER JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relname = $2;
-- → 1 row

-- ── round trip 19 ──
SELECT
  migration_id,
  target_schema,
  version,
  parent_version,
  title,
  migration_mode_type_id,
  migration_status_type_id,
  checksum,
  ops_json,
  schema_snapshot,
  locked_by,
  lease_expires_at,
  started_at,
  finished_at,
  duration_ms,
  error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3;

-- ── round trip 20 ──
SELECT
  pg_class.oid,
  pg_class.relname,
  pg_class.relnamespace,
  pg_class.relkind,
  pg_class.relispartition,
  pg_class.relam,
  pg_class.relrowsecurity
FROM pg_catalog.pg_class
INNER JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = $1 AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_class.relname ASC;
-- → 4 rows

-- ── round trip 21 · 8 statements pipelined ──
SELECT
  attrelid,
  attnum,
  attname,
  pg_catalog.format_type(atttypid, atttypmod),
  attnotnull,
  attidentity,
  attgenerated
FROM pg_catalog.pg_attribute
WHERE attrelid = ANY($1) AND attnum > $2 AND attisdropped = $3
ORDER BY attrelid ASC, attnum ASC;
-- → 26 rows
SELECT adrelid, adnum, pg_catalog.pg_get_expr(adbin, adrelid)
FROM pg_catalog.pg_attrdef
WHERE adrelid = ANY($1);
-- → 3 rows
SELECT
  conrelid,
  conname,
  contype,
  convalidated,
  conkey,
  confrelid,
  confkey,
  confdeltype,
  confdelsetcols,
  conindid,
  pg_catalog.pg_get_constraintdef(oid),
  condeferrable,
  condeferred
FROM pg_catalog.pg_constraint
WHERE conrelid = ANY($1) AND conparentid = $2 AND contype = ANY($3)
ORDER BY conname ASC;
-- → 38 rows
SELECT
  pg_index.indrelid,
  pg_index.indexrelid,
  idx_cls.relname,
  pg_index.indkey,
  pg_index.indnatts,
  pg_index.indnkeyatts,
  pg_index.indisunique,
  pg_index.indisprimary,
  pg_index.indisvalid,
  pg_catalog.pg_get_expr(pg_index.indpred, pg_index.indrelid),
  pg_am.amname,
  pg_catalog.pg_get_indexdef(pg_index.indexrelid),
  pg_index.indoption,
  pg_index.indnullsnotdistinct
FROM pg_catalog.pg_index
INNER JOIN pg_catalog.pg_class AS idx_cls ON pg_index.indexrelid = idx_cls.oid
INNER JOIN pg_catalog.pg_am ON idx_cls.relam = pg_am.oid
WHERE pg_index.indrelid = ANY($1) AND pg_index.indisprimary = $2
ORDER BY idx_cls.relname ASC;
-- → 8 rows
SELECT partrelid, partstrat, partattrs
FROM pg_catalog.pg_partitioned_table
WHERE partrelid = ANY($1);
SELECT
  view_nsp.nspname,
  view_cls.relname,
  view_cls.relkind,
  pg_depend.refobjid,
  pg_depend.refobjsubid
FROM pg_catalog.pg_depend
INNER JOIN pg_catalog.pg_rewrite ON pg_depend.objid = pg_rewrite.oid
INNER JOIN pg_catalog.pg_class AS view_cls ON pg_rewrite.ev_class = view_cls.oid
INNER JOIN pg_catalog.pg_namespace AS view_nsp ON view_cls.relnamespace = view_nsp.oid
WHERE pg_depend.refobjid = ANY($1) AND pg_depend.deptype = $2 AND view_cls.relkind = ANY($3) AND NOT (view_nsp.nspname = ANY($4));
SELECT oid, extname, extnamespace
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows
SELECT room_category_type_id, code
FROM room_category_type
ORDER BY room_category_type_id ASC;
-- → 4 rows

-- … 181 more statements in examples/__wire__/type_table_evolution.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Planned a `TypeTable` evolution with `LockMode.NONE` (`SyncTypeTable`)
> - [x] Added `ICE_GROTTO` and used it immediately in the same transaction (impossible with `ALTER TYPE ... ADD VALUE`, `55P04`)
> - [x] Renamed `VIP_POOL -> THERMAL_SUITE` in 1 lookup row without touching `hostel_suite`
> - [x] Verified Foreign Key orphan protection (`23503`) and retired `HAMMOCK_LOFT` in 1 RTT with zero table rewrite

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/docs/test_field_notes_enums.py`](../../tests/integration/docs/test_field_notes_enums.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 1 · Unit of Work & Identity Map](field_notes_uow_and_identity_map.md) | [3 · Nested Hydration & Graphs →](field_notes_nested_hydration.md) |
<!-- /dorm:nav -->
