# Chapter 8 — Buying the Building Next Door

<!-- dorm:hero -->
**Act III · Chapter 8** · 🕛 Year 2 · Autumn · 17:30 · ⏱ 9 min read · 🥜🥜🥜🥜◌

`audit_schema()` · `scaffold_from_db()` · `AdoptionMap` · `plan_adoption()` · `split_plan_phases()`

▶ Run it yourself: [`examples/195_mig_adopting_legacy_schemas.py`](../../examples/195_mig_adopting_legacy_schemas.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=launch -->
> *Year 2 · Autumn, 17:30. Management just signed the deed for the legacy hostel next door. Its PostgreSQL database has plural table names (`bunks`, `room_kinds`), bare `id` primary keys, and an unindexed foreign key.*
>
> **📝 Management:** "MOVE IT ONTO `pgdorm` BY DINNER — WITHOUT LOSING BRAM'S TOP BUNK RESERVATION!"
>
> **🐼 Panda (smug):** Easy! Dump everything to CSV, drop the whole schema, recreate tables, and pray the foreign keys line up!
>
> **👩‍💻 Maya (happy):** Or run `audit_schema()`, scaffold an `AdoptionMap`, split the renames and `CONCURRENTLY` indexes into clean phases, and migrate in place with zero data loss!

## The mission

Greenfield databases are easy — real teams inherit production PostgreSQL schemas built years ago by hand or by another ORM. `pgdorm.migrate` includes a complete brownfield adoption engine with **two explicit modes** so you can adopt at your own pace:

1. **Audit first (`pgm.audit_schema()`)**: scan live `pg_catalog` against `pgm.ONBOARDING_RULES`, surface `TABLE_NAME_PLURAL`, `PK_NAME_MISMATCH`, `UNINDEXED_FK`, `TYPE_TABLE_CANDIDATE`, unmanaged views/triggers (`CatalogExtras`), legacy migration tables (`LEGACY_MIGRATION_TABLES`), and hard `BLOCKER`s (CLI exit code `3`),
2. **Choose your mode (`pgm.scaffold_from_db()`)**:
   - **Zero-DDL Bind (`mode=pgm.enums.ScaffoldMode.BIND`)**: bind directly to existing physical names with `strict_pk=False` and zero DDL (`plan_migration().ops == ()` on day one!),
   - **Full Assimilation (`mode=pgm.enums.ScaffoldMode.ASSIMILATE`)**: normalize tables to singular `snake_case`, `<table_name>_id` PKs, and online FK indexes so `JOIN ... USING` works everywhere,
3. **Plan & execute safely**: build/validate an `AdoptionMap` (`suggest_adoption_map`, `validate_adoption_map`), compile with `plan_adoption()`, inspect `split_plan_phases()` & `render_phased_sql()`, apply with `upgrade_schema(..., allow_breaking=True)`, and verify live `JOIN ... USING` + zero drift!

> [!WARNING]
> **🐼 The Panda's plan**
>
> Export every legacy table to CSV, rename columns by hand in a 400-line SQL script, forget to add an index on `bunk.room_kind_id`, and break every downstream reporting view.

## 1. The legacy hostel vs. the assimilated `pgdorm` models

Notice how `Legacy.RoomKinds` and `Legacy.Bunks` have plural names, bare `id` PKs, and `auto_index=False`, whereas `Assimilated.RoomKind` and `Assimilated.Bunk` obey every `pgdorm` convention so `JOIN ... USING (room_kind_id)` works automatically:

<!-- dorm:code mig_adopting_legacy_schemas#Legacy -->
```python title="examples/195_mig_adopting_legacy_schemas.py · Legacy"
class Legacy:
    # LEGACY: Tusk Inn (the acquired hostel next door) — plural names, bare `id` PKs, unindexed FK.
    class RoomKinds(pg.Table, strict_pk=False):
        id: pg.Col[int] = pg.pk(default=pg.identity())
        code: pg.Col[str] = pg.col(unique=True)
```
<!-- /dorm:code -->

<!-- dorm:code mig_adopting_legacy_schemas#LegacyBunks -->
```python title="examples/195_mig_adopting_legacy_schemas.py · LegacyBunks"
class LegacyBunks:
    class Bunks(pg.Table, strict_pk=False):
        id: pg.Col[int] = pg.pk(default=pg.identity())
        room_kind_id: pg.Col[int] = pg.fk(
            Legacy.RoomKinds.id, on_delete=pg.enums.OnDelete.RESTRICT, auto_index=False
        )
        label: pg.Col[str] = pg.col()
```
<!-- /dorm:code -->

<!-- dorm:code mig_adopting_legacy_schemas#Assimilated -->
```python title="examples/195_mig_adopting_legacy_schemas.py · Assimilated"
class Assimilated:
    class RoomKind(pg.Table):
        room_kind_id: pg.Col[int] = pg.pk(default=pg.identity())
        code: pg.Col[str] = pg.col(unique=True)
```
<!-- /dorm:code -->

<!-- dorm:code mig_adopting_legacy_schemas#AssimilatedBunk -->
```python title="examples/195_mig_adopting_legacy_schemas.py · AssimilatedBunk"
class AssimilatedBunk:
    class Bunk(pg.Table):
        bunk_id: pg.Col[int] = pg.pk(default=pg.identity())
        room_kind_id: pg.Col[int] = pg.fk(
            Assimilated.RoomKind.room_kind_id, on_delete=pg.enums.OnDelete.RESTRICT
        )
        label: pg.Col[str] = pg.col()
```
<!-- /dorm:code -->

## 2. Auditing & comparing `--mode bind` vs `--mode assimilate`

<!-- dorm:code mig_adopting_legacy_schemas#audit_and_compare_scaffold_modes -->
```python title="examples/195_mig_adopting_legacy_schemas.py · audit_and_compare_scaffold_modes" hl_lines="19 21 30"
async def audit_and_compare_scaffold_modes(pool: pg.Pool) -> None:
    # 1. Seed the acquired hostel's legacy schema with live rows.
    await pool.create_all(Legacy.RoomKinds, LegacyBunks.Bunks)
    kind = await pool.one(
        pg.insert(Legacy.RoomKinds)
        .values(Legacy.RoomKinds(code="top_bunk"))
        .returning(Legacy.RoomKinds)
    )
    await pool.execute(
        pg.insert(LegacyBunks.Bunks).values(
            LegacyBunks.Bunks(room_kind_id=kind.id, label="Bram's Top Bunk")
        )
    )

    # 2. Audit live pg_catalog: flags plural tables, bare `id` PKs, and unindexed FKs.
    report = await pgm.audit_schema(pool)
    codes = sorted({f.code for f in report.findings})
    print(f"audit migratable={report.migratable} blockers={len(report.blockers)}")
    # => audit migratable=True blockers=0
    print(f"findings: {codes}")
    # => findings: ['PK_NAME_MISMATCH', 'TABLE_NAME_PLURAL', 'TYPE_TABLE_CANDIDATE', 'UNINDEXED_FK']

    # 3. Compare Zero-DDL Bind vs Full Assimilation scaffolding.
    bind_scaf = await pgm.scaffold_from_db(pool, mode=pgm.enums.ScaffoldMode.BIND)
    assim_scaf = await pgm.scaffold_from_db(pool, mode=pgm.enums.ScaffoldMode.ASSIMILATE)
    print(
        f"bind has strict_pk=False: {'strict_pk=False' in bind_scaf.code} | "
        f"assimilate suggests Bunk: {'class Bunk(pg.Table):' in assim_scaf.code}"
    )
    # => bind has strict_pk=False: True | assimilate suggests Bunk: True
```
<!-- /dorm:code -->

## 3. Compiling the phased `AdoptionPlan` & migrating in place

`pgm.plan_adoption()` compiles table/column renames into Phase 2 (atomic transactional DDL) and online `CREATE INDEX CONCURRENTLY` into Phase 4 (autocommit post-commit steps). When unmanaged SQL views or triggers reference renamed tables, `pgm.execute_plan_tx()` + `pgm.finalize_external()` let you wrap Phase 1 (`DROP VIEW`), Phase 2 (`execute_plan_tx`), and Phase 3 (`CREATE VIEW`) inside one atomic external transaction before running Phase 4 online steps and recording the `_pgdorm` snapshot:

<!-- dorm:code mig_adopting_legacy_schemas#plan_and_execute_adoption -->
```python title="examples/195_mig_adopting_legacy_schemas.py · plan_and_execute_adoption" hl_lines="26 47"
async def plan_and_execute_adoption(pool: pg.Pool) -> None:
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)

    live = await pgm.introspect_schema(pool, schema_name)
    desired = pgm.snapshot_from_tables(
        Assimilated.RoomKind, AssimilatedBunk.Bunk, schema=schema_name
    )
    adoption = pgm.suggest_adoption_map(live, mode=pgm.enums.ScaffoldMode.ASSIMILATE)
    pgm.validate_adoption_map(live, desired, adoption)

    ap = await pgm.plan_adoption(
        pool,
        (Assimilated.RoomKind, AssimilatedBunk.Bunk),
        adoption=adoption,
        version="0001_assimilate",
        name="assimilate_neighbor_hostel",
    )
    phases = pgm.split_plan_phases(ap.plan)
    rendered_sql = pgm.render_phased_sql(ap)
    print(
        f"adoption phases: tx={len(phases.transactional_steps)} "
        f"post_commit={len(phases.post_commit_steps)} "
        f"has_phase_header={'Phase 2' in rendered_sql}"
    )
    # => adoption phases: tx=4 post_commit=1 has_phase_header=False

    # Execute the compiled adoption migration cleanly and prove zero rows were lost!
    mig = pgm.Migration(
        version="0001_assimilate",
        name="assimilate_neighbor_hostel",
        ops=ap.plan.ops,
    )
    applied = await pgm.upgrade_schema(
        pool,
        (mig,),
        tables=(Assimilated.RoomKind, AssimilatedBunk.Bunk),
        allow_breaking=True,
    )
    row = await pool.one(
        pg.select(AssimilatedBunk.Bunk)
        .columns(AssimilatedBunk.Bunk.label, Assimilated.RoomKind.code)
        .join(Assimilated.RoomKind)
    )
    drift = await pgm.check_drift(pool, tables=(Assimilated.RoomKind, AssimilatedBunk.Bunk))
    print(f"applied={[r.version for r in applied]} joined={row} in_sync={drift.in_sync}")
    # => applied=['0001_assimilate'] joined=("Bram's Top Bunk", 'top_bunk') in_sync=True
```
<!-- /dorm:code -->

## 4. Brownfield escape hatches (`legacy_*`) & rename impact checks

Real legacy schemas often carry opaque SQL `CHECK` constraints, partial-index `WHERE` predicates, or `GENERATED` expressions that cannot be rewritten to typed `Expr[bool]` on day one. `pgdorm.migrate` isolates those behind explicit, migration-only escape hatches — `pgm.legacy_check(...)`, `pgm.legacy_where(...)`, and `pgm.legacy_generated(...)` — so you can keep zero drift while migrating incrementally.

And when a legacy framework concatenated table names (like Peewee's `ordertag` → `order_tag`), name the target in `pgm.TableMapping` and run `pgm.detect_rename_impacts()` first to surface any unmanaged views, triggers, or routines referencing the old name (see also [Pattern 6 — Renaming Concatenated Table Names](../assimilation/patterns/table-renames.md)):

<!-- dorm:code mig_adopting_legacy_schemas#LegacyTariff -->
```python title="examples/195_mig_adopting_legacy_schemas.py · LegacyTariff"
class LegacyTariff(pg.Table):
    """Brownfield escape hatches for legacy SQL predicates that predate typed Expr[bool]."""

    legacy_tariff_id: pg.Col[int] = pg.pk(default=pg.identity())
    code: pg.Col[str] = pg.col()
    cents: pg.Col[int] = pg.col()
    code_upper: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pgm.legacy_generated(cls.code_upper, "upper(code)"),)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pgm.legacy_check("cents >= 0 AND length(code) > 0"),
            pg.Index(cls.code, where=pgm.legacy_where("cents > 0")),
        )
```
<!-- /dorm:code -->

<!-- dorm:code mig_adopting_legacy_schemas#brownfield_escape_hatches_and_rename_impacts -->
```python title="examples/195_mig_adopting_legacy_schemas.py · brownfield_escape_hatches_and_rename_impacts" hl_lines="14 31"
async def brownfield_escape_hatches_and_rename_impacts(pool: pg.Pool) -> None:
    # 1. Brownfield escape hatches let you adopt existing SQL checks/partials/generated cols
    #    with zero drift until you rewrite them as typed pg.Check / pg.Index(where=...) Exprs.
    await pgm.sync_schema(
        pool,
        (Assimilated.RoomKind, AssimilatedBunk.Bunk, LegacyTariff),
        version="0002_legacy_tariff",
        name="legacy_tariff",
    )
    drift = await pgm.check_drift(
        pool, tables=(Assimilated.RoomKind, AssimilatedBunk.Bunk, LegacyTariff)
    )
    print(f"legacy_* escape hatches in_sync={drift.in_sync}")
    # => legacy_* escape hatches in_sync=True

    # 2. Before renaming a table in AdoptionMap, check downstream views/triggers/routines.
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)
    live = await pgm.introspect_schema(pool, schema_name)
    extras = await pgm.introspect_catalog_extras(pool, schema_name)
    rename_map = pgm.AdoptionMap(
        tables={
            "legacy_tariff": pgm.TableMapping(
                target="tariff",
                columns={"legacy_tariff_id": "tariff_id"},
            )
        }
    )
    warnings = pgm.detect_rename_impacts(rename_map, live, extras)
    print(f"rename impact warnings={len(warnings)}")
    # => rename impact warnings=0
```
<!-- /dorm:code -->

## What PostgreSQL actually received

<!-- dorm:wire mig_adopting_legacy_schemas -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 243 statements in 100 round trips (captured live on PostgreSQL)</summary>

```sql
-- ⚙ schema setup (create_all): 4 statements omitted · full transcript in examples/__wire__/mig_adopting_legacy_schemas.sql

-- ── round trip 1 ──
INSERT INTO "room_kinds" ("code")
VALUES ($1)
RETURNING "id", "code";
-- → 1 row

-- ── round trip 2 ──
INSERT INTO "bunks" ("room_kind_id", "label")
VALUES ($1, $2);
-- → 1 affected

-- ── round trip 3 ──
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
-- → 2 rows

-- ── round trip 4 · 7 statements pipelined ──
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
-- → 5 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1);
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
-- → 9 rows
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
-- → 1 row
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
-- → 3 rows

-- ── round trip 5 · 4 statements pipelined ──
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1
ORDER BY "pg_class"."relname" ASC;
-- → 7 rows
SELECT "pg_type"."oid", "pg_type"."typname", "pg_type"."typtype"
FROM "pg_catalog"."pg_type"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_type"."typnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_type"."typtype" = ANY($2)
ORDER BY "pg_type"."typname" ASC;
-- → 2 rows
SELECT
  "pg_proc"."oid",
  "pg_proc"."proname",
  "pg_proc"."prokind",
  "pg_proc"."prosrc"
FROM "pg_catalog"."pg_proc"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_proc"."pronamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1
ORDER BY "pg_proc"."proname" ASC;
SELECT "pg_extension"."extname"
FROM "pg_catalog"."pg_extension"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_extension"."extnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1
ORDER BY "pg_extension"."extname" ASC;

-- ── round trip 6 · 6 statements pipelined ──
SELECT "pg_inherits"."inhrelid", "parent_cls"."relname"
FROM "pg_catalog"."pg_inherits"
INNER JOIN "pg_catalog"."pg_class" AS "parent_cls" ON "pg_inherits"."inhparent" = "parent_cls"."oid"
WHERE "pg_inherits"."inhrelid" = ANY($1);
SELECT
  "trg_cls"."relname",
  "pg_trigger"."tgname",
  "pg_proc"."proname",
  pg_catalog.pg_get_triggerdef("pg_trigger"."oid")
FROM "pg_catalog"."pg_trigger"
INNER JOIN "pg_catalog"."pg_class" AS "trg_cls" ON "pg_trigger"."tgrelid" = "trg_cls"."oid"
INNER JOIN "pg_catalog"."pg_proc" ON "pg_trigger"."tgfoid" = "pg_proc"."oid"
WHERE "pg_trigger"."tgrelid" = ANY($1) AND "pg_trigger"."tgisinternal" = $2
ORDER BY "trg_cls"."relname" ASC, "pg_trigger"."tgname" ASC;
SELECT
  "conrelid",
  "conname",
  "contype",
  "confupdtype",
  "condeferrable",
  pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1)
ORDER BY "conname" ASC;
-- → 9 rows
SELECT "polrelid", "polname"
FROM "pg_catalog"."pg_policy"
WHERE "polrelid" = ANY($1)
ORDER BY "polname" ASC;
SELECT "refobjid", "refobjsubid"
FROM "pg_catalog"."pg_depend"
WHERE "refobjid" = ANY($1) AND "deptype" = $2 AND "refobjsubid" > $3;
-- → 9 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  "attndims"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3;
-- → 5 rows

-- ── round trip 7 ──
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
-- → 2 rows

-- ── round trip 8 · 7 statements pipelined ──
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
-- → 5 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1);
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
-- → 9 rows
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
-- → 1 row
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
-- → 3 rows

-- ── round trip 9 · 4 statements pipelined ──
SELECT
  "pg_class"."oid",
  "pg_class"."relname",
  "pg_class"."relkind",
  "pg_class"."relispartition"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1
ORDER BY "pg_class"."relname" ASC;
-- → 7 rows
SELECT "pg_type"."oid", "pg_type"."typname", "pg_type"."typtype"
FROM "pg_catalog"."pg_type"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_type"."typnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_type"."typtype" = ANY($2)
ORDER BY "pg_type"."typname" ASC;
-- → 2 rows
SELECT
  "pg_proc"."oid",
  "pg_proc"."proname",
  "pg_proc"."prokind",
  "pg_proc"."prosrc"
FROM "pg_catalog"."pg_proc"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_proc"."pronamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1
ORDER BY "pg_proc"."proname" ASC;
SELECT "pg_extension"."extname"
FROM "pg_catalog"."pg_extension"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_extension"."extnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1
ORDER BY "pg_extension"."extname" ASC;

-- ── round trip 10 · 6 statements pipelined ──
SELECT "pg_inherits"."inhrelid", "parent_cls"."relname"
FROM "pg_catalog"."pg_inherits"
INNER JOIN "pg_catalog"."pg_class" AS "parent_cls" ON "pg_inherits"."inhparent" = "parent_cls"."oid"
WHERE "pg_inherits"."inhrelid" = ANY($1);
SELECT
  "trg_cls"."relname",
  "pg_trigger"."tgname",
  "pg_proc"."proname",
  pg_catalog.pg_get_triggerdef("pg_trigger"."oid")
FROM "pg_catalog"."pg_trigger"
INNER JOIN "pg_catalog"."pg_class" AS "trg_cls" ON "pg_trigger"."tgrelid" = "trg_cls"."oid"
INNER JOIN "pg_catalog"."pg_proc" ON "pg_trigger"."tgfoid" = "pg_proc"."oid"
WHERE "pg_trigger"."tgrelid" = ANY($1) AND "pg_trigger"."tgisinternal" = $2
ORDER BY "trg_cls"."relname" ASC, "pg_trigger"."tgname" ASC;
SELECT
  "conrelid",
  "conname",
  "contype",
  "confupdtype",
  "condeferrable",
  pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1)
ORDER BY "conname" ASC;
-- → 9 rows
SELECT "polrelid", "polname"
FROM "pg_catalog"."pg_policy"
WHERE "polrelid" = ANY($1)
ORDER BY "polname" ASC;
SELECT "refobjid", "refobjsubid"
FROM "pg_catalog"."pg_depend"
WHERE "refobjid" = ANY($1) AND "deptype" = $2 AND "refobjsubid" > $3;
-- → 9 rows
SELECT
  "attrelid",
  "attnum",
  "attname",
  "attndims"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3;
-- → 5 rows

-- ── round trip 11 ──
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
-- → 2 rows

-- ── round trip 12 · 7 statements pipelined ──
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
-- → 5 rows
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1);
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
-- → 9 rows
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
-- → 1 row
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
-- → 3 rows

-- … 197 more statements in examples/__wire__/mig_adopting_legacy_schemas.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Audited a legacy PostgreSQL schema with `pgm.audit_schema()` (`PK_NAME_MISMATCH`, `TABLE_NAME_PLURAL`, `UNINDEXED_FK`, `TYPE_TABLE_CANDIDATE`)
> - [x] Compared Zero-DDL Bind (`mode=pgm.enums.ScaffoldMode.BIND`) vs. Full Assimilation (`mode=pgm.enums.ScaffoldMode.ASSIMILATE`) via `pgm.scaffold_from_db()`
> - [x] Planned and executed an in-place `AdoptionMap` migration (`suggest_adoption_map`, `validate_adoption_map`, `plan_adoption`, `split_plan_phases`, `render_phased_sql`)
> - [x] Preserved live rows, enabled automatic `JOIN ... USING`, and reached `check_drift().in_sync == True`

## Where to go next — The Assimilation Handbook

You've finished **The Renovations**! Ready to assimilate a real production database from Pure SQL, SQLAlchemy 2, SQLModel, Django, Tortoise, Piccolo, or Peewee — including hard patterns (`SERIAL → IDENTITY`, `_type` clashes, unmanaged views/GIN indexes, composite PKs) and real-world corpora (`pgbench`, TPC-C, Pagila, Chinook)?

Continue straight into the **[Assimilation Handbook](../assimilation/index.md)** — or look up any migration export in the **[Migrations Reference](../reference/migrations-runner.md)** and **[Assimilation Reference](../reference/migrations-assimilation.md)**.

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/migrations/test_adoption_atomicity.py`](../../tests/integration/migrations/test_adoption_atomicity.py) · [`tests/integration/migrations/test_brownfield_bind_roundtrip.py`](../../tests/integration/migrations/test_brownfield_bind_roundtrip.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 7 · The Foreman's Toolkit](07_cli_and_ci_gates.md) | [Assimilation →](../assimilation/index.md) |
<!-- /dorm:nav -->
