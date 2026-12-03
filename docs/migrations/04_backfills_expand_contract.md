# Chapter 4 — Moving Elephants Mid-Renovation

<!-- dorm:hero -->
**Act II · Chapter 4** · 🕛 Year 2 · Summer · 11:30 · ⏱ 10 min read · 🥜🥜🥜◌◌

`RunPython` · `add_column() / set_not_null()` · `Expand-Contract` · `apply_ddl()` · `apply_ops()`

▶ Run it yourself: [`examples/217_mig_backfills_expand_contract.py`](../../examples/217_mig_backfills_expand_contract.py)
<!-- /dorm:hero -->

<!-- dorm:comic scene=closet -->
> *Year 2 · Summer, 11:30. Pip and Bram are sorting room cards in the linen closet when Management drops off a breaking data redesign.*
>
> **📝 Management:** "SPLIT `full_name` INTO `given_name` AND `family_name` — MAKE BOTH `NOT NULL` — AND KEEP OLD APP SERVERS WORKING DURING THE ROLLOUT!"
>
> **🐼 Panda (smug):** Easy! Drop `full_name`, add `given_name NOT NULL`, and apologize to everyone who tries to check in during the deploy!
>
> **👩‍💻 Maya (happy):** No way — we run **Expand → Backfill → Enforce → Contract** with `RunPython` using 100% typed `pgdorm` queries!

## The mission

Zero-downtime data restructures cannot happen in one giant `ALTER TABLE`. Instead, production PostgreSQL teams ship four small, backward-compatible stages — and `pgdorm.migrate` expresses every single stage with typed Python ops and zero raw SQL:

1. **Expand (`0002_expand`)**: add nullable `given_name` and `family_name` with `pgm.add_column()`,
2. **Backfill (`0003_backfill`)**: split existing rows inside `pgm.RunPython` using typed `pg.select` / `pg.update` (idempotent via `WHERE given_name IS NULL`),
3. **Enforce (`0004_enforce`)**: lock down `pgm.set_not_null()` (`NOT VALID` + `VALIDATE`), `pgm.add_check()`, `pgm.create_index()` (`CONCURRENTLY`), and `pgm.analyze_table()`,
4. **Contract (`0005_contract`)**: drop `full_name` with `pgm.drop_column(..., allow_destructive=True)` once every app instance reads the new columns,
5. **Test in 0 ms**: replay ops purely in memory with `pgm.apply_ops()` (no database required!) and run targeted untracked ops like `ANALYZE` with `pgm.apply_ddl()`.

> [!WARNING]
> **🐼 The Panda's plan**
>
> Add a `NOT NULL` column with a dummy default, drop the old column in the same deploy, and crash every running app pod still reading `full_name` during rolling restarts.

## 1. Three schema milestones (`V1` → `V2Expanded` → `V3Final`)

<!-- dorm:schema Guest -->
```python title="examples/schema.py · Guest"
class Guest(pg.Table):
    guest_id: Col[int] = pg.pk(default=pg.identity())
    public_id: Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
    email: Col[Email] = pg.col(unique=True)
    first_name: Col[str]
    last_name: Col[str]
    full_name: Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
    species: Col[Species] = pg.fk(SpeciesType, default=Species.SAVANNA)
    phone: Col[str | None] = pg.col(default=None)
    country: Col[Country | None] = pg.col(default=None)
    birth_date: Col[date | None] = pg.col(default=None)
    loyalty_tier: Col[LoyaltyTier] = pg.fk(LoyaltyTierType, default=LoyaltyTier.CALF)
    peanut_points: Col[int] = pg.col(default=0)
    preferences: Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
    marketing_opt_in: Col[bool] = pg.col(default=False)
    created_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.last_name, cls.guest_id),)
```
<!-- /dorm:schema -->

<!-- dorm:code mig_backfills_expand_contract#V2Expanded -->
```python title="examples/217_mig_backfills_expand_contract.py · V2Expanded"
class V2Expanded:
    class Guest(pg.Table):
        guest_id: pg.Col[int] = pg.pk(default=pg.identity())
        public_id: pg.Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
        email: pg.Col[Email] = pg.col(unique=True)
        first_name: pg.Col[str]
        last_name: pg.Col[str]
        full_name: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
        species: pg.Col[Species] = pg.fk(SpeciesType, default=Species.SAVANNA)
        phone: pg.Col[str | None] = pg.col(default=None)
        phone_e164: pg.Col[str | None] = pg.col(default=None)
        country: pg.Col[Country | None] = pg.col(default=None)
        birth_date: pg.Col[date | None] = pg.col(default=None)
        loyalty_tier: pg.Col[LoyaltyTier] = pg.fk(LoyaltyTierType, default=LoyaltyTier.CALF)
        peanut_points: pg.Col[int] = pg.col(default=0)
        preferences: pg.Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
        marketing_opt_in: pg.Col[bool] = pg.col(default=False)
        created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Index(cls.last_name, cls.guest_id),)
```
<!-- /dorm:code -->

<!-- dorm:code mig_backfills_expand_contract#V3Final -->
```python title="examples/217_mig_backfills_expand_contract.py · V3Final"
class V3Final:
    class Guest(pg.Table):
        guest_id: pg.Col[int] = pg.pk(default=pg.identity())
        public_id: pg.Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
        email: pg.Col[Email] = pg.col(unique=True)
        first_name: pg.Col[str]
        last_name: pg.Col[str]
        full_name: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
        species: pg.Col[Species] = pg.fk(SpeciesType, default=Species.SAVANNA)
        phone_e164: pg.Col[str] = pg.col(index=True)
        country: pg.Col[Country | None] = pg.col(default=None)
        birth_date: pg.Col[date | None] = pg.col(default=None)
        loyalty_tier: pg.Col[LoyaltyTier] = pg.fk(LoyaltyTierType, default=LoyaltyTier.CALF)
        peanut_points: pg.Col[int] = pg.col(default=0)
        preferences: pg.Col[pg.Jsonb[StayPreferences]] = pg.col(default_factory=StayPreferences)
        marketing_opt_in: pg.Col[bool] = pg.col(default=False)
        created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(cls.last_name, cls.guest_id),
                pg.Check(pg.func("length", cls.phone_e164, returns=int) > 0),
            )
```
<!-- /dorm:code -->

## 2. Zero-raw-SQL data backfills with `RunPython`

A `pgm.RunPython` step receives a live `pg.Transaction` (`tx`), so your backfill uses the exact same typed `pg.select`, `pg.update`, `pg.insert_many`, and `pg.merge` builders as the rest of your app:

<!-- dorm:code mig_backfills_expand_contract#backfill_phone_e164 -->
```python title="examples/217_mig_backfills_expand_contract.py · backfill_phone_e164"
async def backfill_phone_e164(tx: pg.Transaction) -> None:
    # 100% typed pgdorm queries inside RunPython — zero raw SQL strings, idempotent on re-run!
    pending = await tx.all(
        pg.select(V2Expanded.Guest)
        .where(V2Expanded.Guest.phone_e164.is_null())
        .order_by(V2Expanded.Guest.guest_id.asc())
    )
    for row in pending:
        raw = (row.phone or "").replace(" ", "").replace("-", "")
        normalized = raw if raw.startswith("+") else f"+{raw}"
        await tx.execute(
            pg.update(V2Expanded.Guest)
            .set(phone_e164=normalized)
            .where(V2Expanded.Guest.guest_id == row.guest_id)
        )
```
<!-- /dorm:code -->

## 3. Running all four stages, `apply_ddl()`, and `apply_ops()`

Notice how Stages 1–3 require **neither** `allow_breaking` nor `allow_destructive` — every DDL step expands cleanly into online-safe PostgreSQL statements. Only Stage 4 (`drop_column`) requires `allow_destructive=True`:

<!-- dorm:code mig_backfills_expand_contract#expand_backfill_enforce_contract -->
```python title="examples/217_mig_backfills_expand_contract.py · expand_backfill_enforce_contract" hl_lines="61 81 83 94"
async def expand_backfill_enforce_contract(pool: pg.Pool) -> None:
    # Seed V1 canonical Guest rows before starting the 4-stage rollout.
    await pgm.sync_schema(pool, V1_TABLES, title="init_guests")
    await pool.execute(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email="jumbo@savanna.org",
                    first_name="Jumbo",
                    last_name="Kalahari",
                    phone="+267 71-555-010",
                ),
                Guest(
                    email="bram@mammoth.org",
                    first_name="Bram",
                    last_name="Pleistocene",
                    phone="351 91-555-020",
                ),
                Guest(
                    email="pip@borneo.org",
                    first_name="Pip",
                    last_name="Kinabatangan",
                    phone="+60 89-555-030",
                ),
            ],
        )
    )

    # Stage 1 (Expand) + Stage 2 (Backfill) + Stage 3 (Enforce) — zero breaking/destructive ops!
    m_expand = pgm.Migration(
        version=pgm.new_migration_version(),
        title="add_phone_e164_col",
        ops=(pgm.add_column(V2Expanded.Guest.phone_e164),),
    )
    m_backfill = pgm.Migration(
        version=pgm.new_migration_version(),
        title="backfill_phone_e164",
        ops=(pgm.RunPython(name="normalize_phone_e164", fn=backfill_phone_e164),),
    )
    m_enforce = pgm.Migration(
        version=pgm.new_migration_version(),
        title="enforce_phone_e164",
        ops=(
            pgm.set_not_null(V2Expanded.Guest.phone_e164),
            pgm.add_check(
                V2Expanded.Guest,
                pg.func("length", V2Expanded.Guest.phone_e164, returns=int) > 0,
                name="guest_phone_e164_nonempty",
            ),
            pgm.create_index(
                V2Expanded.Guest,
                V2Expanded.Guest.phone_e164,
                name="idx_guest_phone_e164",
            ),
            pgm.analyze_table(V2Expanded.Guest),
        ),
    )
    applied = await pgm.upgrade_schema(pool, (m_expand, m_backfill, m_enforce))
    print(f"stages 1-3 applied: {[r.title for r in applied]}")
    # => stages 1-3 applied: ['add_phone_e164_col', 'backfill_phone_e164', 'enforce_phone_e164']

    # Stage 4 (Contract): drop legacy phone column after all app pods read phone_e164.
    m_contract = pgm.Migration(
        version=pgm.new_migration_version(),
        title="drop_legacy_phone",
        ops=(pgm.drop_column(Guest, Guest.phone),),
    )
    contracted = await pgm.upgrade_schema(
        pool,
        (m_expand, m_backfill, m_enforce, m_contract),
        tables=V3_TABLES,
        allow_destructive=True,
    )
    rows = await pool.all(
        pg.select(V3Final.Guest)
        .columns(V3Final.Guest.first_name, V3Final.Guest.phone_e164)
        .order_by(V3Final.Guest.guest_id.asc())
    )
    print(f"stage 4={[r.slug for r in contracted]}")
    # => stage 4=['<UTC_VER>_drop_legacy_phone']
    print(f"rows={rows}")
    # => rows=[('Jumbo', '+26771555010'), ('Bram', '+35191555020'), ('Pip', '+6089555030')]

    # Untracked targeted DDL helper (does not write a ledger revision) + 0-ms snapshot replay!
    await pgm.apply_ddl(pool, pgm.analyze_table(V3Final.Guest))
    replayed = pgm.apply_ops(
        pgm.snapshot_from_tables(*V1_TABLES, schema="public"),
        (*m_expand.ops, *m_enforce.ops, *m_contract.ops),
    )
    phone_cols = [c.name for c in replayed.tables["guest"].columns if "phone" in c.name]
    drift = await pgm.check_drift(pool, tables=V3_TABLES)
    print(f"replay phone cols={phone_cols} live in_sync={drift.in_sync}")
    # => replay phone cols=['phone_e164'] live in_sync=True
```
<!-- /dorm:code -->

> [!TIP]
> **🦀 Ferris' basement: 0-ms migration unit tests with `apply_ops()`**
>
> `pgm.apply_ops(snapshot, ops)` applies your `MigrationOp` sequence directly to an in-memory `SchemaSnapshot` in microseconds — letting you unit-test that your `V1` snapshot + versioned migrations converge to `V3Final` before Docker even starts!

## What PostgreSQL actually received

<!-- dorm:wire mig_backfills_expand_contract -->
<details class="wire" markdown="1">
<summary>🔭 What PostgreSQL received: 276 statements in 152 round trips (captured live on PostgreSQL)</summary>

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
  "title",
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
CREATE TEMP TABLE "_pgdorm_canon_0" ("guest_id" BIGINT GENERATED BY DEFAULT AS IDENTITY NOT NULL, "public_id" UUID NOT NULL DEFAULT uuidv7(), "email" TEXT NOT NULL, "first_name" TEXT NOT NULL, "last_name" TEXT NOT NULL, "full_name" TEXT GENERATED ALWAYS AS (first_name || ' ' || last_name) VIRTUAL NOT NULL, "species" INTEGER NOT NULL DEFAULT 1, "phone" TEXT, "country" CHARACTER VARYING(2), "birth_date" DATE, "loyalty_tier" INTEGER NOT NULL DEFAULT 1, "peanut_points" BIGINT NOT NULL DEFAULT 0, "preferences" JSONB NOT NULL, "marketing_opt_in" BOOLEAN NOT NULL DEFAULT false, "created_at" TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()) ON COMMIT DROP;

-- ── round trip 6 ──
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
-- → 1 row

-- ── round trip 7 ──
SELECT "attrelid", "attnum", "attname"
FROM "pg_catalog"."pg_attribute"
WHERE "attrelid" = ANY($1) AND "attnum" > $2 AND "attisdropped" = $3;
-- → 15 rows

-- ── round trip 8 ──
SELECT "adrelid", "adnum", pg_catalog.pg_get_expr("adbin", "adrelid")
FROM "pg_catalog"."pg_attrdef"
WHERE "adrelid" = ANY($1);
-- → 7 rows

-- ── round trip 9 ──
SELECT "conrelid", "conname", pg_catalog.pg_get_constraintdef("oid")
FROM "pg_catalog"."pg_constraint"
WHERE "conrelid" = ANY($1) AND "contype" = $2;

-- ── round trip 10 ──
SELECT "pg_class"."relname"
FROM "pg_catalog"."pg_class"
INNER JOIN "pg_catalog"."pg_namespace" ON "pg_class"."relnamespace" = "pg_namespace"."oid"
WHERE "pg_namespace"."nspname" = $1 AND "pg_class"."relname" = $2;
-- → 1 row

-- ── round trip 11 ──
SELECT
  "migration_id",
  "target_schema",
  "version",
  "parent_version",
  "title",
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

-- ── round trip 12 · 2 statements pipelined ──
BEGIN;
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row

-- ── round trip 13 ──
SELECT "oid", "nspname"
FROM "pg_catalog"."pg_namespace"
WHERE "nspname" = $1;
-- → 1 row

-- ── round trip 14 ──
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

-- ── round trip 15 · 12 statements pipelined ──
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

-- ── round trip 16 ──
COMMIT;

-- ── round trip 17 ──
UPDATE "_pgdorm"."migration"
SET
  "migration_status_id" = $1,
  "finished_at" = $2,
  "error_detail" = $3
WHERE "target_schema" = $4 AND "migration_status_id" = $5 AND "lease_expires_at" < $6;

-- ── round trip 18 ──
INSERT INTO "_pgdorm"."migration" ("target_schema", "version", "parent_version", "title", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "finished_at", "duration_ms", "error_detail")
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
RETURNING "migration_id", "target_schema", "version", "parent_version", "title", "migration_mode_id", "migration_status_id", "checksum", "ops_json", "schema_snapshot", "locked_by", "lease_expires_at", "started_at", "finished_at", "duration_ms", "error_detail";
-- → 1 row

-- ── round trip 19 ──
INSERT INTO "_pgdorm"."migration_event" ("migration_id", "migration_event_type_id", "step_index", "duration_ms", "detail")
VALUES ($1, $2, $3, $4, $5);
-- → 1 affected

-- ── round trip 20 · 4 statements pipelined ──
BEGIN;
SELECT set_config($1, $2, true);
-- → 1 row
SELECT set_config($1, $2, true);
-- → 1 row
SELECT pg_advisory_xact_lock(hashtext($1));
-- → 1 row

-- ── round trip 21 ──
CREATE TABLE IF NOT EXISTS "loyalty_tier_type" ("loyalty_tier_type_id" INTEGER NOT NULL, "code" TEXT NOT NULL, CONSTRAINT "pk_moawehkq" PRIMARY KEY ("loyalty_tier_type_id"), CONSTRAINT "uq_jharczyy" UNIQUE ("code"));

-- ── round trip 22 ──
INSERT INTO "loyalty_tier_type" ("loyalty_tier_type_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT ("loyalty_tier_type_id") DO UPDATE SET "code" = EXCLUDED."code";
-- → 4 affected

-- ── round trip 23 ──
CREATE TABLE IF NOT EXISTS "species_type" ("species_type_id" INTEGER NOT NULL, "code" TEXT NOT NULL, CONSTRAINT "pk_vjlybvfa" PRIMARY KEY ("species_type_id"), CONSTRAINT "uq_gctslywg" UNIQUE ("code"));

-- ── round trip 24 ──
INSERT INTO "species_type" ("species_type_id", "code")
VALUES ($1, $2), ($3, $4), ($5, $6), ($7, $8)
ON CONFLICT ("species_type_id") DO UPDATE SET "code" = EXCLUDED."code";
-- → 4 affected

-- … 236 more statements in examples/__wire__/mig_backfills_expand_contract.sql
```

</details>
<!-- /dorm:wire -->

> [!NOTE]
> **📋 Shift report**
>
> - [x] Executed a 4-stage **Expand → Backfill → Enforce → Contract** rollout with zero downtime
> - [x] Backfilled live production rows inside `pgm.RunPython` using 100% typed `pgdorm` queries
> - [x] Authored explicit op helpers (`add_column`, `set_not_null`, `add_check`, `create_index`, `analyze_table`, `drop_column`)
> - [x] Verified `pgm.apply_ddl()` for targeted untracked DDL and `pgm.apply_ops()` for 0-ms in-memory snapshot replay

> [!TIP]
> **🧪 Try it yourself**
>
> Run `pgm.diff_snapshots(replayed, pgm.snapshot_from_tables(V3Final.GuestCard, schema="public"))` at the end of the script — verify that your pure in-memory replay converges to zero diff against `V3Final.GuestCard`!

<!-- dorm:dives -->
**Go deeper:** [`tests/integration/migrations/test_data_preservation.py`](../../tests/integration/migrations/test_data_preservation.py) · [`tests/integration/migrations/test_versioned_and_evolution.py`](../../tests/integration/migrations/test_versioned_and_evolution.py) (live PostgreSQL test suites & snapshots)
<!-- /dorm:dives -->

> [!NOTE]
> **📝 Sticky note from Management**
>
> *"02:15 ALERT! A slow analytics query is holding a table lock, Rocco's PgBouncer is pooling Porto, and someone tripped over the power cable mid-`CONCURRENTLY` index! Make migrations survive!"*

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 3 · Signed Work Orders](03_versioned_migrations.md) | [Chapter 5 · Hard Hats, Locks & Power Cuts →](05_locks_pgbouncer_recovery.md) |
<!-- /dorm:nav -->
