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

> [!NOTE]
> **Transaction boundaries & acyclic foreign keys:** A single `pgdm.Migration` does not always execute inside one PostgreSQL transaction. Beyond autocommit steps (`CREATE/DROP INDEX CONCURRENTLY`, `VALIDATE CONSTRAINT`), `RunPython` steps always run in their own transaction, and structural DDL barriers (`rename_*`, `alter_column_type`, `drop_*`) start a new transaction boundary so multi-table `ACCESS EXCLUSIVE` locks are released promptly instead of being held across unrelated steps or Python callbacks. Similarly, cyclic physical foreign keys (`A → B` and `B → A`) are intentionally unsupported in greenfield schemas — model mutual references with a dedicated link table or `pgd.logical_fk(...)` instead.

## 2. Online choreography & metadata-only widenings

Edit `Room` in place to widen `number` from `Code` (`VARCHAR(8)`) to `str` (`TEXT`), add a `VIRTUAL` generated `heavy_duty` column, enforce `floor >= 0`, and add a composite unique constraint:

<!-- dorm:schema-diff mig_online_ddl_and_hazards#OnlineHardened.Room -->
```diff title="models.py · Room"
-class Room(OpsTable):
+class Room(pgd.Table, schema="ops"):
     room_id: Col[int] = pgd.pk()
     dormitory_id: Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
-    number: Col[Code]
+    number: Col[str]
     floor: Col[pgd.types.Int2]
     room_category_type_id: Col[RoomCategory]
     ...
     amenities: Col[list[str]] = pgd.col(default_factory=list)
     out_of_service: Col[bool] = pgd.col(default=False)
+    heavy_duty: Col[bool] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
 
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
     out_of_service: Col[bool] = pgd.col(default=False)
     heavy_duty: Col[bool] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
+    trace_id: Col[UUID] = pgd.col(default=pgd.uuidv7())
+    stored_load_t: Col[Annotated[Decimal, pgd.types.Numeric(10, 2)]] = pgd.generated(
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
     max_guests: Col[pgd.types.Int2]
     amenities: Col[list[str]] = pgd.col(default_factory=list)
-    out_of_service: Col[bool] = pgd.col(default=False)
     heavy_duty: Col[bool] = pgd.generated(mode=pgd.enums.GeneratedMode.VIRTUAL)
 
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
<summary>🔭 What PostgreSQL received: 240 statements in 54 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 · 5 statements pipelined ──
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

-- ── round trip 2 · 12 statements pipelined ──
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

-- ── round trip 3 · 3 statements pipelined ──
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

-- ── round trip 4 · 16 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, $3), set_config($4, $5, $6), set_config($7, $8, $9), pg_advisory_xact_lock(hashtext($10)), pg_advisory_xact_lock(hashtext($11));
-- → 1 row
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS ops;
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
INSERT INTO _pgdm.migration_step_record (migration_record_id, step_index, op_kind, target_table, sql_text, lock_mode_type_id, hazard_level_type_id, transactional, migration_status_type_id, duration_ms, error_detail)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4, u.c5, u.c6, u.c7, u.c8, u.c9, u.c10
FROM unnest($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, c5, c6, c7, c8, c9, c10, ord)
ORDER BY u.ord;
-- → 11 affected
INSERT INTO _pgdm.migration_event_record (migration_record_id, migration_event_type_id, step_index, duration_ms, detail)
SELECT u.c0, u.c1, u.c2, u.c3, u.c4
FROM unnest($1, $2, $3, $4, $5) WITH ORDINALITY AS u(c0, c1, c2, c3, c4, ord)
ORDER BY u.ord;
-- → 11 affected
COMMIT;

-- ── round trip 5 · 3 statements pipelined ──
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

-- ── round trip 6 · 7 statements pipelined ──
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

-- … 194 more statements in examples/__wire__/mig_online_ddl_and_hazards.sql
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
