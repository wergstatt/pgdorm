# Chapter 2 — Knocking Down Walls Safely

<!-- dorm:hero -->
**Renovations · Act I · Chapter 2** · 🕛 Year 2 · Spring · 14:10 · ⏱ 11 min read · 🥜🥜🥜◌◌

`LockMode` · `HazardLevel` · `UnsafeMigrationError` · `NOT NULL NOT VALID` · `view_dependency`

▶ Run it yourself: [`examples/mig_online_ddl_and_hazards.py`](../../examples/mig_online_ddl_and_hazards.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=lobby -->
> *Year 2 · Spring, 14:10. A whole herd checks in at the front desk while Management drops off a four-item change to `Room`.*
>
> **📝 Management:** "ENFORCE `floor >= 0`, ADD A UNIQUE `(dormitory_id, floor, number)` CONSTRAINT, WIDEN `number`, AND DROP `out_of_service` — RIGHT NOW!"
>
> **🦒 Gerald (smug):** Easy! One `ALTER TABLE room ADD CHECK (floor >= 0), ADD UNIQUE (dormitory_id, floor, number), DROP COLUMN out_of_service;` and we're done by 14:11!
>
> **🦛 Otis (worried):** That single statement takes an `ACCESS EXCLUSIVE` lock for the entire table scan AND silently wipes `out_of_service`! Let the planner expand safe changes into online steps and block every rewrite or drop until reviewed.

## The mission

Every DDL statement in PostgreSQL acquires a lock — some (`SHARE UPDATE EXCLUSIVE`) let reads and writes keep flying, while others (`ACCESS EXCLUSIVE` during a full-table scan or rewrite) freeze the lobby. In this renovation, Maya edits `Room` in place and watches `pgdorm.migrate` protect the live table:

1. harden `Room` using **zero-downtime online DDL** (`CREATE UNIQUE INDEX CONCURRENTLY`, `CHECK (floor >= 0) NOT VALID` + `VALIDATE CONSTRAINT` in a separate transaction, metadata-only `VARCHAR(8) → TEXT` widening on `number`, and a `VIRTUAL` generated column `heavy_duty`),
2. watch `pgdm.UnsafeMigrationError` catch full-table-rewrite hazards (`volatile_column_default_rewrite`, `stored_generated_column_rewrite`, `alter_column_type_rewrite`) and destructive drops (`drop_column`) **before** any DDL hits PostgreSQL,
3. explicitly opt into reviewed maintenance-window changes with `pgdm.MigrationPolicy(allow_breaking=True, allow_destructive=True)` (or `--allow-breaking --allow-destructive` on the CLI).

> [!WARNING]
> **🦒 Gerald's plan**
>
> Run `ALTER TABLE room ADD CHECK (floor >= 0)` and `ADD COLUMN trace_id UUID DEFAULT uuidv7()` directly during rush hour: PostgreSQL scans or rewrites every page under `ACCESS EXCLUSIVE`, queuing every live request behind it.

## 1. Lock modes & hazard levels at a glance

`pgdorm.migrate` tags every compiled `MigrationStep` with a PostgreSQL `LockMode` and classifies every `MigrationOp` into a `HazardLevel`:

| `LockMode` | Blocks reads (`SELECT`)? | Blocks writes (`INSERT`/`UPDATE`/`DELETE`)? | Typical online step |
| :--- | :---: | :---: | :--- |
| `NONE` | No | No | `SyncTypeTable` DML, `RunPython` |
| `SHARE_UPDATE_EXCLUSIVE` | No | No | `CREATE/DROP INDEX CONCURRENTLY`, `VALIDATE CONSTRAINT`, `ANALYZE` |
| `SHARE` | No | Yes | Non-concurrent `CREATE INDEX` (`online=False`) |
| `SHARE_ROW_EXCLUSIVE` | No | Yes | Trigger / FK parent-side lock |
| `ACCESS_EXCLUSIVE` | Yes | Yes | Brief metadata-only `ADD COLUMN`, `ADD CONSTRAINT ... NOT VALID`, or table rewrites |

| `HazardLevel` | Blocked by default? | Unblock flag | Examples |
| :--- | :---: | :--- | :--- |
| `SAFE` | No | — | Nullable `ADD COLUMN`, `VARCHAR→TEXT`, `VIRTUAL` generated, `CONCURRENTLY` index |
| `LOCK_SENSITIVE` | No | — | Brief metadata locks or operational notices |
| `BREAKING` | **Yes** (`UnsafeMigrationError`) | `MigrationPolicy(allow_breaking=True)` | Volatile default rewrite, `STORED` generated rewrite, `INT4→INT8` rewrite, renames |
| `DESTRUCTIVE` | **Yes** (`UnsafeMigrationError`) | `MigrationPolicy(allow_destructive=True)` | `DROP TABLE`, `DROP COLUMN` |

## 2. Online choreography & metadata-only widenings

Edit `Room` in place to widen `number` from `Code` (`VARCHAR(8)`) to `str` (`TEXT`), add a `VIRTUAL` generated `heavy_duty` column, enforce `floor >= 0`, and add a composite unique constraint:

<!-- dorm:schema-diff mig_online_ddl_and_hazards#OnlineHardened.Room -->
```diff title="models.py · Room"
-class Room(OpsTable):
-    room_id: Col[int] = pgd.pk()
-    dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
-    number: Col[Code]
-    floor: Col[pgd.Int2]
-    room_category_type_id: Col[RoomCategory]
-    max_weight_kg: Col[pgd.Int4] = pgd.col(default=6_000)
-    max_guests: Col[pgd.Int2]
-    amenities: Col[list[str]] = pgd.col(default_factory=list)
-    out_of_service: Col[bool] = pgd.col(default=False)
+class Room(pgd.Table, schema="ops"):
+    room_id: pgd.Col[int] = pgd.pk()
+    dormitory_id: pgd.Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
+    number: pgd.Col[str]
+    floor: pgd.Col[pgd.Int2]
+    room_category_type_id: pgd.Col[RoomCategory]
+    max_weight_kg: pgd.Col[pgd.Int4] = pgd.col(default=6_000)
+    max_guests: pgd.Col[pgd.Int2]
+    amenities: pgd.Col[list[str]] = pgd.col(default_factory=list)
+    out_of_service: pgd.Col[bool] = pgd.col(default=False)
+    heavy_duty: pgd.Col[bool] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
 
     @classmethod
     ...
             pgd.Check(cls.max_weight_kg >= 500),
             pgd.Check(cls.max_guests.between(1, 8)),
+            pgd.Check(cls.floor >= 0),
             pgd.Unique(cls.dormitory_id, cls.number),
+            pgd.Unique(cls.dormitory_id, cls.floor, cls.number),
             pgd.Index(
                 cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
             ),
         )
+
+    @classmethod
+    def __generated__(cls) -> tuple[pgd.Generated, ...]:
+        return (pgd.Generated(cls.heavy_duty, cls.max_weight_kg >= 6000),)
```
<!-- /dorm:schema-diff -->

When `online=True` (the default), `plan_migration()` automatically splits the diff into autocommit and separate-transaction phases:

<!-- dorm:code mig_online_ddl_and_hazards#online_choreography_and_widenings -->
```python title="examples/mig_online_ddl_and_hazards.py · online_choreography_and_widenings" hl_lines="34 40 52 57 101"
async def online_choreography_and_widenings(pool: pgd.Pool) -> None:
    await pgdm.sync_schema(pool, BASE_TABLES, title="init_rooms")
    (dorm_id,) = await pool.one(
        pgd.insert(Dormitory)
        .values(
            Dormitory(
                code="LIS-01",
                name="Tagus House",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2024, 5, 1),
            )
        )
        .returning(Dormitory.dormitory_id)
    )
    await pool.execute(
        pgd.insert(Room).values(
            Room(
                dormitory_id=dorm_id,
                number="101",
                floor=1,
                room_category_type_id=RoomCategory.PRIVATE,
                max_weight_kg=6_500,
                max_guests=2,
            )
        )
    )

    # Plan online changes: widen VARCHAR(8)->TEXT, add VIRTUAL column, add UNIQUE index
    # CONCURRENTLY, and enforce CHECK (floor >= 0) online via NOT VALID + VALIDATE.
    plan = await pgdm.plan_migration(pool, ONLINE_TABLES, title="online_hardening")
    print(f"online hazards: breaking={plan.has_breaking} destructive={plan.has_destructive}")
    # => online hazards: breaking=False destructive=False

    step_summary = [
        (s.op_kind, s.lock_mode.name, s.transactional, s.separate_tx) for s in plan.steps
    ]
    print(f"online step count={len(step_summary)}")
    # => online step count=6
    has_concurrent_uniq = any(
        s.sql and "CREATE UNIQUE INDEX CONCURRENTLY" in s.sql and not s.transactional
        for s in plan.steps
    )
    has_separate_validate = any(
        s.sql and "VALIDATE CONSTRAINT" in s.sql and s.separate_tx for s in plan.steps
    )
    print(
        f"online steps: concurrent_uniq={has_concurrent_uniq} "
        f"separate_validate={has_separate_validate}"
    )
    # => online steps: concurrent_uniq=True separate_validate=True

    await pgdm.sync_schema(pool, ONLINE_TABLES, title="online_hardening")
    row = await pool.one(pgd.select(OnlineHardened.Room).where(OnlineHardened.Room.number == "101"))
    print(f"preserved row: number={row.number} heavy_duty={row.heavy_duty}")
    # => preserved row: number=101 heavy_duty=True

    # Promote a prebuilt UNIQUE covering index, REINDEX CONCURRENTLY, and PG 19 REPACK.
    await pgdm.apply_ddl(
        pool,
        pgdm.CreateIndex(
            table="ops.room",
            index=pgdm.IndexSnapshot(
                name="uix_room_code_inc",
                columns=("dormitory_id", "number"),
                unique=True,
                include=("floor",),
            ),
        ),
        pgdm.AddUnique(
            table="ops.room",
            unique=pgdm.UniqueSnapshot(
                name="uq_room_promoted",
                columns=("dormitory_id", "number"),
            ),
            using_index="uix_room_code_inc",
        ),
        pgdm.ReindexIndex(name="uq_room_promoted", concurrently=True, schema="ops"),
        schema="ops",
        online=True,
    )
    if pool.server_version_num >= 190_000:
        await pgdm.apply_ddl(
            pool,
            pgdm.RepackTable(table="ops.room", concurrently=True, analyze=True),
            schema="ops",
            online=True,
        )
    await pgdm.apply_ddl(
        pool,
        pgdm.DropConstraint(
            table="ops.room",
            name="uq_room_promoted",
            constraint_kind=pgdm.enums.ConstraintKind.UNIQUE,
        ),
        schema="ops",
        online=True,
    )
    print(f"online maintenance complete (repack_supported={pool.server_version_num >= 190_000})")
    # => online maintenance complete (repack_supported=True)
```
<!-- /dorm:code -->

**What just happened**

- `VARCHAR(8) → TEXT` on `number` and `mode=pgd.enums.GeneratedMode.VIRTUAL` on `heavy_duty` are metadata-only in PostgreSQL, so `plan.has_breaking == False` and `plan.has_destructive == False`.
- Adding `CHECK (floor >= 0)` expanded into PostgreSQL's native two-step sequence: `ADD CONSTRAINT ... CHECK (floor >= 0) NOT VALID` (instant metadata lock) followed in a **separate transaction** (`separate_tx=True`) by `VALIDATE CONSTRAINT` under `SHARE_UPDATE_EXCLUSIVE`!
- Adding `UNIQUE (dormitory_id, floor, number)` expanded into an autocommit `CREATE UNIQUE INDEX CONCURRENTLY` (`transactional=False`) followed by attaching it with `ADD CONSTRAINT ... UNIQUE USING INDEX`.

## 3. Hazard guardrails (`UnsafeMigrationError`) & explicit opt-in

Adding a volatile default (`pgd.uuidv7()`), a `STORED` generated column, or dropping `out_of_service` all fail closed until you pass `pgdm.MigrationPolicy(allow_breaking=True, allow_destructive=True)` (or `--allow-breaking` / `--allow-destructive`):

<!-- dorm:schema-diff mig_online_ddl_and_hazards#OnlineHardened.Room mig_online_ddl_and_hazards#RewriteBlocked.Room title="models.py · Room (rewrite hazards)" -->
```diff title="models.py · Room (rewrite hazards)"
 class Room(pgd.Table, schema="ops"):
     ...
     out_of_service: pgd.Col[bool] = pgd.col(default=False)
     heavy_duty: pgd.Col[bool] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
+    trace_id: pgd.Col[UUID] = pgd.col(default=pgd.uuidv7())
+    stored_load_t: pgd.Col[Annotated[Decimal, pgd.Numeric(10, 2)]] = pgd.generated(
+        mode=pgd.enums.GeneratedMode.STORED
+    )
 
     @classmethod
     ...
     @classmethod
     def __generated__(cls) -> tuple[pgd.Generated, ...]:
-        return (pgd.Generated(cls.heavy_duty, cls.max_weight_kg >= 6000),)
+        return (
+            pgd.Generated(cls.heavy_duty, cls.max_weight_kg >= 6000),
+            pgd.Generated(cls.stored_load_t, cls.max_weight_kg * Decimal("0.001")),
+        )
```
<!-- /dorm:schema-diff -->

<!-- dorm:schema-diff mig_online_ddl_and_hazards#OnlineHardened.Room mig_online_ddl_and_hazards#DropOutOfService.Room title="models.py · Room (drop out_of_service)" -->
```diff title="models.py · Room (drop out_of_service)"
 class Room(pgd.Table, schema="ops"):
     ...
     max_guests: pgd.Col[pgd.Int2]
     amenities: pgd.Col[list[str]] = pgd.col(default_factory=list)
-    out_of_service: pgd.Col[bool] = pgd.col(default=False)
     heavy_duty: pgd.Col[bool] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
 
     ...
             pgd.Unique(cls.dormitory_id, cls.number),
             pgd.Unique(cls.dormitory_id, cls.floor, cls.number),
-            pgd.Index(
-                cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
-            ),
+            pgd.Index(cls.dormitory_id, cls.room_category_type_id),
         )
 
```
<!-- /dorm:schema-diff -->

<!-- dorm:code mig_online_ddl_and_hazards#hazard_guardrails_and_opt_ins -->
```python title="examples/mig_online_ddl_and_hazards.py · hazard_guardrails_and_opt_ins" hl_lines="8 16 28"
async def hazard_guardrails_and_opt_ins(pool: pgd.Pool) -> None:
    # Volatile defaults (uuidv7) and STORED generated columns force a full table rewrite.
    try:
        await pgdm.sync_schema(pool, REWRITE_TABLES, title="rewrite_blocked")
    except pgdm.UnsafeMigrationError as exc:
        codes = ", ".join(sorted(h.code for h in exc.hazards))
        print(f"rewrite hazards: {codes}")
        # => rewrite hazards: stored_generated_column_rewrite, volatile_column_default_rewrite

    # Dropping out_of_service + INT4->INT8 rewrite on max_weight_kg both fail closed.
    try:
        await pgdm.sync_schema(pool, DROP_TABLES, title="cleanup_blocked")
    except pgdm.UnsafeMigrationError as exc:
        pairs = ", ".join(sorted({f"{h.level.name}:{h.code}" for h in exc.hazards}))
        print(f"drop+rewrite: {pairs}")
        # => drop+rewrite: DESTRUCTIVE:drop_column

    # Once reviewed for a maintenance window, explicit opt-in flags allow execution.
    rec = await pgdm.sync_schema(
        pool,
        DROP_TABLES,
        title="drop_legacy_and_widen_int8",
        policy=pgdm.MigrationPolicy(allow_breaking=True, allow_destructive=True),
    )
    assert rec is not None
    drift = await pgdm.check_drift(pool, tables=DROP_TABLES)
    print(f"opted-in migration={rec.slug} in_sync={drift.in_sync}")
    # => opted-in migration=<UTC_VER>_drop_legacy_and_widen_int8 in_sync=True
```
<!-- /dorm:code -->

## What PostgreSQL actually received

<!-- dorm:wire mig_online_ddl_and_hazards -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 243 statements in 56 round trips (captured live on PostgreSQL)</summary>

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
WHERE deptype = $1 AND classid = $2;
-- → 2 rows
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

-- ── round trip 3 · 12 statements pipelined ──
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

-- ── round trip 4 · 4 statements pipelined ──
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

-- ── round trip 5 · 17 statements pipelined ──
BEGIN;
SELECT set_config(u.k, u.v, true) FROM (SELECT k, v, ord FROM unnest($1, $2) WITH ORDINALITY AS t(k, v, ord) ORDER BY ord) AS u;
-- → 2 rows
SELECT pg_advisory_xact_lock(hashtext($1)), pg_advisory_xact_lock(hashtext($2)), pg_advisory_xact_lock(hashtext($3));
-- → 1 row
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS ops;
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
INSERT INTO _pgdorm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms)
SELECT $1, u.step_index, u.op_kind, u.target_table, u.sql_text, u.lock_mode, u.hazard, u.transactional, $2, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER)
FROM unnest($4, $5, $6, $7, $8, $9, $10) WITH ORDINALITY AS u(step_index, op_kind, target_table, sql_text, lock_mode, hazard, transactional, ord);
-- → 11 affected
INSERT INTO _pgdorm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT $1, $2, u.step_index, cast(extract(EPOCH FROM clock_timestamp() - now()) * $3 AS INTEGER), u.detail
FROM unnest($4, $5) WITH ORDINALITY AS u(step_index, detail, ord);
-- → 11 affected
COMMIT;

-- ── round trip 6 · 4 statements pipelined ──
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

-- … 201 more statements in examples/__wire__/mig_online_ddl_and_hazards.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Expanded unique constraints, `CHECK` constraints, and `NOT NULL` into `CONCURRENTLY` + `NOT VALID` / `VALIDATE` steps
> - [x] Applied metadata-only widenings (`VARCHAR→TEXT`, `NUMERIC`, `VIRTUAL` generated) with zero breaking hazards
> - [x] Caught table-rewrite and column-drop hazards with `UnsafeMigrationError`, then opted in explicitly
> - [x] Verified preflight `DESTRUCTIVE` and `BREAKING` hazard gating before executing online DDL

> [!TIP]
> **🧪 Try it yourself**
>
> Call `pgdm.plan_migration(pool, ONLINE_TABLES, online=False)` and compare `len(plan.steps)` and `step.transactional` — notice how `online=False` collapses `CONCURRENTLY` and `NOT VALID` back into single-transaction DDL (useful for empty greenfield databases or fast unit fixtures).

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/migrations/test_online_ddl_and_hazards.py`](../../tests/integration/migrations/test_online_ddl_and_hazards.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"Online steps kept the lobby open! Now we have staging, Lisbon prod, and Porto prod — stop running ad-hoc syncs and give us signed, code-reviewed, checksummed work orders in Git!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 1 · Opening the Blueprints](01_blueprints_and_sync.md) | [Chapter 3 · Signed Work Orders →](03_versioned_migrations.md) |
<!-- /dorm:nav -->
