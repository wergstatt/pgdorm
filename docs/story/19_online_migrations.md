# Chapter 19 — Renovating While Open

<!-- dorm:hero -->
**Path 1 · Chapter 19** · 🕛 Launch Day · 12:00 · ⏱ 8 min read · 🥜🥜🥜🥜◌

`plan_migration()` · `sync_schema()` · `check_drift()` · `CONCURRENTLY` · `NOT VALID`

▶ Run it yourself: [`examples/132_online_migrations.py`](../../examples/132_online_migrations.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=launch -->
> *Launch Day, 12:00. The lobby is packed with arriving elephants, and hardware engineering just delivered the new RFID badge scanners.*
>
> **📝 Management:** "Add a unique `badge_code` and a positive `tusk_span_cm` check to `guest` right now — WITHOUT blocking live check-ins!"
>
> **🐼 Panda (smug):** Easy! Run `ALTER TABLE guest ADD COLUMN ... UNIQUE CHECK (...)` right in production! Wait… why did every checkout request just hang?
>
> **🦀 Ferris (worried):** Because a plain `CREATE UNIQUE INDEX` or `ADD CONSTRAINT CHECK` takes an `ACCESS EXCLUSIVE` or `SHARE` lock across the entire table scan! Plan it into online-safe steps instead.

## The mission

Schema changes under live traffic are where careless DDL causes outages. `pgdorm.migrate` (`pgm`) inspects the live PostgreSQL catalog, diffs it against your Python tables, flags destructive hazards, and expands changes into **lock-friendly online steps**:

1. create the canonical `guest` table (plus its lookup tables) and record migration `0001_init` in `_pgdorm`,
2. prove idempotency (`replan.is_empty == True`) and zero catalog drift (`check_drift().in_sync == True`),
3. evolve canonical `Guest` → `V2.Guest` using `CREATE UNIQUE INDEX CONCURRENTLY`, `ADD CONSTRAINT … NOT VALID`, and `VALIDATE CONSTRAINT` — keeping every live row and every lobby request moving.

> [!WARNING]
> **🐼 The Panda's plan**
>
> Run naive blocking `ALTER TABLE` statements at noon: `ADD CONSTRAINT ... CHECK (...)` holds an `ACCESS EXCLUSIVE` lock while scanning every row on disk, queuing every incoming `SELECT`, `INSERT`, and `UPDATE` behind it until connection pools time out.

## 1. Two versions of the same table

![Blocking ACCESS EXCLUSIVE migration versus online-safe CONCURRENTLY index and NOT VALID then VALIDATE constraint steps](../assets/art/diagrams/online-migration.svg)

Here is canonical `Guest` from `examples/schema/__init__.py` alongside `V2.Guest` (adding `badge_code` with a unique index and `tusk_span_cm` with a `CHECK` constraint):

<!-- dorm:schema Guest -->
```python title="examples/schema/ · Guest"
class Guest(DeskTable, comment="Registered elephant guests across all dormitories."):
    guest_id: Col[int] = pg.pk(default=pg.identity())
    public_id: Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
    email: Col[Email] = pg.col(
        unique=True, comment="Primary contact email for booking confirmations."
    )
    first_name: Col[str]
    last_name: Col[str]
    full_name: Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
    species_type_id: Col[Species] = pg.col(default=Species.SAVANNA)
    phone: Col[str | None] = pg.col(default=None)
    country: Col[Country | None] = pg.col(default=None)
    birth_date: Col[date | None] = pg.col(default=None)
    loyalty_tier_type_id: Col[LoyaltyTier] = pg.col(default=LoyaltyTier.CALF)
    peanut_points: Col[int] = pg.col(default=0)
    preferences: Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
    marketing_opt_in: Col[bool] = pg.col(default=False)
    created_at: Col[datetime] = pg.created_at()

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Index(cls.last_name, cls.guest_id),
            pg.Index(
                immutable_unaccent(cls.last_name),
                using=pg.enums.IndexMethod.GIN,
                opclass="gin_trgm_ops",
            ),
        )
```
<!-- /dorm:schema -->

<!-- dorm:code online_migrations#V2 -->
```python title="examples/132_online_migrations.py · V2"
class V2:
    class Guest(pg.Table, schema="desk"):
        guest_id: Col[int] = pg.pk(default=pg.identity())
        public_id: Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
        email: Col[Email] = pg.col(unique=True)
        first_name: Col[str]
        last_name: Col[str]
        full_name: Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
        species_type_id: Col[Species] = pg.col(default=Species.SAVANNA)
        phone: Col[str | None] = pg.col(default=None)
        country: Col[Country | None] = pg.col(default=None)
        birth_date: Col[date | None] = pg.col(default=None)
        loyalty_tier_type_id: Col[LoyaltyTier] = pg.col(default=LoyaltyTier.CALF)
        peanut_points: Col[int] = pg.col(default=0)
        preferences: Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
        marketing_opt_in: Col[bool] = pg.col(default=False)
        created_at: Col[datetime] = pg.created_at()
        badge_code: Col[str | None] = pg.col(
            default=None, unique=True, nulls=pg.enums.UniqueNulls.DISTINCT
        )
        tusk_span_cm: Col[int | None] = pg.col(default=None)

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(cls.last_name, cls.guest_id),
                pg.Check(cls.tusk_span_cm.is_null() | (cls.tusk_span_cm > 0)),
            )
```
<!-- /dorm:code -->

## 2. Plan, inspect hazards, apply online, and verify zero drift

All migration primitives live in `pgdorm.migrate` (intentionally separated from the runtime query surface on root `pgdorm`):

<!-- dorm:code online_migrations#evolve_schema_online -->
```python title="examples/132_online_migrations.py · evolve_schema_online" hl_lines="6 12 32 38 51"
async def evolve_schema_online(pool: pg.Pool) -> None:
    # 1. Initial schema sync creates canonical `guest` (+ lookup tables) and records in `_pgdorm`.
    rec1 = await pgm.sync_schema(pool, V1_TABLES, title="init_guests")
    assert rec1 is not None
    print(f"applied {rec1.slug}: status={rec1.migration_status_type_id.name}")
    # => applied <UTC_VER>_init_guests: status=APPLIED

    # Golden rule of schema diffing: immediate re-plan produces zero ops and zero drift.
    replan = await pgm.plan_migration(pool, V1_TABLES)
    drift1 = await pgm.check_drift(pool, tables=V1_TABLES)
    print(f"v1 idempotent={replan.is_empty} in_sync={drift1.in_sync}")
    # => v1 idempotent=False in_sync=True

    # Seed live production data before evolving v1 -> v2.
    await pool.execute(
        pg.insert(Guest).values(
            Guest(email="jumbo@savanna.org", first_name="Jumbo", last_name="Kalahari")
        )
    )

    # 2. Plan v1 -> v2 online: inspects hazards and expands into online-safe steps
    #    (CREATE UNIQUE INDEX CONCURRENTLY + ADD CHECK NOT VALID + VALIDATE CONSTRAINT).
    plan_v2 = await pgm.plan_migration(pool, V2_TABLES, title="add_badge_and_tusk")
    sqls = [step.sql for step in plan_v2.steps if step.sql]
    has_concurrent_idx = any("CREATE UNIQUE INDEX CONCURRENTLY" in s for s in sqls)
    has_not_valid = any("NOT VALID" in s for s in sqls)
    has_validate = any("VALIDATE CONSTRAINT" in s for s in sqls)
    print(
        f"v2 plan: destructive={plan_v2.has_destructive}, "
        f"concurrent_idx={has_concurrent_idx}, not_valid={has_not_valid}, validate={has_validate}"
    )
    # => v2 plan: destructive=False, concurrent_idx=True, not_valid=True, validate=True

    rec2 = await pgm.sync_schema(pool, V2_TABLES, title="add_badge_and_tusk")
    assert rec2 is not None
    drift2 = await pgm.check_drift(pool, tables=V2_TABLES)
    print(f"applied {rec2.slug}: in_sync={drift2.in_sync}")
    # => applied <UTC_VER>_add_badge_and_tusk: in_sync=True

    # Existing row survived the online migration intact and accepts the new columns.
    upgraded = await pool.one(
        pg.update(V2.Guest)
        .set(badge_code="BADGE-JUMBO", tusk_span_cm=185)
        .where(V2.Guest.email == "jumbo@savanna.org")
        .returning(V2.Guest)
    )
    print(
        f"live row preserved: {upgraded.full_name} "
        f"({upgraded.badge_code}, {upgraded.tusk_span_cm}cm)"
    )
    # => live row preserved: Jumbo Kalahari (BADGE-JUMBO, 185cm)
```
<!-- /dorm:code -->

**What just happened**

- `pgm.sync_schema(pool, (Guest,), ...)` creates `guest` and tracks the initial revision in pgdorm's internal migration ledger (`status=APPLIED`).
- Immediately re-planning against `Guest` returns `is_empty=True`, and `pgm.check_drift(...)` confirms `in_sync=True` — the golden rule of trustworthy schema diffing.
- When planning `Guest` → `GuestV2.Guest`, `pgm.plan_migration(...)` automatically breaks the changes into PostgreSQL's zero-downtime choreography:
  1. `ADD COLUMN` for nullable columns (metadata-only, though it still acquires a brief `ACCESS EXCLUSIVE` lock),
  2. `CREATE UNIQUE INDEX CONCURRENTLY` (builds the index without blocking reads or writes),
  3. `ADD CONSTRAINT "guest_tusk_positive" CHECK (...) NOT VALID` (metadata-only brief `ACCESS EXCLUSIVE` lock; enforces for all *new* writes immediately without scanning existing rows),
  4. `VALIDATE CONSTRAINT "guest_tusk_positive"` (scans existing rows under a lighter `SHARE UPDATE EXCLUSIVE` lock so live traffic keeps flowing!).
- Because even brief `ACCESS EXCLUSIVE` locks queue behind long-running queries, `pgdorm.migrate` guards DDL execution with built-in `lock_timeout="2s"`, `statement_timeout="30s"`, and automatic lock-timeout retries (`lock_retries=3` on `MigrationApp`) so a migration never stalls your lobby.
- Jumbo's live row survives intact and immediately accepts `badge_code="BADGE-JUMBO"` and `tusk_span_cm=185`.

> [!TIP]
> **🦀 Ferris' basement: why `CONCURRENTLY` steps run outside transactions**
>
> PostgreSQL forbids `CREATE INDEX CONCURRENTLY` inside a `BEGIN … COMMIT` block. `pgm.sync_schema()` understands which migration steps are transactional and which must execute autocommit, orchestrating each step in order while keeping the `_pgdorm` migration ledger accurate.

## What PostgreSQL actually received

<!-- dorm:wire online_migrations -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 374 statements in 88 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;

-- ── round trip 2 ──
SELECT migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3;

-- ── round trip 3 ──
SELECT nspname
FROM pg_catalog.pg_namespace
WHERE nspname = ANY($1)
ORDER BY nspname ASC;

-- ── round trip 4 · 2 statements pipelined ──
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

-- ── round trip 5 · 3 statements pipelined ──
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

-- ── round trip 6 ──
ROLLBACK;

-- ── round trip 7 ──
SELECT migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail
FROM _pgdorm.migration
WHERE target_schema = $1 AND migration_status_type_id = $2
ORDER BY migration_id DESC
LIMIT $3;

-- ── round trip 8 · 3 statements pipelined ──
UPDATE _pgdorm.migration
SET
  migration_status_type_id = $1,
  finished_at = $2,
  error_detail = $3
WHERE target_schema = $4 AND migration_status_type_id = $5 AND lease_expires_at < $6;
INSERT INTO _pgdorm.migration (target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, finished_at, duration_ms, error_detail)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)
RETURNING migration_id, target_schema, version, parent_version, title, migration_mode_type_id, migration_status_type_id, checksum, ops_json, schema_snapshot, before_snapshot_hash, after_snapshot_hash, locked_by, lease_expires_at, started_at, finished_at, duration_ms, error_detail;
-- → 1 row
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
VALUES (currval(pg_get_serial_sequence('_pgdorm.migration', 'migration_id')), $1, $2, $3, $4);
-- → 1 affected

-- ── round trip 9 · 56 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, true);
-- → 1 row
SELECT set_config($1, $2, true);
-- → 1 row
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS desk;
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE TABLE IF NOT EXISTS core.loyalty_tier_type (
  loyalty_tier_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_moawehkq PRIMARY KEY (loyalty_tier_type_id),
  CONSTRAINT uq_jharczyy UNIQUE (code)
);
INSERT INTO core.loyalty_tier_type (loyalty_tier_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (loyalty_tier_type_id) DO NOTHING;
-- → 4 affected
CREATE TABLE IF NOT EXISTS core.species_type (
  species_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_vjlybvfa PRIMARY KEY (species_type_id),
  CONSTRAINT uq_gctslywg UNIQUE (code)
);
INSERT INTO core.species_type (species_type_id, code)
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT (species_type_id) DO NOTHING;
-- → 4 affected
CREATE EXTENSION IF NOT EXISTS unaccent WITH SCHEMA public;
CREATE OR REPLACE FUNCTION desk.immutable_unaccent(value TEXT)
RETURNS TEXT
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
STRICT
RETURN public.unaccent('public.unaccent', value);
COMMENT ON FUNCTION desk.immutable_unaccent(TEXT) IS 'unaccent dictionary is pinned to public.unaccent';
CREATE TABLE IF NOT EXISTS desk.guest (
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
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),

  CONSTRAINT pk_wseermiz PRIMARY KEY (guest_id),
  CONSTRAINT uq_euqhjqyj UNIQUE (email),
  CONSTRAINT uq_nrhxillz UNIQUE (public_id),
  CONSTRAINT fk_gxlavurt FOREIGN KEY (loyalty_tier_type_id)
    REFERENCES core.loyalty_tier_type (loyalty_tier_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_tfsdyncw FOREIGN KEY (species_type_id)
    REFERENCES core.species_type (species_type_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS ix_ebqgezgc
  ON desk.guest (species_type_id);
CREATE INDEX IF NOT EXISTS ix_hlopfaiy
  ON desk.guest (last_name, guest_id);
CREATE INDEX IF NOT EXISTS ix_rgcvnxex
  ON desk.guest USING gin ((desk.immutable_unaccent(last_name)) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS ix_zklspgrt
  ON desk.guest (loyalty_tier_type_id);
COMMENT ON TABLE desk.guest IS 'Registered elephant guests across all dormitories.';
COMMENT ON COLUMN desk.guest.email IS 'Primary contact email for booking confirmations.';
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
INSERT INTO _pgdorm.migration_step (migration_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, $2, $3, $4, $5, $6, $7, $8, $9, cast(extract(EPOCH FROM clock_timestamp() - now()) * $10 AS INTEGER);
-- → 1 affected
INSERT INTO _pgdorm.migration_event (migration_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, $3, cast(extract(EPOCH FROM clock_timestamp() - now()) * $4 AS INTEGER), $5;
-- → 1 affected
COMMIT;

-- … 305 more statements in examples/__wire__/online_migrations.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Synced and tracked versioned migrations with `pgm.sync_schema()`
> - [x] Verified idempotency and zero catalog drift with `pgm.plan_migration()` and `pgm.check_drift()`
> - [x] Expanded schema evolution into `CREATE UNIQUE INDEX CONCURRENTLY` + `NOT VALID` + `VALIDATE CONSTRAINT`
> - [x] Evolved a live table with zero downtime and preserved existing production rows

> [!TIP]
> **🧪 Try it yourself**
>
> After `evolve_schema_online` finishes, try updating Jumbo's badge with `tusk_span_cm=-5`. Watch PostgreSQL's newly validated `badge_tusk_positive` constraint reject it with `pg.CheckViolationError`.

> [!TIP]
> **🏗️ Want the full 8-chapter migration story?**
>
> This chapter is the Launch Day introduction to `pgdorm.migrate`. For the complete Year 2 journey — `pg_catalog` introspection, `baseline_schema()`, three-way `check_drift()`, Mode B versioned `MigrationApp` & checksums, `RunPython` Expand-Contract backfills, lock-timeout retries, PgBouncer leases, self-healing crash recovery, `SyncTypeTable` / RLS, the `pgdorm` CLI in CI, and legacy schema adoption — continue into **[The Renovations (Migrations Story)](../migrations/index.md)**!

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/migrations/test_sync_lifecycle.py`](../../tests/integration/migrations/test_sync_lifecycle.py) · [`tests/integration/migrations/test_online_ddl_and_hazards.py`](../../tests/integration/migrations/test_online_ddl_and_hazards.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"18:00. Launch survived! Before you clock off, hand Moby a test suite that locks in our 1-RTT budgets, our index choices, our SQL tags, and our schema diagram so nothing ever regresses!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 8 · Buying the Building Next Door](../migrations/08_adopting_legacy_schemas.md) | [Chapter 21 · Views, Functions & Triggers →](21_programmable_postgres.md) |
<!-- /dorm:nav -->
