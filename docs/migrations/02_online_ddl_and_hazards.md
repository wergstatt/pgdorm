# Chapter 2 — Knocking Down Walls Safely

<!-- dorm:hero -->
**Act I · Chapter 2** · 🕛 Year 2 · Spring · 14:10 · ⏱ 13 min read · 🥜🥜🥜◌◌

`LockMode` · `HazardLevel` · `UnsafeMigrationError` · `NOT NULL NOT VALID` · `view_dependency`

▶ Run it yourself: [`examples/232_mig_online_ddl_and_hazards.py`](../../examples/232_mig_online_ddl_and_hazards.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=lobby -->
> *Year 2 · Spring, 14:10. Jumbo's brass suitcase sits at the luggage desk while a whole herd checks in. Management sends down a four-item schema change.*
>
> **📝 Management:** "MAKE `owner_note` NOT NULL, ADD A UNIQUE INDEX ON `tag`, WIDEN `fee`, AND DROP `legacy_sticker` — RIGHT NOW!"
>
> **🐼 Panda (smug):** Easy! One `ALTER TABLE suitcase SET NOT NULL, ADD UNIQUE (tag), DROP COLUMN legacy_sticker;` and we're done by 14:11!
>
> **🦀 Ferris (worried):** That single statement takes an `ACCESS EXCLUSIVE` lock for the entire table scan AND silently wipes `legacy_sticker`! Let the planner expand safe changes into online steps and block every rewrite or drop until reviewed.

## The mission

Every DDL statement in PostgreSQL acquires a lock — some (`SHARE UPDATE EXCLUSIVE`) let reads and writes keep flying, while others (`ACCESS EXCLUSIVE` during a full-table scan or rewrite) freeze the lobby. In this renovation, Maya will:

1. evolve `V1.Suitcase` → `V2Online.Suitcase` using **zero-downtime online DDL** (`CREATE UNIQUE INDEX CONCURRENTLY`, two-step `SET NOT NULL NOT VALID` + `VALIDATE CONSTRAINT`, `CHECK (...) NOT VALID` + `VALIDATE CONSTRAINT`, metadata-only `VARCHAR(16) → TEXT` and `NUMERIC(8,2) → NUMERIC(12,2)` widenings, and a `VIRTUAL` generated column),
2. watch `pgm.UnsafeMigrationError` catch full-table-rewrite hazards (`volatile_column_default_rewrite`, `stored_generated_column_rewrite`, `alter_column_type_rewrite`) and destructive drops (`drop_column`) **before** any DDL hits PostgreSQL,
3. explicitly opt into reviewed maintenance-window changes with `allow_breaking=True` and `allow_destructive=True`,
4. see how `pgdorm.migrate` inspects `pg_depend` to block column/table drops or retypes that would shatter an unmanaged view or materialized view (`view_dependency`).

> [!WARNING]
> **🐼 The Panda's plan**
>
> Run `ALTER TABLE ... ALTER COLUMN owner_note SET NOT NULL` and `ADD COLUMN trace_id UUID DEFAULT uuidv7()` directly during rush hour: PostgreSQL scans or rewrites every page under `ACCESS EXCLUSIVE`, queuing every live request behind it.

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

Compare `V1.Suitcase` with `V2Online.Suitcase`:

<!-- dorm:schema Room -->
```python title="examples/schema.py · Room"
class Room(pg.Table):
    room_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    number: Col[Code]
    floor: Col[pg.Int2]
    category: Col[RoomCategory] = pg.fk(RoomCategoryType)
    max_weight_kg: Col[pg.Int4] = pg.col(default=6_000)
    max_guests: Col[pg.Int2]
    amenities: Col[list[str]] = pg.col(default_factory=list)
    out_of_service: Col[bool] = pg.col(default=False)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Check(cls.max_weight_kg >= 500),
            pg.Check(cls.max_guests.between(1, 8)),
            pg.Unique(cls.dormitory_id, cls.number),
            pg.Index(cls.dormitory_id, cls.category, where=cls.out_of_service.is_false()),
        )
```
<!-- /dorm:schema -->

<!-- dorm:code mig_online_ddl_and_hazards#V2Online -->
```python title="examples/232_mig_online_ddl_and_hazards.py · V2Online"
class V2Online:
    class Room(pg.Table):
        room_id: pg.Col[int] = pg.pk(default=pg.identity())
        dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
        number: pg.Col[str]
        floor: pg.Col[pg.Int2]
        category: pg.Col[RoomCategory] = pg.fk(RoomCategoryType)
        max_weight_kg: pg.Col[pg.Int4] = pg.col(default=6_000)
        max_guests: pg.Col[pg.Int2]
        amenities: pg.Col[list[str]] = pg.col(default_factory=list)
        out_of_service: pg.Col[bool] = pg.col(default=False)
        heavy_duty: pg.Col[bool] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Check(cls.max_weight_kg >= 500),
                pg.Check(cls.max_guests.between(1, 8)),
                pg.Check(cls.floor >= 0),
                pg.Unique(cls.dormitory_id, cls.number),
                pg.Unique(cls.dormitory_id, cls.floor, cls.number),
                pg.Index(cls.dormitory_id, cls.category, where=cls.out_of_service.is_false()),
            )

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.heavy_duty, cls.max_weight_kg >= 6000),)
```
<!-- /dorm:code -->

When `online=True` (the default), `plan_migration()` automatically splits the diff into autocommit and separate-transaction phases:

<!-- dorm:code mig_online_ddl_and_hazards#online_choreography_and_widenings -->
```python title="examples/232_mig_online_ddl_and_hazards.py · online_choreography_and_widenings" hl_lines="34 40 52 57"
async def online_choreography_and_widenings(pool: pg.Pool) -> None:
    await pgm.sync_schema(pool, V1_TABLES, version="0001_init", name="init_rooms")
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
                category=RoomCategory.PRIVATE,
                max_weight_kg=6_500,
                max_guests=2,
            )
        )
    )

    # Plan V1 -> V2Online: widens VARCHAR(8)->TEXT, adds a VIRTUAL column, adds a UNIQUE
    # index CONCURRENTLY, and enforces CHECK (floor >= 0) online via NOT VALID + VALIDATE.
    plan = await pgm.plan_migration(pool, V2_TABLES, version="0002_online", name="online_hardening")
    print(f"v2 hazards: breaking={plan.has_breaking} destructive={plan.has_destructive}")
    # => v2 hazards: breaking=False destructive=False

    step_summary = [
        (s.op_kind, s.lock_mode.name, s.transactional, s.separate_tx) for s in plan.steps
    ]
    print(f"v2 step count={len(step_summary)}")
    # => v2 step count=6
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

    await pgm.sync_schema(pool, V2_TABLES, version="0002_online", name="online_hardening")
    row = await pool.one(pg.select(V2Online.Room).where(V2Online.Room.number == "101"))
    print(f"preserved row: number={row.number} heavy_duty={row.heavy_duty}")
    # => preserved row: number=101 heavy_duty=True
```
<!-- /dorm:code -->

**What just happened**

- `VARCHAR(16) → TEXT`, `NUMERIC(8,2) → NUMERIC(12,2)`, and `mode=pg.enums.GeneratedMode.VIRTUAL` generated columns are metadata-only in PostgreSQL, so `plan.has_breaking == False` and `plan.has_destructive == False`.
- Making `owner_note` `NOT NULL` expanded into PostgreSQL's native two-step sequence: `ADD CONSTRAINT "suitcase_owner_note_not_null" NOT NULL "owner_note" NOT VALID` (instant metadata lock) followed in a **separate transaction** (`separate_tx=True`) by `VALIDATE CONSTRAINT` under `SHARE_UPDATE_EXCLUSIVE`!
- Making `tag` unique expanded into an autocommit `CREATE UNIQUE INDEX CONCURRENTLY` (`transactional=False`) followed by attaching it with `ADD CONSTRAINT ... UNIQUE USING INDEX`.

## 3. Hazard guardrails (`UnsafeMigrationError`) & explicit opt-in

Adding a volatile default (`pg.uuidv7()`), a `STORED` generated column, widening `INT4 → INT8`, or dropping a column all fail closed until you pass `allow_breaking=True` / `allow_destructive=True`:

<!-- dorm:code mig_online_ddl_and_hazards#V3RewriteBlocked -->
```python title="examples/232_mig_online_ddl_and_hazards.py · V3RewriteBlocked"
class V3RewriteBlocked:
    class Room(pg.Table):
        room_id: pg.Col[int] = pg.pk(default=pg.identity())
        dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
        number: pg.Col[str]
        floor: pg.Col[pg.Int2]
        category: pg.Col[RoomCategory] = pg.fk(RoomCategoryType)
        max_weight_kg: pg.Col[pg.Int4] = pg.col(default=6_000)
        max_guests: pg.Col[pg.Int2]
        amenities: pg.Col[list[str]] = pg.col(default_factory=list)
        out_of_service: pg.Col[bool] = pg.col(default=False)
        heavy_duty: pg.Col[bool] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
        trace_id: pg.Col[UUID] = pg.col(default=pg.uuidv7())
        stored_load_t: pg.Col[Annotated[Decimal, pg.Numeric(10, 2)]] = pg.generated(
            mode=pg.enums.GeneratedMode.STORED
        )

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Check(cls.max_weight_kg >= 500),
                pg.Check(cls.max_guests.between(1, 8)),
                pg.Check(cls.floor >= 0),
                pg.Unique(cls.dormitory_id, cls.number),
                pg.Unique(cls.dormitory_id, cls.floor, cls.number),
                pg.Index(cls.dormitory_id, cls.category, where=cls.out_of_service.is_false()),
            )

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (
                pg.Generated(cls.heavy_duty, cls.max_weight_kg >= 6000),
                pg.Generated(cls.stored_load_t, cls.max_weight_kg * Decimal("0.001")),
            )
```
<!-- /dorm:code -->

<!-- dorm:code mig_online_ddl_and_hazards#V4DropLegacy -->
```python title="examples/232_mig_online_ddl_and_hazards.py · V4DropLegacy"
class V4DropLegacy:
    class Room(pg.Table):
        room_id: pg.Col[int] = pg.pk(default=pg.identity())
        dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
        number: pg.Col[str]
        floor: pg.Col[pg.Int2]
        category: pg.Col[RoomCategory] = pg.fk(RoomCategoryType)
        max_weight_kg: pg.Col[int] = pg.col(default=6_000)
        max_guests: pg.Col[pg.Int2]
        amenities: pg.Col[list[str]] = pg.col(default_factory=list)
        heavy_duty: pg.Col[bool] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Check(cls.max_weight_kg >= 500),
                pg.Check(cls.max_guests.between(1, 8)),
                pg.Check(cls.floor >= 0),
                pg.Unique(cls.dormitory_id, cls.number),
                pg.Unique(cls.dormitory_id, cls.floor, cls.number),
                pg.Index(cls.dormitory_id, cls.category),
            )

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.heavy_duty, cls.max_weight_kg >= 6000),)
```
<!-- /dorm:code -->

<!-- dorm:code mig_online_ddl_and_hazards#hazard_guardrails_and_opt_ins -->
```python title="examples/232_mig_online_ddl_and_hazards.py · hazard_guardrails_and_opt_ins" hl_lines="8 16 30"
async def hazard_guardrails_and_opt_ins(pool: pg.Pool) -> None:
    # Volatile defaults (uuidv7) and STORED generated columns force a full table rewrite.
    try:
        await pgm.sync_schema(pool, V3_TABLES, version="0003_rewrite")
    except pgm.UnsafeMigrationError as exc:
        codes = ", ".join(sorted(h.code for h in exc.hazards))
        print(f"rewrite hazards: {codes}")
        # => rewrite hazards: stored_generated_column_rewrite, volatile_column_default_rewrite

    # Dropping out_of_service + INT4->INT8 rewrite on max_weight_kg both fail closed.
    try:
        await pgm.sync_schema(pool, V4_TABLES, version="0004_cleanup")
    except pgm.UnsafeMigrationError as exc:
        pairs = ", ".join(sorted({f"{h.level.name}:{h.code}" for h in exc.hazards}))
        print(f"drop+rewrite: {pairs}")
        # => drop+rewrite: DESTRUCTIVE:alter_column_type_rewrite, DESTRUCTIVE:drop_column

    # Once reviewed for a maintenance window, explicit opt-in flags allow execution.
    rec = await pgm.sync_schema(
        pool,
        V4_TABLES,
        version="0004_cleanup",
        name="drop_legacy_and_widen_int8",
        allow_breaking=True,
        allow_destructive=True,
    )
    assert rec is not None
    drift = await pgm.check_drift(pool, tables=V4_TABLES)
    print(f"opted-in migration={rec.version} in_sync={drift.in_sync}")
    # => opted-in migration=0004_cleanup in_sync=True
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
    class Invoice(pg.Table):
        invoice_id: pg.Col[int] = pg.pk()
        memo: pg.Col[str | None] = pg.col(default=None)

    drop_plan = await pgm.plan_migration(pg_db, (Invoice,), schema=pg_db.schema)
    drop_vh = [h for h in drop_plan.hazards if h.code == "view_dependency"]
    assert len(drop_vh) == 1
    assert "view 'active_invoices_v'" in drop_vh[0].message
    assert "materialized view 'invoice_totals_mv'" in drop_vh[0].message

    # 2. Retyping a dependent column also emits a blocking view_dependency hazard.
    class InvoiceRetype(pg.Table, strict_pk=False):
        invoice_id: pg.Col[int] = pg.pk()
        amount: pg.Col[pg.BigInt] = pg.col()
        memo: pg.Col[str | None] = pg.col(default=None)

    InvoiceRetype.__pg_table__ = "invoice"
    retype_plan = await pgm.plan_migration(pg_db, (InvoiceRetype,), schema=pg_db.schema)
    retype_vh = [h for h in retype_plan.hazards if h.code == "view_dependency"]
    assert len(retype_vh) == 1
    assert "Retyping" in retype_vh[0].message

    # 3. Dropping an unrelated column (`memo`) is NOT blocked by view_dependency.
    class InvoiceDropMemo(pg.Table, strict_pk=False):
        invoice_id: pg.Col[int] = pg.pk()
        amount: pg.Col[pg.Int4] = pg.col()

    InvoiceDropMemo.__pg_table__ = "invoice"
    memo_plan = await pgm.plan_migration(pg_db, (InvoiceDropMemo,), schema=pg_db.schema)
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
<summary>🔭 What PostgreSQL received: 337 statements in 189 round trips (captured live on PostgreSQL)</summary>

```sql
-- ── round trip 1 ──
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC;

-- ── round trip 2 ──
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2;
-- → 1 row

-- ── round trip 3 ──
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3;

-- ── round trip 4 ──
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC;

-- ── round trip 5 · 2 statements pipelined ──
BEGIN;
CREATE TEMP TABLE "_pgdorm_canon_0" ("dormitory_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "region_id" BIGINT, "code" CHARACTER VARYING(8) NOT NULL, "name" TEXT NOT NULL, "city" TEXT NOT NULL, "country" CHARACTER VARYING(2) NOT NULL, "timezone" TEXT NOT NULL, "check_in" TIME WITHOUT TIME ZONE NOT NULL, "check_out" TIME WITHOUT TIME ZONE NOT NULL, "city_tax" NUMERIC(10,2) NOT NULL DEFAULT 2.50, "opened_on" DATE NOT NULL) ON COMMIT DROP;

-- ── round trip 6 ──
CREATE TEMP TABLE "_pgdorm_canon_1" ("room_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "dormitory_id" BIGINT NOT NULL, "number" CHARACTER VARYING(8) NOT NULL, "floor" SMALLINT NOT NULL, "category" INTEGER NOT NULL, "max_weight_kg" INTEGER NOT NULL DEFAULT 6000, "max_guests" SMALLINT NOT NULL, "amenities" TEXT[] NOT NULL, "out_of_service" BOOLEAN NOT NULL DEFAULT false, CONSTRAINT "ck_skqudmpv" CHECK (max_weight_kg >= 500), CONSTRAINT "ck_zzdaverq" CHECK (max_guests BETWEEN 1 AND 8)) ON COMMIT DROP;

-- ── round trip 7 ──
SELECT
  "oid",
  "relname",
  "relnamespace",
  "relkind",
  "relispartition",
  "relam",
  "relrowsecurity"
FROM "pg_catalog"."pg_class"
WHERE "relnamespace" = pg_catalog.pg_my_temp_schema() AND "relname" = ANY($1);
-- → 2 rows

-- ── round trip 8 ──
SELECT "attrelid", "attnum", "attname"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3;
-- → 20 rows

-- ── round trip 9 ──
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1);
-- → 3 rows

-- ── round trip 10 ──
SELECT "conrelid", "conname", pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = $2;
-- → 2 rows

-- ── round trip 11 ──
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2;
-- → 1 row

-- ── round trip 12 ──
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "name",
  "migration_mode_id",
  "migration_status_id",
  "checksum",
  "ops_json",
  "schema_snapshot",
  "locked_by",
  "lease_expires_at",
  "started_at",
  "finished_at",
  "duration_ms",
  "error_detail"
FROM "_pgdorm"."migration"
WHERE "target_schema" = $1 AND "migration_status_id" = $2
ORDER BY "migration_id" DESC
LIMIT $3;

-- ── round trip 13 · 2 statements pipelined ──
BEGIN;
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row

-- ── round trip 14 ──
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1;
-- → 1 row

-- ── round trip 15 ──
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relnamespace",
  "pg_class"."relkind",
  "pg_class"."relispartition",
  "pg_class"."relam",
  "pg_class"."relrowsecurity"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relkind" = ANY($2) AND "pg_class"."relispartition" = $3
ORDER BY "pg_class"."relname" ASC;
-- → 8 rows

-- ── round trip 16 · 12 statements pipelined ──
SELECT
  "attrelid",
  "attnum",
  "attname",
  pg_catalog.format_type("atttypid", "atttypmod"),
  "attnotnull",
  "attidentity",
  "attgenerated"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3
ORDER BY "attrelid" ASC, "attnum" ASC;
-- → 46 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1);
-- → 3 rows
SELECT
  "conrelid",
  "conname",
  "contype",
  "convalidated",
  "conkey",
  "confrelid",
  "confkey",
  "confdeltype",
  "confdelsetcols",
  "conindid",
  pg_catalog.pg_get_constraintdef("oid"),
  "condeferrable",
  "condeferred"
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "conparentid" = $2 AND "contype" = ANY($3)
ORDER BY "conname" ASC;
-- → 54 rows
SELECT
  "pg_index"."indrelid",
  "pg_index"."indexrelid",
  "idx_cls"."relname",
  "pg_index"."indkey",
  "pg_index"."indnatts",
  "pg_index"."indnkeyatts",
  "pg_index"."indisunique",
  "pg_index"."indisprimary",
  "pg_index"."indisvalid",
  pg_catalog.pg_get_expr("pg_index"."indpred", "pg_index"."indrelid"),
  "pg_am"."amname",
  pg_catalog.pg_get_indexdef("pg_index"."indexrelid"),
  "pg_index"."indoption"
FROM "pg_catalog"."pg_index"
INNER JOIN "pg_catalog"."pg_class" AS "idx_cls" ON "pg_index"."indexrelid" = "idx_cls"."oid"
INNER JOIN "pg_catalog"."pg_am" ON "idx_cls"."relam" = "pg_am"."oid"
WHERE "pg_index"."indrelid" = ANY($1) AND "pg_index"."indisprimary" = $2
ORDER BY "idx_cls"."relname" ASC;
-- → 17 rows
SELECT "partrelid", "partstrat", "partattrs"
FROM "pg_catalog"."pg_partitioned_table"
WHERE "partrelid" = ANY($1);
SELECT
  "view_nsp"."nspname",
  "view_cls"."relname",
  "view_cls"."relkind",
  "pg_depend"."refobjid",
  "pg_depend"."refobjsubid"
FROM "pg_catalog"."pg_depend"
INNER JOIN "pg_catalog"."pg_rewrite" ON "pg_depend"."objid" = "pg_rewrite"."oid"
INNER JOIN "pg_catalog"."pg_class" AS "view_cls" ON "pg_rewrite"."ev_class" = "view_cls"."oid"
INNER JOIN "pg_catalog"."pg_namespace" AS "view_nsp" ON "view_cls"."relnamespace" = "view_nsp"."oid"
WHERE "pg_depend"."refobjid" = ANY($1) AND "pg_depend"."deptype" = $2 AND "view_cls"."relkind" = ANY($3) AND NOT ("view_nsp"."nspname" = ANY($4));
SELECT "oid", "extname", "extnamespace"
FROM "pg_catalog"."pg_extension"
ORDER BY "extname" ASC;
-- → 4 rows
SELECT "migration_mode_type_id", "code"
FROM "_pgdorm"."migration_mode_type"
ORDER BY "migration_mode_type_id" ASC;
-- → 3 rows
SELECT "migration_status_type_id", "code"
FROM "_pgdorm"."migration_status_type"
ORDER BY "migration_status_type_id" ASC;
-- → 4 rows
SELECT "migration_event_type_id", "code"
FROM "_pgdorm"."migration_event_type"
ORDER BY "migration_event_type_id" ASC;
-- → 7 rows
SELECT "hazard_level_type_id", "code"
FROM "_pgdorm"."hazard_level_type"
ORDER BY "hazard_level_type_id" ASC;
-- → 4 rows
SELECT "lock_mode_type_id", "code"
FROM "_pgdorm"."lock_mode_type"
ORDER BY "lock_mode_type_id" ASC;
-- → 5 rows

-- ── round trip 17 ──
COMMIT;

-- ── round trip 18 ──
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6;

-- ── round trip 19 ──
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "name", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail";
-- → 1 row

-- ── round trip 20 ──
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected

-- ── round trip 21 · 4 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, true);
-- → 1 row
SELECT set_config($1, $2, true);
-- → 1 row
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row

-- ── round trip 22 ──
CREATE TABLE IF NOT EXISTS "region" ("region_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "code" CHARACTER VARYING(8) NOT NULL, "name" TEXT NOT NULL, "parent_region_id" BIGINT, CONSTRAINT "pk_rjsydubt" PRIMARY KEY ("region_id"), CONSTRAINT "uq_mkyshoqo" UNIQUE ("code"), CONSTRAINT "fk_czwvplpn" FOREIGN KEY ("parent_region_id") REFERENCES "region" ("region_id") ON DELETE SET NULL);

-- ── round trip 23 ──
CREATE INDEX IF NOT EXISTS "ix_knrqdjrl" ON "region" ("parent_region_id") WHERE parent_region_id IS NOT NULL;

-- ── round trip 24 ──
CREATE TABLE IF NOT EXISTS "room_category_type" ("room_category_type_id" INTEGER NOT NULL, "code" TEXT NOT NULL, CONSTRAINT "pk_isqnmxfy" PRIMARY KEY ("room_category_type_id"), CONSTRAINT "uq_wzwrddnw" UNIQUE ("code"));

-- … 297 more statements in examples/__wire__/mig_online_ddl_and_hazards.sql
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
> Call `pgm.plan_migration(pool, (V2Online.Suitcase,), online=False)` and compare `len(plan.steps)` and `step.transactional` — notice how `online=False` collapses `CONCURRENTLY` and `NOT VALID` back into single-transaction DDL (useful for empty greenfield databases or fast unit fixtures).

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
| [← Chapter 1 · Opening the Blueprints](01_blueprints_and_sync.md) | [Act II · Planned Renovations →](act2/index.md) |
<!-- /dorm:nav -->
