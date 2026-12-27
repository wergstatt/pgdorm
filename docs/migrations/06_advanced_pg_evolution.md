# Chapter 6 — Wings, Policies & Living Lookups

<!-- dorm:hero -->
**Renovations · Act III · Chapter 6** · 🕛 Year 2 · Autumn · 10:00 · ⏱ 7 min read · 🥜🥜🥜🥜◌

`SyncTypeTable` · `DEFERRABLE FKs` · `enable_rls() / create_policy()` · `PartitionBy.range()` · `order_ops_by_dependencies()`

▶ Run it yourself: [`examples/mig_advanced_pg_evolution.py`](../../examples/mig_advanced_pg_evolution.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=launch -->
> *Year 2 · Autumn, 10:00. The estate expands across Lisbon and Porto: new suite tiers, multi-tenant Row-Level Security policies, deferrable foreign-key graphs, and partitioned door-scan tables.*
>
> **👩‍💻 Maya (neutral):** We need to add `SUITE` to our room categories without taking an `ACCESS EXCLUSIVE` lock on a native PostgreSQL `ENUM`!
>
> **🦏 Rocco (smug):** And every `front_desk_note` row needs Row-Level Security enabled in a tracked migration — not pasted manually in `psql`.
>
> **🦛 Otis (happy):** `SyncTypeTable` runs at `LockMode.NONE`, self-FKs and `DEFERRABLE INITIALLY DEFERRED` FKs round-trip cleanly through `pg_constraint`, and `enable_rls` + `create_policy` are first-class `MigrationOp`s!

## The mission

Real PostgreSQL schemas go far beyond plain columns and single-table indexes. In this renovation, Maya exercises `pgdorm.migrate`'s advanced PostgreSQL-native primitives:

1. **Lock-free `TypeTable` evolution (`SyncTypeTable`)**: add `SUITE` on the `RoomCategory` `IntEnum` `TypeTable` at `LockMode.NONE` — zero DDL table locks,
2. **Self-referential & `DEFERRABLE INITIALLY DEFERRED` foreign keys**: order dependencies cleanly (`order_ops_by_dependencies`) and commit nested `Region` rows in a single transaction,
3. **Security in migrations (`EnableRls`, `CreatePolicy`, `CreateSchema`)**: enable Row-Level Security and tenant policies on `FrontDeskNote` as checksummed, versioned `Migration` ops,
4. **Partitioned tables**: sync and introspect `PartitionBy.range(...)` parent tables (`DoorEvent`) idempotently.

> [!WARNING]
> **🦒 Gerald's plan**
>
> Use PostgreSQL `CREATE TYPE room_category AS ENUM (...)`, discover you can never remove an enum value without rewriting the table, and configure Row-Level Security by hand in production so staging and Lisbon silently disagree.

## 1. Living lookups (`TypeTable`), self-FKs, and partitioned tables

Edit `RoomCategory` and `RoomCategoryType` in place to add `SUITE = 5`:

<!-- dorm:schema-diff mig_advanced_pg_evolution#EvolvedCategories.RoomCategoryType -->
```diff title="models.py · RoomCategoryType"
 class RoomCategoryType(pgd.TypeTable, schema="core"):
     ...
     PRIVATE = 3
     PENTHOUSE = 4
+    SUITE = 5
```
<!-- /dorm:schema-diff -->

<!-- dorm:schema Region -->
```python title="examples/schema/ · Region"
class Region(CoreTable):
    region_id: Col[int] = pgd.pk()
    code: Col[Code] = pgd.col(unique=True)
    name: Col[str]
    parent_region_id: Col[int | None] = pgd.self_fk(
        on_delete=pgd.enums.OnDelete.SET_NULL,
        defer=pgd.enums.DeferMode.DEFERRED,
        default=None,
    )
```
<!-- /dorm:schema -->

<!-- dorm:schema FrontDeskNote -->
```python title="examples/schema/ · FrontDeskNote"
class FrontDeskNote(OpsTable, optimistic_lock=True):
    front_desk_note_id: Col[int] = pgd.pk()
    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    room_id: Col[int | None] = pgd.fk(Room, on_delete=pgd.enums.OnDelete.SET_NULL, default=None)
    message: Col[str]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Index(cls.dormitory_id, cls.room_id),)
```
<!-- /dorm:schema -->

<!-- dorm:schema DoorEvent -->
```python title="examples/schema/ · DoorEvent"
class DoorEvent(SecurityTable):
    door_event_id: Col[int] = pgd.pk()
    scanned_at: Col[datetime] = pgd.partition_key()
    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.RESTRICT)
    room_id: Col[int] = pgd.fk(Room, on_delete=pgd.enums.OnDelete.RESTRICT)
    badge_code: Col[str]
    species_type_id: Col[Species]
    granted: Col[bool]
    weight_kg: Col[float]
    tariff_eur: Col[Money]
    tags: Col[list[str]] = pgd.col(default_factory=list)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.PartitionBy.range(cls.scanned_at),)
```
<!-- /dorm:schema -->

## 2. Evolving `TypeTable` lookups at `LockMode.NONE`

Because `pgd.TypeTable` stores enum codes as real indexed rows (with foreign keys pointing to integer or UUID PKs), renaming a code or adding a new tier compiles to pure idempotent `INSERT ... ON CONFLICT DO UPDATE` DML — **`LockMode.NONE`**, never touching a table lock:

<!-- dorm:code mig_advanced_pg_evolution#evolve_type_tables_lock_free -->
```python title="examples/mig_advanced_pg_evolution.py · evolve_type_tables_lock_free" hl_lines="9 18"
async def evolve_type_tables_lock_free(pool: pgd.Pool) -> None:
    # Initial sync seeds canonical RoomCategoryType + Region (self-FK), FrontDeskNote & DoorEvent.
    await pgdm.sync_schema(pool, BASE_TABLES, title="init_estate")

    # Evolve RoomCategoryType in place: add SUITE at LockMode.NONE!
    plan = await pgdm.plan_migration(pool, EVOLVED_TABLES, title="evolve_categories")
    locks = [(s.op_kind, s.lock_mode.name) for s in plan.steps]
    print(f"type_table evolution locks: {locks}")
    # => type_table evolution locks: [('sync_type_table', 'NONE')]

    await pgdm.sync_schema(pool, EVOLVED_TABLES, title="evolve_categories")
    cats = await pool.all(
        pgd.select(EvolvedCategories.RoomCategoryType).order_by(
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
async def deferrable_fk_and_rls_migrations(pool: pgd.Pool) -> None:
    # Canonical Region uses a self-FK (parent_region_id -> region_id) for nested regions.
    (eu_id,) = await pool.one(
        pgd.insert(Region).values(Region(code="EU", name="Europe")).returning(Region.region_id)
    )
    await pool.execute(
        pgd.insert(Region).values(Region(code="PT", name="Portugal", parent_region_id=eu_id))
    )
    count = await pool.one(pgd.select(Region).columns(pgd.count()))
    print(f"self-FK regions committed: {count[0]}")
    # => self-FK regions committed: 2

    # Apply EnableRls + CreatePolicy on canonical FrontDeskNote inside a versioned Migration!
    applied = await pgdm.upgrade_schema(
        pool,
        (M_RLS,),
        schema="ops",
        policy=pgdm.MigrationPolicy(schemas=("core", "desk", "ops", "security")),
    )
    note_rel = await pool.read_only().one(
        pgd.select(pgdm.PgClass)
        .join(pgdm.PgNamespace)
        .where((pgdm.PgNamespace.nspname == "ops") & (pgdm.PgClass.relname == "front_desk_note"))
    )
    live = await pgdm.introspect_schema(pool, "security")
    ops_live = await pgdm.introspect_schema(pool, "ops")
    note_policies = ops_live.tables["front_desk_note"].policies
    assert note_policies and isinstance(note_policies[0], pgdm.PolicySnapshot)
    door_snap = live.tables["door_event"]
    print(f"rls applied={[r.slug for r in applied]} relrowsecurity={note_rel.relrowsecurity}")
    # => rls applied=['<UTC_VER>_enable_front_desk_note_rls'] relrowsecurity=True
    print(f"partitioned door_event={door_snap.partition_by is not None}")
    # => partitioned door_event=True
```
<!-- /dorm:code -->

## 4. Extensions: explicit `pgdm.CreateExtension` and inferred `btree_gist`

Extensions are tracked as first-class `MigrationOp`s (`pgdm.CreateExtension(name="pg_trgm")`) and are **inferred automatically** when a table requires one that is not yet installed — for example, adding a `TemporalUnique` (`WITHOUT OVERLAPS` over a scalar FK + range) emits `CREATE EXTENSION IF NOT EXISTS "btree_gist"` before creating the table (when `btree_gist` is already installed on the database, as in the captured output below, the planner skips the redundant `create_extension` step):

<!-- dorm:code mig_advanced_pg_evolution#extensions_explicit_and_inferred -->
```python title="examples/mig_advanced_pg_evolution.py · extensions_explicit_and_inferred" hl_lines="15 21"
async def extensions_explicit_and_inferred(pool: pgd.Pool) -> None:
    # 1. Explicit extension op in a versioned migration (e.g. pg_trgm, citext, ltree).
    m_ext = pgdm.Migration(
        version="20260602_aaaaaa",
        title="install_pg_trgm",
        ops=(pgdm.CreateExtension(name="pg_trgm"),),
    )
    applied = await pgdm.upgrade_schema(
        pool,
        (M_RLS, m_ext),
        schema="ops",
        policy=pgdm.MigrationPolicy(schemas=("core", "desk", "ops", "security")),
    )
    print(f"explicit extension applied={[r.slug for r in applied]}")
    # => explicit extension applied=['<UTC_VER>_install_pg_trgm']

    # 2. Automatic inference: adding canonical Rate (TemporalUnique) infers `btree_gist`.
    plan = await pgdm.plan_migration(pool, WITH_RATE_TABLES, title="add_rates")
    op_kinds = [s.op_kind for s in plan.steps]
    print(f"temporal table plan ops={op_kinds}")
    # => temporal table plan ops=['create_schema', 'create_table', 'create_index', 'create_index']
    m_rates = pgdm.Migration(version=plan.version, title=plan.title, ops=plan.ops)
    await pgdm.upgrade_schema(
        pool,
        (M_RLS, m_ext, m_rates),
        tables=WITH_RATE_TABLES,
        schema="ops",
        policy=pgdm.MigrationPolicy(schemas=("core", "desk", "ops", "security")),
    )
```
<!-- /dorm:code -->

## What PostgreSQL actually received

<!-- dorm:wire mig_advanced_pg_evolution -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 265 statements in 55 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 3 statements pipelined ──
SELECT oid, nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1);
SELECT pg_class.oid, pg_namespace.nspname, pg_class.relname, pg_class.relkind, pg_class.relpersistence, pg_class.relrowsecurity, pg_class.relforcerowsecurity, pg_class.relispartition
FROM pg_catalog.pg_class
JOIN pg_catalog.pg_namespace ON pg_class.relnamespace = pg_namespace.oid
WHERE pg_namespace.nspname = ANY($1) AND pg_class.relkind = ANY($2);
SELECT extname
FROM pg_catalog.pg_extension
ORDER BY extname ASC;
-- → 4 rows

-- ── round trip 2 · 14 statements pipelined ──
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
CREATE TEMP TABLE front_desk_note (
  front_desk_note_id BIGINT,
  dormitory_id BIGINT,
  room_id BIGINT,
  message TEXT
) ON COMMIT DROP;
CREATE INDEX _pgd_cix_2_1
  ON pg_temp.front_desk_note (room_id)
  WHERE room_id IS NOT NULL;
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
CREATE INDEX _pgd_cix_3_0
  ON pg_temp.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname, pg_attribute.attgenerated
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relpersistence = $1 AND pg_class.relname = ANY($2) AND pg_attribute.attnum > $3;
-- → 28 rows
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
-- → 4 rows
COMMIT;

-- ── round trip 3 · 2 statements pipelined ──
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3;
SELECT migration_record_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, managed_schemas, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, backend_pid, started_at, finished_at, duration_ms, error_detail
FROM _pgdm.migration_record
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_record_id DESC
LIMIT $3;

-- ── round trip 4 · 3 statements pipelined ──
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

-- ── round trip 5 · 26 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, $3), set_config($4, $5, $6), pg_advisory_xact_lock(hashtext($7)), pg_advisory_xact_lock(hashtext($8)), pg_advisory_xact_lock(hashtext($9));
-- → 1 row
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS ops;
CREATE SCHEMA IF NOT EXISTS security;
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
CREATE TABLE IF NOT EXISTS core.dormitory (
  dormitory_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  region_id BIGINT,
  code VARCHAR(8) NOT NULL,
  name TEXT NOT NULL,
  city TEXT NOT NULL,
  country VARCHAR(2) NOT NULL,
  timezone TEXT NOT NULL,
  check_in TIME NOT NULL DEFAULT '15:00:00'::time,
  check_out TIME NOT NULL DEFAULT '11:00:00'::time,
  city_tax NUMERIC(10, 2) NOT NULL DEFAULT 2.50,
  opened_on DATE NOT NULL,

  CONSTRAINT pk__dormitory__dormitory_id__fzjbbm PRIMARY KEY (dormitory_id),
  CONSTRAINT uq__dormitory__code__fyjzeu UNIQUE (code),
  CONSTRAINT fk__dormitory__region_id__region__gsfbnb FOREIGN KEY (region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix__dormitory__region_id__jzaebs
  ON core.dormitory (region_id)
  WHERE region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS core.room_category_type (
  room_category_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__room_category_type__room_category_type_id__rumjiz PRIMARY KEY (room_category_type_id),
  CONSTRAINT uq__room_category_type__code__trwdru UNIQUE (code)
);
INSERT INTO core.room_category_type (room_category_type_id, code)
SELECT u.room_category_type_id, u.code
FROM UNNEST($1::INTEGER[], $2::TEXT[]) AS u(room_category_type_id, code)
ON CONFLICT (room_category_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk__species_type__species_type_id__cpzxhf PRIMARY KEY (species_type_id),
  CONSTRAINT uq__species_type__code__esgpov UNIQUE (code)
);
INSERT INTO core.species_type (species_type_id, code)
SELECT u.species_type_id, u.code
FROM UNNEST($1::INTEGER[], $2::TEXT[]) AS u(species_type_id, code)
ON CONFLICT (species_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS ops.room (
  room_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  number VARCHAR(8) NOT NULL,
  floor SMALLINT NOT NULL,
  room_category_type_id INTEGER NOT NULL,
  max_weight_kg INTEGER NOT NULL DEFAULT 6000,
  max_guests SMALLINT NOT NULL,
  amenities TEXT[] NOT NULL,
  out_of_service BOOLEAN NOT NULL DEFAULT false,

  CONSTRAINT pk__room__room_id__esevvp PRIMARY KEY (room_id),
  CONSTRAINT uq__room__dormitory_id__number__zpapyc UNIQUE (dormitory_id, number),
  CONSTRAINT fk__room__dormitory_id__dormitory__mwnhzk FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk__room__room_category_type_id__room_category_type__uehotz FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT ck__room__max_weight_kg_500__ympyuu CHECK (max_weight_kg >= 500),
  CONSTRAINT ck__room__max_guests_between_1_and_8__rklvfl CHECK (max_guests BETWEEN 1 AND 8)
);
CREATE INDEX IF NOT EXISTS ix__room__dormitory_id__room_category_type_id__juosxo
  ON ops.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
CREATE INDEX IF NOT EXISTS ix__room__room_category_type_id__zasvpx
  ON ops.room (room_category_type_id);
CREATE TABLE IF NOT EXISTS ops.front_desk_note (
  front_desk_note_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_id BIGINT,
  message TEXT NOT NULL,

  CONSTRAINT pk__front_desk_note__front_desk_note_id__tovjhz PRIMARY KEY (front_desk_note_id),
  CONSTRAINT fk__front_desk_note__dormitory_id__dormitory__lqpyam FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT fk__front_desk_note__room_id__room__lqzsmw FOREIGN KEY (room_id)
    REFERENCES ops.room (room_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix__front_desk_note__dormitory_id__room_id__oiwxpd
  ON ops.front_desk_note (dormitory_id, room_id);
CREATE INDEX IF NOT EXISTS ix__front_desk_note__room_id__pzynri
  ON ops.front_desk_note (room_id)
  WHERE room_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS security.door_event (
  door_event_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  scanned_at TIMESTAMPTZ NOT NULL,
  dormitory_id BIGINT NOT NULL,
  room_id BIGINT NOT NULL,
  badge_code TEXT NOT NULL,
  species_type_id INTEGER NOT NULL,
  granted BOOLEAN NOT NULL,
  weight_kg DOUBLE PRECISION NOT NULL,
  tariff_eur NUMERIC(10, 2) NOT NULL,
  tags TEXT[] NOT NULL,

  CONSTRAINT pk__door_event__door_event_id__scanned_at__tsddel PRIMARY KEY (door_event_id, scanned_at),
  CONSTRAINT fk__door_event__dormitory_id__dormitory__pccmtc FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE RESTRICT,
  CONSTRAINT fk__door_event__room_id__room__bpzaim FOREIGN KEY (room_id)
    REFERENCES ops.room (room_id) ON DELETE RESTRICT,
  CONSTRAINT fk__door_event__species_type_id__species_type__wfqeql FOREIGN KEY (species_type_id)
    REFERENCES core.species_type (species_type_id) ON DELETE RESTRICT
) PARTITION BY RANGE (scanned_at);
CREATE INDEX IF NOT EXISTS ix__door_event__dormitory_id__rbzvmp
  ON security.door_event (dormitory_id);
CREATE INDEX IF NOT EXISTS ix__door_event__room_id__dposxu
  ON security.door_event (room_id);
CREATE INDEX IF NOT EXISTS ix__door_event__species_type_id__egwcvl
  ON security.door_event (species_type_id);
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
ORDER BY u.ord;
-- → 21 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4
FROM unnest($1, $2, $3, $4, $5) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, ord)
ORDER BY u.ord;
-- → 21 affected
COMMIT;

-- … 217 more statements in examples/__wire__/mig_advanced_pg_evolution.sql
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
> Add `pgdm.ForceRls(table=FrontDeskNote)` alongside `EnableRls` and `CreatePolicy` so even table owners obey the tenant policy in the same versioned migration!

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
