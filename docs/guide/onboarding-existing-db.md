# Onboarding an Existing Database

Already running a production PostgreSQL 18+ database built with SQLAlchemy, Django, Rails, Prisma, or hand-written SQL? **pgdorm** takes a deliberate **full-assimilation** approach to brownfield onboarding: instead of weakening schema hygiene with permanent legacy escape hatches, `pgdorm.migrate` audits your live catalog, scaffolds compliant Python 3.15+ models, compiles an exact-target assimilation plan (renames, surrogate PKs, missing FK indexes), and lets you coordinate unmanaged views, triggers, and routines atomically.

> [!IMPORTANT]
> **Full assimilation only.** Target models always obey `pgdorm`'s strict 1-to-1 class↔table naming (`OrderItem` → `order_item`), disjoint `pg.TypeTable` (`_type`) namespace, and `<table_name>_id` primary-key hygiene so `JOIN ... USING`, `auto_index_fk`, and zero-overhead planning work identically for greenfield and assimilated projects.

## The 4-step assimilation workflow

```bash
# 1. Inspect the live schema (read-only, no --app needed). Exit 0 = migratable, 3 = blockers.
pgdorm --dsn "$DATABASE_URL" --schema public --ignore-table django_migrations audit-schema

# 2. Scaffold compliant Python 3.15+ models + paired AdoptionMap + MigrationApp.
pgdorm --dsn "$DATABASE_URL" --schema public --ignore-table django_migrations scaffold \
  --type-table order_statuses \
  --out app/models.py

# 3. Validate the AdoptionMap and preview the exact PG 18 assimilation plan + impact warnings.
pgdorm --dsn "$DATABASE_URL" --schema public \
  --app app.models:APP adopt-plan \
  --adoption app.models:ADOPTION_MAP \
  --format sql

# 4. Execute either via pgdorm upgrade (when no unmanaged views/routines need manual edits)
#    or atomically inside an external transaction (e.g. psycopg3) + pgm.finalize_external().
```

## Compatibility & support matrix

This checklist is generated directly from `pgdorm.migrate.ONBOARDING_RULES` — the exact same rule registry executed by `pgdorm audit-schema`.

<!-- dorm:onboarding-matrix -->
### Supported out of the box

Handled natively by `pgdorm` models and `pgdorm scaffold` without schema rewrites.

| Rule code | Severity | Feature / pattern | Recommended action |
| :--- | :---: | :--- | :--- |
| `SERIAL_COLUMN` | `info` | **Legacy SERIAL / sequence `nextval(...)` default** — SMALLSERIAL/SERIAL/BIGSERIAL and custom sequences work via `pg.default_expr()`. | Preserved safely by default; set `migrate_serial_to_identity=True` to upgrade to PG 18 IDENTITY. |
| `PG_NATIVE_ENUM` | `info` | **PostgreSQL native `CREATE TYPE ... AS ENUM`** — Native PG enums work via `Annotated[str, pg.CustomType(pg_type=...)]`. | Use `pg.CustomType` directly, or migrate to an `IntEnum` `pg.TypeTable` later. |
| `CUSTOM_OR_EXTENSION_TYPE` | `info` | **Extension, domain, or custom column type** — Types like `citext`, `ltree`, `vector`, or PG domains bind via `pg.CustomType`. | Scaffold emits `Annotated[str, pg.CustomType(pg_type=...)]` for review. |
| `TIMESTAMP_WITHOUT_TZ` | `info` | **`TIMESTAMP WITHOUT TIME ZONE` column** — Supported natively via `pg.Timestamp` (plain `datetime` maps to `TIMESTAMPTZ`). | Scaffold emits `pg.Col[pg.Timestamp]` automatically. |

### Auto-migratable during assimilation

Flagged by `pgdorm audit-schema` and automatically planned by `AdoptionMap` + `plan_adoption()`.

| Rule code | Severity | Feature / pattern | Recommended action |
| :--- | :---: | :--- | :--- |
| `TABLE_NAME_NON_SNAKE` | `migration_required` | **Non-snake_case or special-character table name** — Table name uses uppercase letters, hyphens, spaces, or leading digits. | Rename table to lowercase singular snake_case via AdoptionMap. |
| `TABLE_NAME_PLURAL` | `migration_required` | **Plural table name** — Table name appears plural (`users`, `order_items`); pgdorm models are singular. | Rename table to singular snake_case via AdoptionMap. |
| `TABLE_NAME_RESERVED` | `migration_required` | **Python keyword or reserved identifier** — Table or column name collides with a Python keyword (`class`, `from`, `type`). | Rename table or column to a valid Python identifier via AdoptionMap. |
| `NON_TYPE_TABLE_ENDS_WITH_TYPE` | `migration_required` | **Regular entity table ending in `_type`** — The `_type` suffix is strictly reserved for `pg.TypeTable` enum lookup tables. | Either promote to `pg.TypeTable` or rename the entity table (e.g. `*_kind`). |
| `PK_NAME_MISMATCH` | `migration_required` | **Primary key not named `<table_name>_id`** — Permanent tables declare `<table_name>_id` so joins auto-emit `JOIN ... USING`. | Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK for natural keys. |
| `PK_COMPOSITE` | `migration_required` | **Composite primary key on permanent table** — Junction/entity tables use a surrogate `<table_name>_id` PK + `pg.Unique(...)`. | Add surrogate `<table_name>_id` PK and demote composite PK to `pg.Unique(...)`. |
| `PK_MISSING` | `migration_required` | **Table has no primary key** — Permanent tables require a `<table_name>_id` primary key. | Add `<table_name>_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY`. |
| `TYPE_TABLE_CANDIDATE` | `info` | **Lookup table candidate for `pg.TypeTable`** — Referenced table has an int/UUID PK and unique short text column. | Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote. |
| `UNINDEXED_FK` | `migration_required` | **Foreign key missing a leftmost-prefix B-tree index** — pgdorm enforces indexed FKs (`auto_index=True`) to avoid parent-delete seq scans. | Assimilation plans online `CREATE INDEX CONCURRENTLY` for uncovered FKs. |
| `UNVALIDATED_CONSTRAINT` | `migration_required` | **Unvalidated `NOT VALID` constraint** — An existing CHECK, FK, or NOT NULL constraint is marked `NOT VALID` in PG. | Assimilation schedules online `VALIDATE CONSTRAINT` under SHARE UPDATE EXCLUSIVE. |
| `INVALID_INDEX` | `migration_required` | **Invalid leftover index (`indisvalid = false`)** — Likely left behind by an interrupted `CREATE INDEX CONCURRENTLY`. | Assimilation drops the invalid index concurrently before rebuilding. |

### Preserved untouched (unmanaged)

Never altered, dropped, or versioned in `_pgdorm`; live SQL definitions are exported for review and impact warnings are raised whenever referenced tables/columns rename.

| Rule code | Severity | Feature / pattern | Recommended action |
| :--- | :---: | :--- | :--- |
| `FK_ON_UPDATE_ACTION` | `info` | **Foreign key with non-default `ON UPDATE` action** — pgdorm models `ON DELETE` actions; `ON UPDATE` clauses are not currently modeled. | Matched by signature; review if PK updates rely on `ON UPDATE CASCADE`. |
| `DEFERRABLE_CONSTRAINT` | `info` | **Deferrable constraint (`DEFERRABLE`)** — Constraint deferrability attributes are not modeled on `pg.Table`. | Existing constraint is preserved when untouched; recreate manually if altered. |
| `FUNCTION_OR_PROC_PRESENT` | `unmanaged` | **Functions and stored procedures (`pg_proc`)** — Stored routines are intentionally excluded from `pgdorm.migrate` versioning. | Preserved untouched; review any routine referencing renamed tables or columns. |
| `TRIGGER_PRESENT` | `unmanaged` | **User triggers (`pg_trigger`)** — Triggers are intentionally left unmanaged by `pgdorm.migrate`. | Preserved untouched; verify trigger function bodies after table/column renames. |
| `VIEW_PRESENT` | `unmanaged` | **Views and materialized views** — Views are left unmanaged; column renames or type changes may require recreating. | Use the external-TX bridge (`psycopg3`) to recreate impacted views atomically. |
| `UNMANAGED_INDEX_PRESENT` | `unmanaged` | **Non-B-tree (GIN/GiST/BRIN/Hash), expression, or `INCLUDE` index** — Recorded in `TableSnapshot.unmanaged_indexes` and never dropped by diffing. | Preserved automatically; verify expression predicates if columns are renamed. |
| `RLS_POLICY_PRESENT` | `unmanaged` | **Existing Row-Level Security policies** — Existing RLS policies are preserved untouched during schema diffing. | Review policy expressions if referenced columns are renamed. |
| `EXTENSION_PRESENT` | `unmanaged` | **Installed PostgreSQL extension** — Extensions are cluster/database-level objects outside table migrations. | Ensure the extension stays installed in every target environment. |
| `LEGACY_MIGRATION_TABLE` | `unmanaged` | **Third-party migration ledger table** — Detected legacy tool ledger (`alembic_version`, `django_migrations`, etc.). | Auto-added to `ignore_tables` so `pgdorm.migrate` leaves it untouched. |

### Unsupported blockers

Detected as `BLOCKER` findings (`migratable=false`, CLI exit code `3`). Resolve or isolate with `--ignore-table` before assimilating.

| Rule code | Severity | Feature / pattern | Recommended action |
| :--- | :---: | :--- | :--- |
| `PG_TABLE_INHERITANCE` | `blocker` | **PostgreSQL classical `INHERITS` table inheritance** — Classical `INHERITS` is unsupported; pgdorm uses STI/CTI or partitioning. | Flatten or convert to declarative partitioning / CTI before assimilating. |
| `FOREIGN_TABLE_PRESENT` | `blocker` | **Foreign table (`FDW` / `relkind = 'f'`)** — Foreign Data Wrapper tables cannot be migrated by `pgdorm.migrate`. | Exclude via `--ignore-table` or access via a separate `read_only=True` model. |
| `EXCLUSION_CONSTRAINT` | `blocker` | **Exclusion constraint (`EXCLUDE USING ...`)** — Arbitrary `EXCLUDE USING` constraints are not modeled (use `WITHOUT OVERLAPS`). | Replace range overlaps with PG 18 `WITHOUT OVERLAPS` or pass `--ignore-table`. |
| `COMPOSITE_COLUMN_TYPE` | `blocker` | **User-defined composite column type** — Columns using custom `CREATE TYPE ... AS (...)` row types are not supported. | Normalize into columns or `JSONB` before assimilating. |
| `MULTIDIM_ARRAY_TYPE` | `blocker` | **Multi-dimensional PostgreSQL array column** — pgdorm binary array codecs support 1-D arrays (`T[]`), not `T[][]`. | Store nested arrays as `JSONB` or normalize into a child table. |
| `RESERVED_SCHEMA_PGDORM` | `blocker` | **Reserved `_pgdorm` schema** — The `_pgdorm` schema is reserved exclusively for pgdorm's internal ledger. | Move user tables into another schema (e.g. `public` or `app`). |
<!-- /dorm:onboarding-matrix -->

## Key assimilation mechanics

### Table naming {#table-naming}

`pgdorm` derives every permanent table name in singular `snake_case` directly from its Python class name (`name="..."` overrides are forbidden). `suggest_adoption_map()` maps plural names (`users` → `user`), camelCase/hyphenated identifiers (`OrderItems` → `order_item`), and Python keyword collisions (`from` → `from_col`), while `build_adoption_ops()` emits exact `RenameTable` / `RenameColumn` operations — including 3-step temporary-name swaps for cyclic renames (`a ↔ b`) — and verifies every target with `apply_ops()` before emitting SQL.

### `TypeTable` namespace {#type-table-namespace}

Tables ending in `_type` are strictly reserved for `pg.TypeTable` enum-backed lookup tables. During onboarding:

- Regular entity tables that happen to end in `_type` (like `content_type`) are auto-renamed (e.g. `content_kind`).
- Candidate lookup tables (referenced integer/UUID PK + unique short text column) are surfaced in `report.type_table_candidates` and stay regular `pg.Table` models by default until you explicitly promote them with `--type-table <table>` or `TableMapping(as_type_table=True)`.
- `pgdorm scaffold` reads live `(pk, code)` rows from promoted lookup tables (via a zero-raw-SQL read-only query) and generates matching `IntEnum` / UUID `Enum` + `pg.TypeTable` definitions.

### Primary keys and serials {#primary-keys-and-serials}

- **Single integer/UUID PKs** (`id`) rename in place to `<table_name>_id` (and matching FKs align to `<parent>_id` so `JOIN ... USING` fires automatically).
- **Composite PKs, PK-less tables, and natural-string PKs** auto-plan a surrogate `<table_name>_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY` (`pk_strategy="add_surrogate"`) and demote the old key to `pg.Unique(...)`. Incoming FKs referencing a demoted PK are flagged in `AdoptionImpactWarning`.
- **`SMALLSERIAL` / `SERIAL` / `BIGSERIAL` and custom `nextval(...)` defaults** are preserved safely out of the box via `pg.default_expr(...)`. To upgrade an owned serial PK to PostgreSQL 18 `GENERATED BY DEFAULT AS IDENTITY`, set `migrate_serial_to_identity=True` on `TableMapping` and run `await pgm.sync_identity_from_max(pool, Account, "account_id")` afterward.

### Column types and declarative defaults {#column-types}

- Native `pg.Timestamp` binds `TIMESTAMP WITHOUT TIME ZONE` (while plain `datetime` maps to `TIMESTAMPTZ`).
- `pg.default_literal(...)` and `pg.default_expr(...)` express server-side `DEFAULT` values declaratively without raw SQL execution.
- PostgreSQL native `ENUM` types, domains, and extension types (`citext`, `vector`, `ltree`) bind cleanly via `Annotated[str, pg.CustomType(pg_type="...")]`.

### Constraints and indexes {#constraints-and-indexes}

- Missing FK indexes are auto-planned as online `CREATE INDEX CONCURRENTLY`.
- Unvalidated (`NOT VALID`) constraints are scheduled for online `VALIDATE CONSTRAINT`.
- Non-B-tree (`GIN`, `GiST`, `BRIN`, `HASH`), expression (`lower(email)`), and `INCLUDE (...)` indexes are classified as **unmanaged indexes** — `diff_snapshots()` and `plan_adoption()` never drop them.

### Unmanaged objects {#unmanaged-objects}

Functions, stored procedures, triggers, views, materialized views, extensions, RLS policies, and non-B-tree/expression/`INCLUDE` indexes are **never modified, dropped, or versioned in `_pgdorm`**. Use `--ignore-table` (or `MigrationApp(ignore_tables=...)`) to leave legacy migration tables (`alembic_version`, `django_migrations`, `flyway_schema_history`) completely untouched.

### Unsupported features {#unsupported-features}

Classic PostgreSQL table inheritance (`INHERITS`), foreign tables (FDW), non-temporal `EXCLUDE` constraints, multi-dimensional arrays (`int[][]`), and custom composite column types raise `BLOCKER` findings in `audit-schema` (exit code `3`). Refactor or isolate those tables with `--ignore-table` before running assimilation.

## Agentic migrations & atomic external transactions

AI coding agents and DBAs can inspect the full schema gap in one machine-readable JSON call:

```bash
# Machine-readable audit including live pg_get_viewdef / pg_get_triggerdef / pg_get_functiondef
pgdorm --dsn "$DATABASE_URL" --schema public --json audit-schema
```

When an assimilation renames tables or columns referenced by unmanaged views, materialized views, triggers, or PL/pgSQL functions, `adopt-plan --format sql` outputs a reviewable **4-phase SQL blueprint**, and `pgdorm.migrate` provides a zero-raw-SQL **external transaction bridge** (`execute_plan_tx` + `finalize_external`) so you can wrap pre-DDL `DROP VIEW`, `pgdorm`'s compiled transactional DDL, and post-DDL `CREATE VIEW` in **one atomic `psycopg3` transaction**:

```python
import psycopg
import pgdorm as pg
import pgdorm.migrate as pgm
from app.models import ADOPTION_MAP, APP


async def assimilate_atomically(dsn: str) -> None:
    async with await pg.Pool.connect(dsn) as pool:
        ap = await pgm.plan_adoption(
            pool,
            APP.tables,
            adoption=ADOPTION_MAP,
            version="0001_assimilate",
            name="assimilate_v1",
        )

    # Phase 1–3: execute unmanaged view adjustments + compiled pgdorm DDL in ONE atomic TX.
    async with await psycopg.AsyncConnection.connect(dsn) as ext_conn:
        async with ext_conn.transaction():
            await ext_conn.execute("DROP VIEW v_active_accounts")
            await pgm.execute_plan_tx(ap.plan, ext_conn.execute)
            await ext_conn.execute(
                "CREATE VIEW v_active_accounts AS "
                "SELECT account_id, email FROM account WHERE active"
            )

    # Phase 4: run post-commit online steps (CREATE INDEX CONCURRENTLY, VALIDATE) + record ledger.
    async with await pg.Pool.connect(dsn) as pool:
        await pgm.finalize_external(
            pool,
            ap.plan,
            tables=APP.tables,
            ignore_tables=APP.ignore_tables,
        )
```

`pgdorm` itself never gains a raw SQL execution API — the caller's external driver owns custom view/routine SQL, while `pgdorm` verifies and records the final assimilated state in `_pgdorm`.

## Reporting an onboarding bug (schema-first TDD)

Found a PostgreSQL schema that `audit-schema`, `scaffold`, or `plan_adoption` handles poorly? You don't need to share application code — just attach a minimal `.sql` reproducer modeled on `tests/integration/migrations/onboarding/cases/`:

```sql
-- schema.sql: minimal PostgreSQL 18 DDL reproducing the issue
CREATE TABLE legacy_items (
    id BIGSERIAL PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);
```

```toml
# case.toml: expected audit + assimilation outcome
expect_migratable = true
expect_findings = ["TABLE_NAME_PLURAL", "PK_NAME_MISMATCH", "SERIAL_COLUMN"]
expect_tables = ["legacy_item"]
```

Drop a new numbered folder under `tests/integration/migrations/onboarding/cases/` and run:

```bash
uv run --no-sync pytest tests/integration/migrations/onboarding/ -v
```

Every case automatically seeds an isolated PostgreSQL 18 schema via `psql`, runs `audit_schema()`, scaffolds and executes the generated Python 3.15+ models, compiles and applies the assimilation plan, and asserts `check_drift().in_sync`.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Coming From Another ORM?](coming-from-other-orms.md) | [Cloud & Managed Postgres →](cloud-postgres.md) |
<!-- /dorm:nav -->
