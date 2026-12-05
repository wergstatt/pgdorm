# Chapter 2 — Knocking Down Walls Safely

<!-- dorm:hero -->
**Path 1 · Chapter 2** · 🕛 Year 2 · Spring · 14:10 · ⏱ 12 min read · 🥜🥜🥜◌◌

`LockMode` · `HazardLevel` · `UnsafeMigrationError` · `NOT NULL NOT VALID` · `view_dependency`

▶ Run it yourself: [`examples/235_mig_online_ddl_and_hazards.py`](../../examples/235_mig_online_ddl_and_hazards.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=lobby -->
> *Year 2 · Spring, 14:10. A whole herd checks in at the front desk while Management drops off a four-item change to `Room`.*
>
> **📝 Management:** "ENFORCE `floor >= 0`, ADD A UNIQUE `(dormitory_id, floor, number)` CONSTRAINT, WIDEN `number` AND `max_weight_kg`, AND DROP `out_of_service` — RIGHT NOW!"
>
> **🐼 Panda (smug):** Easy! One `ALTER TABLE room ADD CHECK (floor >= 0), ADD UNIQUE (dormitory_id, floor, number), ALTER COLUMN max_weight_kg TYPE bigint, DROP COLUMN out_of_service;` and we're done by 14:11!
>
> **🦀 Ferris (worried):** That single statement takes an `ACCESS EXCLUSIVE` lock for the entire table scan AND silently wipes `out_of_service`! Let the planner expand safe changes into online steps and block every rewrite or drop until reviewed.

## The mission

Every DDL statement in PostgreSQL acquires a lock — some (`SHARE UPDATE EXCLUSIVE`) let reads and writes keep flying, while others (`ACCESS EXCLUSIVE` during a full-table scan or rewrite) freeze the lobby. In this renovation, Maya edits `Room` in place and watches `pgdorm.migrate` protect the live table:

1. harden `Room` using **zero-downtime online DDL** (`CREATE UNIQUE INDEX CONCURRENTLY`, `CHECK (floor >= 0) NOT VALID` + `VALIDATE CONSTRAINT` in a separate transaction, metadata-only `VARCHAR(8) → TEXT` widening on `number`, and a `VIRTUAL` generated column `heavy_duty`),
2. watch `pgm.UnsafeMigrationError` catch full-table-rewrite hazards (`volatile_column_default_rewrite`, `stored_generated_column_rewrite`, `alter_column_type_rewrite`) and destructive drops (`drop_column`) **before** any DDL hits PostgreSQL,
3. explicitly opt into reviewed maintenance-window changes with `allow_breaking=True` and `allow_destructive=True` (or `--allow-breaking --allow-destructive` on the CLI),
4. see how `pgdorm.migrate` inspects `pg_depend` to block column/table drops or retypes that would shatter an unmanaged view or materialized view (`view_dependency`).

> [!WARNING]
> **🐼 The Panda's plan**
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
| `WARNING` | No | — | Brief metadata locks or operational notices |
| `BREAKING` | **Yes** (`UnsafeMigrationError`) | `allow_breaking=True` | Volatile default rewrite, `STORED` generated rewrite, `INT4→INT8` rewrite, `view_dependency`, renames |
| `DESTRUCTIVE` | **Yes** (`UnsafeMigrationError`) | `allow_destructive=True` | `DROP TABLE`, `DROP COLUMN` |

## 2. Online choreography & metadata-only widenings

Edit `Room` in place to widen `number` from `Code` (`VARCHAR(8)`) to `str` (`TEXT`), add a `VIRTUAL` generated `heavy_duty` column, enforce `floor >= 0`, and add a composite unique constraint:

<!-- dorm:schema-diff mig_online_ddl_and_hazards#OnlineHardened.Room -->
```diff title="models.py · Room"
-class Room(OpsTable):
+class Room(pg.Table, schema="ops"):
     room_id: Col[int] = pg.pk(default=pg.identity())
     dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
-    number: Col[Code]
+    number: Col[str]
     floor: Col[pg.Int2]
     room_category_type_id: Col[RoomCategory]
     ...
     amenities: Col[list[str]] = pg.col(default_factory=list)
     out_of_service: Col[bool] = pg.col(default=False)
+    heavy_duty: Col[bool] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
 
     @classmethod
     ...
             pg.Check(cls.max_weight_kg >= 500),
             pg.Check(cls.max_guests.between(1, 8)),
+            pg.Check(cls.floor >= 0),
             pg.Unique(cls.dormitory_id, cls.number),
+            pg.Unique(cls.dormitory_id, cls.floor, cls.number),
             pg.Index(
                 cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
             ),
         )
+
+    @classmethod
+    def __generated__(cls) -> tuple[pg.Generated, ...]:
+        return (pg.Generated(cls.heavy_duty, cls.max_weight_kg >= 6000),)
```
<!-- /dorm:schema-diff -->

When `online=True` (the default), `plan_migration()` automatically splits the diff into autocommit and separate-transaction phases:

<!-- dorm:code mig_online_ddl_and_hazards#online_choreography_and_widenings -->
```python title="examples/235_mig_online_ddl_and_hazards.py · online_choreography_and_widenings" hl_lines="34 40 52 57"
async def online_choreography_and_widenings(pool: pg.Pool) -> None:
    await pgm.sync_schema(pool, BASE_TABLES, title="init_rooms")
    (dorm_id,) = await pool.one(
        pg.insert(Dormitory)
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
        pg.insert(Room).values(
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
    plan = await pgm.plan_migration(pool, ONLINE_TABLES, title="online_hardening")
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

    await pgm.sync_schema(pool, ONLINE_TABLES, title="online_hardening")
    row = await pool.one(pg.select(OnlineHardened.Room).where(OnlineHardened.Room.number == "101"))
    print(f"preserved row: number={row.number} heavy_duty={row.heavy_duty}")
    # => preserved row: number=101 heavy_duty=True
```
<!-- /dorm:code -->

**What just happened**

- `VARCHAR(8) → TEXT` on `number` and `mode=pg.enums.GeneratedMode.VIRTUAL` on `heavy_duty` are metadata-only in PostgreSQL, so `plan.has_breaking == False` and `plan.has_destructive == False`.
- Adding `CHECK (floor >= 0)` expanded into PostgreSQL's native two-step sequence: `ADD CONSTRAINT ... CHECK (floor >= 0) NOT VALID` (instant metadata lock) followed in a **separate transaction** (`separate_tx=True`) by `VALIDATE CONSTRAINT` under `SHARE_UPDATE_EXCLUSIVE`!
- Adding `UNIQUE (dormitory_id, floor, number)` expanded into an autocommit `CREATE UNIQUE INDEX CONCURRENTLY` (`transactional=False`) followed by attaching it with `ADD CONSTRAINT ... UNIQUE USING INDEX`.

## 3. Hazard guardrails (`UnsafeMigrationError`) & explicit opt-in

Adding a volatile default (`pg.uuidv7()`), a `STORED` generated column, widening `INT4 → INT8` on `max_weight_kg`, or dropping `out_of_service` all fail closed until you pass `allow_breaking=True` / `allow_destructive=True` (or `--allow-breaking` / `--allow-destructive`):

<!-- dorm:schema-diff mig_online_ddl_and_hazards#OnlineHardened.Room mig_online_ddl_and_hazards#RewriteBlocked.Room title="models.py · Room (rewrite hazards)" -->
```diff title="models.py · Room (rewrite hazards)"
 class Room(pg.Table, schema="ops"):
     ...
     out_of_service: Col[bool] = pg.col(default=False)
     heavy_duty: Col[bool] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
+    trace_id: Col[UUID] = pg.col(default=pg.uuidv7())
+    stored_load_t: Col[Annotated[Decimal, pg.Numeric(10, 2)]] = pg.generated(
+        mode=pg.enums.GeneratedMode.STORED
+    )
 
     @classmethod
     ...
     @classmethod
     def __generated__(cls) -> tuple[pg.Generated, ...]:
-        return (pg.Generated(cls.heavy_duty, cls.max_weight_kg >= 6000),)
+        return (
+            pg.Generated(cls.heavy_duty, cls.max_weight_kg >= 6000),
+            pg.Generated(cls.stored_load_t, cls.max_weight_kg * Decimal("0.001")),
+        )
```
<!-- /dorm:schema-diff -->

<!-- dorm:schema-diff mig_online_ddl_and_hazards#OnlineHardened.Room mig_online_ddl_and_hazards#DropOutOfService.Room title="models.py · Room (drop + INT4 → INT8 rewrite)" -->
```diff title="models.py · Room (drop + INT4 → INT8 rewrite)"
 class Room(pg.Table, schema="ops"):
     ...
     max_guests: Col[pg.Int2]
     amenities: Col[list[str]] = pg.col(default_factory=list)
-    out_of_service: Col[bool] = pg.col(default=False)
     heavy_duty: Col[bool] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
 
     ...
             pg.Unique(cls.dormitory_id, cls.number),
             pg.Unique(cls.dormitory_id, cls.floor, cls.number),
-            pg.Index(
-                cls.dormitory_id, cls.room_category_type_id, where=cls.out_of_service.is_false()
-            ),
+            pg.Index(cls.dormitory_id, cls.room_category_type_id),
         )
 
```
<!-- /dorm:schema-diff -->

<!-- dorm:code mig_online_ddl_and_hazards#hazard_guardrails_and_opt_ins -->
```python title="examples/235_mig_online_ddl_and_hazards.py · hazard_guardrails_and_opt_ins" hl_lines="8 16 29"
async def hazard_guardrails_and_opt_ins(pool: pg.Pool) -> None:
    # Volatile defaults (uuidv7) and STORED generated columns force a full table rewrite.
    try:
        await pgm.sync_schema(pool, REWRITE_TABLES, title="rewrite_blocked")
    except pgm.UnsafeMigrationError as exc:
        codes = ", ".join(sorted(h.code for h in exc.hazards))
        print(f"rewrite hazards: {codes}")
        # => rewrite hazards: stored_generated_column_rewrite, volatile_column_default_rewrite

    # Dropping out_of_service + INT4->INT8 rewrite on max_weight_kg both fail closed.
    try:
        await pgm.sync_schema(pool, DROP_TABLES, title="cleanup_blocked")
    except pgm.UnsafeMigrationError as exc:
        pairs = ", ".join(sorted({f"{h.level.name}:{h.code}" for h in exc.hazards}))
        print(f"drop+rewrite: {pairs}")
        # => drop+rewrite: DESTRUCTIVE:drop_column

    # Once reviewed for a maintenance window, explicit opt-in flags allow execution.
    rec = await pgm.sync_schema(
        pool,
        DROP_TABLES,
        title="drop_legacy_and_widen_int8",
        allow_breaking=True,
        allow_destructive=True,
    )
    assert rec is not None
    drift = await pgm.check_drift(pool, tables=DROP_TABLES)
    print(f"opted-in migration={rec.slug} in_sync={drift.in_sync}")
    # => opted-in migration=<UTC_VER>_drop_legacy_and_widen_int8 in_sync=True
```
<!-- /dorm:code -->

## 4. Preflight view & materialized-view dependency guards

Even if you pass `allow_destructive=True`, PostgreSQL refuses to drop or retype a column referenced by an unmanaged `VIEW` or `MATERIALIZED VIEW`. `introspect_schema()` queries `pg_depend` + `pg_rewrite` upfront and emits a `BREAKING` `view_dependency` hazard naming the exact dependent views before any migration step runs:

<!-- dorm:test-code tests/integration/migrations/test_view_dependency_hazards.py#test_view_and_matview_dependencies_block_drop_and_retype_preflight -->
```python title="tests/integration/migrations/test_view_dependency_hazards.py · test_view_and_matview_dependencies_block_drop_and_retype_preflight"
@pytest.mark.integration
async def test_view_and_matview_dependencies_block_drop_and_retype_preflight(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """Introspection captures view/matview deps and blocks column drop/retype and table drop."""
    load_sql_schema(
        pg_db,
        pg_info,
        """
        CREATE TABLE invoice (
            invoice_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            amount integer NOT NULL,
            memo text
        );
        CREATE VIEW active_invoices_v AS
            SELECT invoice_id, amount FROM invoice WHERE amount > 0;
        CREATE MATERIALIZED VIEW invoice_totals_mv AS
            SELECT sum(amount) AS total_amount FROM invoice;
        """,
    )

    live = await pgm.introspect_schema(pg_db, pg_db.schema)
    dep_triples = {
        (d.view_name, d.is_materialized, d.table_name, d.column_name)
        for d in live.view_dependencies
    }
    assert ("active_invoices_v", False, "invoice", "amount") in dep_triples
    assert ("invoice_totals_mv", True, "invoice", "amount") in dep_triples

    # 1. Dropping a column referenced by view & matview emits a blocking view_dependency hazard.
    class Invoice(pg.Table, schema="public"):
        invoice_id: pg.Col[int] = pg.pk()
        memo: pg.Col[str | None] = pg.col(default=None)

    drop_plan = await pgm.plan_migration(pg_db, (Invoice,), schema=pg_db.schema)
    drop_vh = [h for h in drop_plan.hazards if h.code == "view_dependency"]
    assert len(drop_vh) == 1
    assert "view 'active_invoices_v'" in drop_vh[0].message
    assert "materialized view 'invoice_totals_mv'" in drop_vh[0].message

    # 2. Retyping a dependent column also emits a blocking view_dependency hazard.
    class _Retype:
        class Invoice(pg.Table, schema="public"):
            invoice_id: pg.Col[int] = pg.pk()
            amount: pg.Col[pg.BigInt] = pg.col()
            memo: pg.Col[str | None] = pg.col(default=None)

    retype_plan = await pgm.plan_migration(pg_db, (_Retype.Invoice,), schema=pg_db.schema)
    retype_vh = [h for h in retype_plan.hazards if h.code == "view_dependency"]
    assert len(retype_vh) == 1
    assert "Retyping" in retype_vh[0].message

    # 3. Dropping an unrelated column (`memo`) is NOT blocked by view_dependency.
    class _DropMemo:
        class Invoice(pg.Table, schema="public"):
            invoice_id: pg.Col[int] = pg.pk()
            amount: pg.Col[pg.Int4] = pg.col()

    memo_plan = await pgm.plan_migration(pg_db, (_DropMemo.Invoice,), schema=pg_db.schema)
    assert not any(h.code == "view_dependency" for h in memo_plan.hazards)

    # 4. Dropping the table itself is blocked by both views.
    drop_tbl_plan = await pgm.plan_migration(pg_db, (), schema=pg_db.schema)
    tbl_vh = [h for h in drop_tbl_plan.hazards if h.code == "view_dependency"]
    assert len(tbl_vh) == 1
    assert "view 'active_invoices_v'" in tbl_vh[0].message
    assert "materialized view 'invoice_totals_mv'" in tbl_vh[0].message
```
<!-- /dorm:test-code -->

## What PostgreSQL actually received

<!-- dorm:wire mig_online_ddl_and_hazards -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 532 statements in 139 round trips (captured live on PostgreSQL)</summary>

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

-- ── round trip 4 · 3 statements pipelined ──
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

-- ── round trip 5 · 3 statements pipelined ──
SELECT pg_class.relname, pg_attribute.attnum, pg_attribute.attname
FROM pg_catalog.pg_attribute
JOIN pg_catalog.pg_class ON pg_attribute.attrelid = pg_class.oid
WHERE pg_class.relnamespace = pg_catalog.pg_my_temp_schema() AND pg_class.relname = ANY($1) AND pg_attribute.attnum > $2;
-- → 20 rows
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

-- ── round trip 9 · 38 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, true);
-- → 1 row
SELECT set_config($1, $2, true);
-- → 1 row
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS ops;
CREATE TABLE IF NOT EXISTS core.region (
  region_id BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL,
  code CHARACTER VARYING(8) NOT NULL,
  name TEXT NOT NULL,
  parent_region_id BIGINT,

  CONSTRAINT pk_rjsydubt PRIMARY KEY (region_id),
  CONSTRAINT uq_mkyshoqo UNIQUE (code),
  CONSTRAINT fk_czwvplpn FOREIGN KEY (parent_region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX IF NOT EXISTS ix_oplurktf
  ON core.region (parent_region_id)
  WHERE parent_region_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS core.room_category_type (
  room_category_type_id INTEGER NOT NULL,
  code TEXT NOT NULL,

  CONSTRAINT pk_isqnmxfy PRIMARY KEY (room_category_type_id),
  CONSTRAINT uq_wzwrddnw UNIQUE (code)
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

  CONSTRAINT pk_urpuwojh PRIMARY KEY (dormitory_id),
  CONSTRAINT uq_ivjxbpoj UNIQUE (code),
  CONSTRAINT fk_hemmicsd FOREIGN KEY (region_id)
    REFERENCES core.region (region_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_injmsxfq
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

  CONSTRAINT pk_firfkjph PRIMARY KEY (room_id),
  CONSTRAINT uq_shlxfdur UNIQUE (dormitory_id, number),
  CONSTRAINT fk_bychcyoy FOREIGN KEY (room_category_type_id)
    REFERENCES core.room_category_type (room_category_type_id) ON DELETE RESTRICT,
  CONSTRAINT fk_jwckuaya FOREIGN KEY (dormitory_id)
    REFERENCES core.dormitory (dormitory_id) ON DELETE CASCADE,
  CONSTRAINT ck_pudrvrvh CHECK (max_guests BETWEEN 1 AND 8),
  CONSTRAINT ck_zbetsifn CHECK (max_weight_kg >= 500)
);
CREATE INDEX IF NOT EXISTS ix_cgjpzwul
  ON ops.room (dormitory_id, room_category_type_id)
  WHERE out_of_service IS FALSE;
CREATE INDEX IF NOT EXISTS ix_hmmggazq
  ON ops.room (room_category_type_id);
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

-- … 480 more statements in examples/__wire__/mig_online_ddl_and_hazards.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Expanded unique constraints, `CHECK` constraints, and `NOT NULL` into `CONCURRENTLY` + `NOT VALID` / `VALIDATE` steps
> - [x] Applied metadata-only widenings (`VARCHAR→TEXT`, `NUMERIC`, `VIRTUAL` generated) with zero breaking hazards
> - [x] Caught table-rewrite and column-drop hazards with `UnsafeMigrationError`, then opted in explicitly
> - [x] Verified preflight `view_dependency` blocking for unmanaged views and materialized views

> [!TIP]
> **🧪 Try it yourself**
>
> Call `pgm.plan_migration(pool, ONLINE_TABLES, online=False)` and compare `len(plan.steps)` and `step.transactional` — notice how `online=False` collapses `CONCURRENTLY` and `NOT VALID` back into single-transaction DDL (useful for empty greenfield databases or fast unit fixtures).

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/migrations/test_online_ddl_and_hazards.py`](../../tests/integration/migrations/test_online_ddl_and_hazards.py) · [`tests/integration/migrations/test_view_dependency_hazards.py`](../../tests/integration/migrations/test_view_dependency_hazards.py) (live PostgreSQL test suites & snapshots)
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
