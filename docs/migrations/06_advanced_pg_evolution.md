# Chapter 6 — Wings, Policies & Living Lookups

<!-- dorm:hero -->
**Renovations · Act III · Chapter 6** · 🕛 Year 2 · Autumn · 10:00 · ⏱ 7 min read · 🥜🥜🥜🥜◌

`SyncTypeTable` · `DEFERRABLE FKs` · `enable_rls() / create_policy()` · `PartitionBy.range()` · `order_ops_by_dependencies()`

▶ Run it yourself: [`examples/mig_advanced_pg_evolution.py`](../../examples/mig_advanced_pg_evolution.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=launch -->
> *Year 2 · Autumn, 10:00. The estate expands across Lisbon and Porto: new suite tiers, multi-tenant Row-Level Security policies, deferrable foreign-key graphs, and partitioned door-scan tables.*
>
> **👩‍💻 Maya (neutral):** We need to rename `POD` to `CAPSULE` and add `LOFT` to our room categories without taking an `ACCESS EXCLUSIVE` lock on a native PostgreSQL `ENUM`!
>
> **🦏 Rocco (smug):** And every `front_desk_note` row needs Row-Level Security enabled in a tracked migration — not pasted manually in `psql`.
>
> **🦛 Otis (happy):** `SyncTypeTable` runs at `LockMode.NONE`, self-FKs and `DEFERRABLE INITIALLY DEFERRED` FKs round-trip cleanly through `pg_constraint`, and `enable_rls` + `create_policy` are first-class `MigrationOp`s!

## The mission

Real PostgreSQL schemas go far beyond plain columns and single-table indexes. In this renovation, Maya exercises `pgdorm.migrate`'s advanced PostgreSQL-native primitives:

1. **Lock-free `TypeTable` evolution (`SyncTypeTable`)**: rename `POD → CAPSULE` and add `LOFT` on the `RoomCategory` `IntEnum` `TypeTable` at `LockMode.NONE` — zero DDL table locks,
2. **Self-referential & `DEFERRABLE INITIALLY DEFERRED` foreign keys**: order dependencies cleanly (`order_ops_by_dependencies`) and commit nested `Region` rows in a single transaction,
3. **Security in migrations (`EnableRls`, `CreatePolicy`, `CreateSchema`)**: enable Row-Level Security and tenant policies on `FrontDeskNote` as checksummed, versioned `Migration` ops,
4. **Partitioned tables**: sync and introspect `PartitionBy.range(...)` parent tables (`DoorEvent`) idempotently.

> [!WARNING]
> **🦒 Gerald's plan**
>
> Use PostgreSQL `CREATE TYPE room_category AS ENUM (...)`, discover you can never remove an enum value without rewriting the table, and configure Row-Level Security by hand in production so staging and Lisbon silently disagree.

## 1. Living lookups (`TypeTable`), self-FKs, and partitioned tables

Edit `RoomCategory` and `RoomCategoryType` in place to rename `POD` → `CAPSULE` and add `LOFT`:

<!-- dorm:schema-diff mig_advanced_pg_evolution#EvolvedCategories.RoomCategoryType -->
```diff title="models.py · RoomCategoryType"
 class RoomCategoryType(pg.TypeTable, schema="core"):
     ...
     PRIVATE = 3
     PENTHOUSE = 4
+    SUITE = 5
```
<!-- /dorm:schema-diff -->

<!-- dorm:schema Region -->
```python title="examples/schema/ · Region"
class Region(CoreTable):
    region_id: Col[int] = pg.pk()
    code: Col[Code] = pg.col(unique=True)
    name: Col[str]
    parent_region_id: Col[int | None] = pg.self_fk(
        on_delete=pg.enums.OnDelete.SET_NULL,
        deferrable=True,
        initially_deferred=True,
        default=None,
    )
```
<!-- /dorm:schema -->

<!-- dorm:schema FrontDeskNote -->
```python title="examples/schema/ · FrontDeskNote"
class FrontDeskNote(OpsTable, optimistic_lock=True):
    front_desk_note_id: Col[int] = pg.pk()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    room_id: Col[int | None] = pg.fk(Room, on_delete=pg.enums.OnDelete.SET_NULL, default=None)
    message: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.dormitory_id, cls.room_id),)
```
<!-- /dorm:schema -->

<!-- dorm:schema DoorEvent -->
```python title="examples/schema/ · DoorEvent"
class DoorEvent(SecurityTable):
    door_event_id: Col[int] = pg.pk()
    scanned_at: Col[datetime] = pg.partition_key()
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.RESTRICT)
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.RESTRICT)
    badge_code: Col[str]
    species_type_id: Col[Species]
    granted: Col[bool]
    weight_kg: Col[float]
    tariff_eur: Col[Money]
    tags: Col[list[str]] = pg.col(default_factory=list)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.PartitionBy.range(cls.scanned_at),)
```
<!-- /dorm:schema -->

## 2. Evolving `TypeTable` lookups at `LockMode.NONE`

Because `pg.TypeTable` stores enum codes as real indexed rows (with foreign keys pointing to integer or UUID PKs), renaming a code or adding a new tier compiles to pure idempotent `INSERT ... ON CONFLICT DO UPDATE` DML — **`LockMode.NONE`**, never touching a table lock:

<!-- dorm:code mig_advanced_pg_evolution#evolve_type_tables_lock_free -->
```python title="examples/mig_advanced_pg_evolution.py · evolve_type_tables_lock_free" hl_lines="9 18"
async def evolve_type_tables_lock_free(pool: pg.Pool) -> None:
    # Initial sync seeds canonical RoomCategoryType + Region (self-FK), FrontDeskNote & DoorEvent.
    await pgm.sync_schema(pool, BASE_TABLES, title="init_estate")

    # Evolve RoomCategoryType in place: add SUITE at LockMode.NONE!
    plan = await pgm.plan_migration(pool, EVOLVED_TABLES, title="evolve_categories")
    locks = [(s.op_kind, s.lock_mode.name) for s in plan.steps]
    print(f"type_table evolution locks: {locks}")
    # => type_table evolution locks: [('sync_type_table', 'NONE')]

    await pgm.sync_schema(pool, EVOLVED_TABLES, title="evolve_categories")
    cats = await pool.all(
        pg.select(EvolvedCategories.RoomCategoryType).order_by(
            EvolvedCategories.RoomCategoryType.pk.asc()
        )
    )
    print(f"synced: {[(c.value, c.code) for c in cats]}")
    # => synced: [(1, 'bunk'), (2, 'pod'), (3, 'private'), (4, 'penthouse'), (5, 'suite')]
```
<!-- /dorm:code -->

## 3. `DEFERRABLE` foreign keys, RLS policies, and partitioned catalog parity

`pgdorm.migrate` captures `condeferrable`, `condeferred`, `relrowsecurity`, and `pg_partitioned_table` directly from PostgreSQL's catalog so deferrable FKs, RLS enablement, and range partitions stay 100% in sync:

<!-- dorm:code mig_advanced_pg_evolution#deferrable_fk_and_rls_migrations -->
```python title="examples/mig_advanced_pg_evolution.py · deferrable_fk_and_rls_migrations" hl_lines="11 31 33"
async def deferrable_fk_and_rls_migrations(pool: pg.Pool) -> None:
    # Canonical Region uses a self-FK (parent_region_id -> region_id) for nested regions.
    (eu_id,) = await pool.one(
        pg.insert(Region).values(Region(code="EU", name="Europe")).returning(Region.region_id)
    )
    await pool.execute(
        pg.insert(Region).values(Region(code="PT", name="Portugal", parent_region_id=eu_id))
    )
    count = await pool.one(pg.select(Region).columns(pg.count()))
    print(f"self-FK regions committed: {count[0]}")
    # => self-FK regions committed: 2

    # Apply EnableRls + CreatePolicy on canonical FrontDeskNote inside a versioned Migration!
    applied = await pgm.upgrade_schema(
        pool,
        (M_RLS,),
        schema="ops",
        policy=pgm.MigrationPolicy(schemas=("core", "desk", "ops", "security")),
    )
    note_rel = await pool.read_only().one(
        pg.select(pgm.PgClass)
        .join(pgm.PgNamespace)
        .where((pgm.PgNamespace.nspname == "ops") & (pgm.PgClass.relname == "front_desk_note"))
    )
    live = await pgm.introspect_schema(pool, "security")
    ops_live = await pgm.introspect_schema(pool, "ops")
    note_policies = ops_live.tables["front_desk_note"].policies
    assert note_policies and isinstance(note_policies[0], pgm.PolicySnapshot)
    door_snap = live.tables["door_event"]
    print(f"rls applied={[r.slug for r in applied]} relrowsecurity={note_rel.relrowsecurity}")
    # => rls applied=['<UTC_VER>_enable_front_desk_note_rls'] relrowsecurity=True
    print(f"partitioned door_event={door_snap.partition_by is not None}")
    # => partitioned door_event=True
```
<!-- /dorm:code -->

## 4. Extensions: explicit `pgm.CreateExtension` and inferred `btree_gist`

Extensions are tracked as first-class `MigrationOp`s (`pgm.CreateExtension(name="pg_trgm")`) and are **inferred automatically** whenever a table requires one — for example, adding a `TemporalUnique` (`WITHOUT OVERLAPS` over a scalar FK + range) emits `CREATE EXTENSION IF NOT EXISTS "btree_gist"` before creating the table:

<!-- dorm:code mig_advanced_pg_evolution#extensions_explicit_and_inferred -->
```python title="examples/mig_advanced_pg_evolution.py · extensions_explicit_and_inferred" hl_lines="15 21"
async def extensions_explicit_and_inferred(pool: pg.Pool) -> None:
    # 1. Explicit extension op in a versioned migration (e.g. pg_trgm, citext, ltree).
    m_ext = pgm.Migration(
        version="20260602_aaaaaa",
        title="install_pg_trgm",
        ops=(pgm.CreateExtension(name="pg_trgm"),),
    )
    applied = await pgm.upgrade_schema(
        pool,
        (M_RLS, m_ext),
        schema="ops",
        policy=pgm.MigrationPolicy(schemas=("core", "desk", "ops", "security")),
    )
    print(f"explicit extension applied={[r.slug for r in applied]}")
    # => explicit extension applied=['<UTC_VER>_install_pg_trgm']

    # 2. Automatic inference: adding canonical Rate (TemporalUnique) infers `btree_gist`.
    plan = await pgm.plan_migration(pool, WITH_RATE_TABLES, title="add_rates")
    op_kinds = [s.op_kind for s in plan.steps]
    print(f"temporal table plan ops={op_kinds}")
    # => temporal table plan ops=['create_schema', 'create_table', 'create_table', 'create_table']
    m_rates = pgm.Migration(version=plan.version, title=plan.title, ops=plan.ops)
    await pgm.upgrade_schema(
        pool,
        (M_RLS, m_ext, m_rates),
        tables=WITH_RATE_TABLES,
        schema="ops",
        policy=pgm.MigrationPolicy(schemas=("core", "desk", "ops", "security")),
    )
```
<!-- /dorm:code -->

## What PostgreSQL actually received

<!-- dorm:wire mig_advanced_pg_evolution -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 340 statements in 66 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 4 statements pipelined ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2) AND pg_class.relispartition = $3
ORDER BY pg_namespace.nspname ASC, pg_class.relname ASC;
SELECT objid, refobjid
FROM pg_catalog.pg_depend
WHERE deptype = $1;
-- → 348 rows
SELECT oid, extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 2 ──
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3;

-- ── round trip 3 · 14 statements pipelined ──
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
CREATE TEMP TABLE _pgdorm_canon_3 (
  front_desk_note_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_id BIGINT,
  message TEXT NOT NULL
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
CREATE INDEX IF NOT EXISTS _pgdorm_cix_3_1
  ON pg_temp._pgdorm_canon_3 (room_id)
  WHERE room_id IS NOT NULL;
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2;
-- → 28 rows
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
-- → 4 rows
COMMIT;

-- ── round trip 4 · 3 statements pipelined ──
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

-- ── round trip 5 · 68 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, true);
-- → 1 row
SELECT set_config($1, $2, true);
-- → 1 row
SELECT cast(CASE WHEN pg_try_advisory_xact_lock(hashtext($1)) AND pg_try_advisory_xact_lock(hashtext($2)) AND pg_try_advisory_xact_lock(hashtext($3)) THEN $4 ELSE $5 END AS INTEGER);
-- → 1 row
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS ops;
CREATE SCHEMA IF NOT EXISTS security;
CREATE TABLE IF NOT EXISTS core.region (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT,

  CONSTRAINT pk__region__rjsydu PRIMARY KEY (region_id),
  CONSTRAINT uq__region__code__mkysho UNIQUE (code),
  CONSTRAINT fk__region__parent_region_id__region__czwvpl FOREIGN KEY (parent_region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS ix__region__parent_region_id__oplurk
  ON core.region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS core.room_category_type (
  room_category_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__room_category_type__isqnmx PRIMARY KEY (room_category_type_id),
  CONSTRAINT uq__room_category_type__code__wzwrdd UNIQUE (code)
);
INSERT INTO core.room_category_type (room_category_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (room_category_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__species_type__vjlybv PRIMARY KEY (species_type_id),
  CONSTRAINT uq__species_type__code__gctsly UNIQUE (code)
);
INSERT INTO core.species_type (species_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (species_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.dormitory (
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
  opened_on DATE NOT NULL,

  CONSTRAINT pk__dormitory__urpuwo PRIMARY KEY (dormitory_id),
  CONSTRAINT uq__dormitory__code__ivjxbp UNIQUE (code),
  CONSTRAINT fk__dormitory__region_id__region__hemmic FOREIGN KEY (region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix__dormitory__region_id__injmsx
  ON core.dormitory (region_id)
  WHERE region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS ops.room (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number CHARACTER VARYING(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk__room__firfkj PRIMARY KEY (room_id),
  CONSTRAINT uq__room__dormitory_id__number__shlxfd UNIQUE (dormitory_id, number),
  CONSTRAINT fk__room__dormitory_id__dormitory__jwckua FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk__room__room_category_type_id__room_category_type__bychcy FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT ck__room__max_guests_between_1_and_8__pudrvr CHECK (max_guests BETWEEN 1 AND 8),
  CONSTRAINT ck__room__max_weight_kg_500__zbetsi CHECK (max_weight_kg >= 500)
);
CREATE INDEX IF NOT EXISTS ix__room__dormitory_id__room_category_type_id__cgjpzw
  ON ops.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
CREATE INDEX IF NOT EXISTS ix__room__room_category_type_id__hmmgga
  ON ops.room (room_category_type_id);
CREATE TABLE IF NOT EXISTS ops.front_desk_note (
  front_desk_note_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_id BIGINT,
  message TEXT NOT NULL,

  CONSTRAINT pk__front_desk_note__tqjhzf PRIMARY KEY (front_desk_note_id),
  CONSTRAINT fk__front_desk_note__dormitory_id__dormitory__nxfxut FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk__front_desk_note__room_id__room__vaaruj FOREIGN KEY (room_id)
    REFERENCES ops.room (room_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix__front_desk_note__dormitory_id__room_id__bjarny
  ON ops.front_desk_note (dormitory_id, room_id);
CREATE INDEX IF NOT EXISTS ix__front_desk_note__room_id__mapetm
  ON ops.front_desk_note (room_id)
  WHERE room_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS security.door_event (
  door_event_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  scanned_at TIMESTAMP WITH TIME ZONE NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_id BIGINT NOT NULL,
  badge_code TEXT NOT NULL,
  species_type_id INTEGER NOT NULL,
  granted BOOLEAN NOT NULL,
  weight_kg DOUBLE PRECISION NOT NULL,
  tariff_eur NUMERIC(10,2) NOT NULL,
  tags TEXT[] NOT NULL,

  CONSTRAINT pk__door_event__door_event_id__scanned_at__ptfkqs PRIMARY KEY (door_event_id, scanned_at),
  CONSTRAINT fk__door_event__dormitory_id__dormitory__hiuktn FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE RESTRICT,
  CONSTRAINT fk__door_event__room_id__room__ydtfoi FOREIGN KEY (room_id)
    REFERENCES ops.room (room_id) ON DELETE RESTRICT,
  CONSTRAINT fk__door_event__species_type_id__species_type__orwehx FOREIGN KEY (species_type_id)
    REFERENCES core.species_type (species_type_id) ON DELETE RESTRICT
) PARTITION BY RANGE (scanned_at);
CREATE INDEX IF NOT EXISTS ix__door_event__dormitory_id__vvlsih
  ON security.door_event (dormitory_id);
CREATE INDEX IF NOT EXISTS ix__door_event__room_id__gqpwlo
  ON security.door_event (room_id);
CREATE INDEX IF NOT EXISTS ix__door_event__species_type_id__sjxhen
  ON security.door_event (species_type_id);
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
COMMIT;

-- … 250 more statements in examples/__wire__/mig_advanced_pg_evolution.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Evolved `IntEnum` and `UUID` `TypeTable` lookups with `SyncTypeTable` at `LockMode.NONE`
> - [x] Created and verified self-referential and `DEFERRABLE INITIALLY DEFERRED` foreign keys
> - [x] Applied `enable_rls()` and `create_policy()` as checksummed versioned `Migration` steps
> - [x] Verified `PartitionBy.range()` catalog introspection and zero-drift parity

> [!TIP]
> **🧪 Try it yourself**
>
> Add `pgm.ForceRls(table=FrontDeskNote)` alongside `EnableRls` and `CreatePolicy` so even table owners obey the tenant policy in the same versioned migration!

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/migrations/test_deferrable_fks.py`](../../tests/integration/migrations/test_deferrable_fks.py) · [`tests/integration/migrations/test_versioned_and_evolution.py`](../../tests/integration/migrations/test_versioned_and_evolution.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"The estate is growing fast — now wire up `pyproject.toml`, the `pgdorm` CLI, `--json` plans for our coding agents, and CI drift alarms with Otis!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 5 · Hard Hats, Locks & Power Cuts](05_locks_pgbouncer_recovery.md) | [Chapter 7 · The Foreman's Toolkit →](07_cli_and_ci_gates.md) |
<!-- /dorm:nav -->
