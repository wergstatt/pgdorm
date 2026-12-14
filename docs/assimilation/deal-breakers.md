# Blocker Preparation Guides & Compatibility Matrix

[← Assimilation hub](index.md) · **Live test fixture:** [`cases/06_unsupported_blockers/`](../../tests/integration/migrations/onboarding/cases/06_unsupported_blockers/schema.sql)

Honesty matters most when evaluating a migration tool. Certain PostgreSQL schema constructs require a one-time preparation step before `pgdorm` can manage them cleanly — and rather than silently dropping constraints or corrupting data, **`pgdorm adopt audit` flags them up front with `BLOCKER` findings (`migratable: false`, exit code `3`)**.

Every `BLOCKER` has a concrete path forward: either **prepare the table in PostgreSQL** using one of the copy-pasteable recipes below, or **isolate it with `--ignore-table <name>`** so `pgdorm` assimilates the rest of your database immediately while leaving that table untouched.

## Live blocker example (`06_unsupported_blockers`)

Below is a live PostgreSQL schema combining classical `INHERITS` table inheritance (a `BLOCKER`) alongside a non-temporal `EXCLUDE USING gist` constraint (which is **not** a blocker — `pgdorm` preserves arbitrary exclusion constraints untouched as `UNMANAGED`):

<!-- dorm:assimilation-case cases/06_unsupported_blockers source -->
<details class="contender" data-label="PostgreSQL DDL (schema.sql)" markdown="1">
<summary>PostgreSQL DDL (schema.sql)</summary>

```sql title="tests/integration/migrations/onboarding/cases/06_unsupported_blockers/schema.sql"
CREATE TABLE base_item (
    id BIGINT PRIMARY KEY,
    label TEXT NOT NULL
);

CREATE TABLE child_item (
    extra TEXT
) INHERITS (base_item);

CREATE TABLE bookings (
    id BIGINT PRIMARY KEY,
    room_no INTEGER NOT NULL,
    span DATERANGE NOT NULL,
    EXCLUDE USING gist (room_no WITH =, span WITH &&)
);
```

</details>
<!-- /dorm:assimilation-case -->

<!-- dorm:assimilation-case cases/06_unsupported_blockers audit -->
<div class="dorm-audit">
<div class="dorm-audit__head">
<div><span class="dorm-pill dorm-pill--danger">blocked · exit 3</span></div>
<div class="dorm-audit__summary"><span class="dorm-pill dorm-pill--danger">1 blocker</span><span class="dorm-pill dorm-pill--primary">4 migration</span><span class="dorm-pill dorm-pill--warn">4 unmanaged</span></div>
</div>
<ul class="dorm-audit__list">
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--danger">BLOCKER</span><span class="dorm-audit__code">PG_TABLE_INHERITANCE</span></div><span class="dorm-audit__target">child_item</span></div><div class="dorm-audit__detail">Table &#x27;child_item&#x27; uses classical PostgreSQL INHERITS (&#x27;base_item&#x27;).</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">TABLE_NAME_PLURAL</span></div><span class="dorm-audit__target">bookings</span></div><div class="dorm-audit__detail">Table &#x27;bookings&#x27; appears plural; assimilate to singular snake_case.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">base_item · id</span></div><div class="dorm-audit__detail">Table &#x27;base_item&#x27; PK is &#x27;id&#x27; instead of &#x27;base_item_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_NAME_MISMATCH</span></div><span class="dorm-audit__target">bookings · id</span></div><div class="dorm-audit__detail">Table &#x27;bookings&#x27; PK is &#x27;id&#x27; instead of &#x27;bookings_id&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--primary">MIGRATION</span><span class="dorm-audit__code">PK_MISSING</span></div><span class="dorm-audit__target">child_item</span></div><div class="dorm-audit__detail">Table &#x27;child_item&#x27; has no primary key.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">btree_gist</span></div><div class="dorm-audit__detail">Extension &#x27;btree_gist&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">pg_stat_statements</span></div><div class="dorm-audit__detail">Extension &#x27;pg_stat_statements&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXTENSION_PRESENT</span></div><span class="dorm-audit__target">pg_trgm</span></div><div class="dorm-audit__detail">Extension &#x27;pg_trgm&#x27; is installed in schema &#x27;public&#x27;.</div></li>
<li class="dorm-audit__item"><div class="dorm-audit__meta"><div class="dorm-audit__rule-line"><span class="dorm-pill dorm-pill--warn">UNMANAGED</span><span class="dorm-audit__code">EXCLUSION_CONSTRAINT</span></div><span class="dorm-audit__target">bookings · bookings_room_no_span_excl</span></div><div class="dorm-audit__detail">Exclusion constraint &#x27;bookings_room_no_span_excl&#x27; on &#x27;bookings&#x27;: EXCLUDE USING gist (room_no WITH =, span WITH &amp;&amp;)</div></li>
</ul>
</div>

<details class="wire" markdown="1">
<summary>Inspect raw machine-readable audit JSON (tests/integration/migrations/onboarding/cases/06_unsupported_blockers/__captured__/audit.json)</summary>

```json
{
  "counts": {
    "blocker": 1,
    "info": 0,
    "migration_required": 4,
    "unmanaged": 4
  },
  "findings": [
    {
      "auto_fixable": false,
      "category": "unsupported",
      "code": "PG_TABLE_INHERITANCE",
      "doc_anchor": "unsupported-blockers",
      "message": "Table 'child_item' uses classical PostgreSQL INHERITS ('base_item').",
      "object_kind": "table",
      "object_name": "child_item",
      "severity": "blocker",
      "suggestion": "Flatten or convert to declarative partitioning / CTI before assimilating.",
      "table": "child_item"
    },
    {
      "auto_fixable": true,
      "category": "naming",
      "code": "TABLE_NAME_PLURAL",
      "doc_anchor": "table-naming",
      "message": "Table 'bookings' appears plural; assimilate to singular snake_case.",
      "object_kind": "table",
      "object_name": "bookings",
      "severity": "migration_required",
      "suggestion": "Rename table to singular snake_case via AdoptionMap.",
      "table": "bookings"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'base_item' PK is 'id' instead of 'base_item_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "base_item"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'bookings' PK is 'id' instead of 'bookings_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK.",
      "table": "bookings"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_MISSING",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'child_item' has no primary key.",
      "object_kind": "primary_key",
      "object_name": "child_item",
      "severity": "migration_required",
      "suggestion": "Add `<table_name>_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY`.",
      "table": "child_item"
    },
    {
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "EXTENSION_PRESENT",
      "doc_anchor": "unmanaged-objects",
      "message": "Extension 'btree_gist' is installed in schema 'public'.",
      "object_kind": "extension",
      "object_name": "btree_gist",
      "severity": "unmanaged",
      "suggestion": "pgdorm creates the extensions its models need (btree_gist) in `public`.",
      "table": null
    },
    {
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "EXTENSION_PRESENT",
      "doc_anchor": "unmanaged-objects",
      "message": "Extension 'pg_stat_statements' is installed in schema 'public'.",
      "object_kind": "extension",
      "object_name": "pg_stat_statements",
      "severity": "unmanaged",
      "suggestion": "pgdorm creates the extensions its models need (btree_gist) in `public`.",
      "table": null
    },
    {
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "EXTENSION_PRESENT",
      "doc_anchor": "unmanaged-objects",
      "message": "Extension 'pg_trgm' is installed in schema 'public'.",
      "object_kind": "extension",
      "object_name": "pg_trgm",
      "severity": "unmanaged",
      "suggestion": "pgdorm creates the extensions its models need (btree_gist) in `public`.",
      "table": null
    },
    {
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "EXCLUSION_CONSTRAINT",
      "doc_anchor": "unmanaged-objects",
      "message": "Exclusion constraint 'bookings_room_no_span_excl' on 'bookings': EXCLUDE USING gist (room_no WITH =, span WITH &&)",
      "object_kind": "constraint",
      "object_name": "bookings_room_no_span_excl",
      "severity": "unmanaged",
      "suggestion": "Preserved automatically; replace overlaps with `WITHOUT OVERLAPS` if desired.",
      "table": "bookings"
    }
  ],
  "ignored_tables": [],
  "migratable": false,
  "schema": "public",
  "table_count": 3,
  "tables": [
    "base_item",
    "bookings",
    "child_item"
  ],
  "type_table_candidates": [],
  "unmanaged_objects": {
    "extensions": [
      "btree_gist",
      "pg_stat_statements",
      "pg_trgm"
    ],
    "indexes": [],
    "rls_policies": [],
    "routines": [],
    "triggers": [],
    "views": []
  },
  "workflow_steps": [
    {
      "detail": "Address every [BLOCKER] finding (or exclude unsupported tables via --ignore-table).",
      "order": 1,
      "phase": "pre_ddl",
      "summary": "Resolve unsupported schema blockers"
    },
    {
      "detail": "Run `pgdorm adopt scaffold` and `pgdorm adopt plan` (use `execute_plan_tx` inside a psycopg3 transaction when recreating views/functions atomically).",
      "order": 2,
      "phase": "ddl",
      "summary": "Scaffold models, review AdoptionMap, and execute transactional DDL"
    },
    {
      "detail": "Run `finalize_external()` or `pgdorm migration upgrade`, then verify `pgdorm drift`.",
      "order": 3,
      "phase": "post_commit",
      "summary": "Run CONCURRENTLY indexes, VALIDATE constraints, and record ledger"
    }
  ]
}
```

</details>
<!-- /dorm:assimilation-case -->

---

## Pre-Assimilation Preparation Recipes

Use the copy-pasteable PostgreSQL recipes below to prepare an existing database before running `pgdorm adopt scaffold` (or `pgdorm adopt plan`). Every recipe can be applied incrementally in a staging branch and verified immediately by re-running `pgdorm adopt audit`.

### 1. Classical table inheritance (`PG_TABLE_INHERITANCE`)

PostgreSQL's legacy `INHERITS (...)` does not enforce cross-child primary keys or foreign keys. Convert inherited tables to either **Class-Table Inheritance (CTI)** (shared primary key + FK to parent) or **declarative partitioning** (`PARTITION BY RANGE / LIST`):

```sql
-- Option A: Convert `child_item INHERITS (base_item)` to Class-Table Inheritance (CTI)
BEGIN;

CREATE TABLE child_item_cti (
    base_item_id BIGINT PRIMARY KEY REFERENCES base_item (base_item_id) ON DELETE CASCADE,
    extra TEXT
);

-- Copy child rows into base_item (if not already present) and the CTI subtype table
INSERT INTO base_item (base_item_id, label)
SELECT id, label FROM ONLY child_item
ON CONFLICT (base_item_id) DO NOTHING;

INSERT INTO child_item_cti (base_item_id, extra)
SELECT id, extra FROM ONLY child_item;

DROP TABLE child_item;
ALTER TABLE child_item_cti RENAME TO child_item;

COMMIT;
```

```sql
-- Option B: Convert time-sharded `INHERITS` tables into declarative partitioning
CREATE TABLE event_partitioned (
    event_id BIGINT GENERATED BY DEFAULT AS IDENTITY,
    occurred_on DATE NOT NULL,
    payload JSONB NOT NULL,
    PRIMARY KEY (event_id, occurred_on)
) PARTITION BY RANGE (occurred_on);

CREATE TABLE event_2026_01 PARTITION OF event_partitioned
    FOR VALUES FROM ('2026-01-01') TO ('2026-02-01');
```

### 2. Foreign Data Wrapper tables (`FOREIGN_TABLE_PRESENT`)

Foreign tables (`relkind = 'f'`) live on a remote server and cannot receive local DDL migrations. Keep them outside `pgdorm.migrate` and query them via a dedicated schema or `--ignore-table`:

```bash
# Exclude the foreign table from migration management while assimilating all local tables
pgdorm adopt audit --dsn "$DATABASE_URL" --ignore-table legacy_fdw_orders
pgdorm adopt plan  --dsn "$DATABASE_URL" --ignore-table legacy_fdw_orders
```

```sql
-- Or move foreign tables into a dedicated unmanaged schema outside MigrationApp.schemas
CREATE SCHEMA IF NOT EXISTS fdw_external;
ALTER FOREIGN TABLE public.legacy_fdw_orders SET SCHEMA fdw_external;
```

### 3. User-defined composite column types (`COMPOSITE_COLUMN_TYPE`)

Columns typed as custom `CREATE TYPE ... AS (...)` row types should be converted to `JSONB` (mapped to `pg.Jsonb[MyPydanticModel]`) or flattened into normalized scalar columns:

```sql
-- Convert a composite `address_t` column into typed JSONB without losing data
BEGIN;

ALTER TABLE customer ADD COLUMN address_json JSONB;
UPDATE customer SET address_json = to_jsonb(address) WHERE address IS NOT NULL;
ALTER TABLE customer ALTER COLUMN address_json SET NOT NULL;
ALTER TABLE customer DROP COLUMN address;
ALTER TABLE customer RENAME COLUMN address_json TO address;

COMMIT;
```

### 4. Tables in the reserved `_pgdorm` schema (`RESERVED_SCHEMA_PGDORM`)

`_pgdorm` is reserved exclusively for `pgdorm`'s internal migration ledger. Move any user tables out of `_pgdorm` into an application schema first:

```sql
CREATE SCHEMA IF NOT EXISTS app;
ALTER TABLE _pgdorm.my_table SET SCHEMA app;
```

### 5. Non-`snake_case` names & builtin collisions (`TABLE_NAME_NON_SNAKE`, `TABLE_NAME_BUILTIN_COLLISION`)

`pgdorm` derives every physical table name 1-to-1 from its Python class name (`OrderItem` → `order_item`). Both rules are auto-fixable via `AdoptionMap`, or you can rename directly in PostgreSQL before scaffolding:

```sql
-- Rename mixed-case or builtin-colliding tables (e.g. "UserAccounts", "type", "object")
ALTER TABLE public."UserAccounts" RENAME TO user_account;
ALTER TABLE public."object"       RENAME TO object_record;
```

### 6. Cross-schema foreign keys (`CROSS_SCHEMA_FK_OUTWARD`, `CROSS_SCHEMA_FK_INWARD`)

`MigrationApp.schemas` defines a closed-world boundary so every foreign key target is versioned together. Either include the partner schema in `MigrationApp(schemas=("public", "billing"), tables=ALL_TABLES)` so both schemas are managed together, or decouple the cross-boundary FK in PostgreSQL:

```sql
-- Option B: decouple an FK pointing into an external unmanaged schema
ALTER TABLE public.invoice DROP CONSTRAINT fk_invoice_external_account;
```

### 7. Common pre-assimilation table prep (composite PKs, missing PKs, unlogged tables & exclusions)

These patterns are either **auto-migrated** by `AdoptionMap` or **preserved untouched** as `UNMANAGED`, but teams migrating large production tables often prefer to prepare them online beforehand:

- **Composite non-temporal PK (`PK_COMPOSITE`) or missing own PK (`PK_MISSING`):** Add a surrogate `<table_name>_id` identity primary key and keep the natural/composite uniqueness constraint:

```sql
-- Add surrogate PK and demote existing composite PK to a UNIQUE constraint
BEGIN;

ALTER TABLE booking_tag DROP CONSTRAINT booking_tag_pkey;
ALTER TABLE booking_tag
    ADD COLUMN booking_tag_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY;
ALTER TABLE booking_tag
    ADD CONSTRAINT uq_booking_tag_pair UNIQUE (booking_id, tag_id);

COMMIT;
```

- **Exclusion constraints (`EXCLUSION_CONSTRAINT` — preserved, not a blocker):** `pgdorm` preserves existing `EXCLUDE USING ...` constraints untouched during schema diffing. If the constraint guards non-overlapping time ranges and you want native temporal PK/FK support, upgrade it to `WITHOUT OVERLAPS`:

```sql
-- Optional upgrade from EXCLUDE USING gist to a Temporal PRIMARY KEY
BEGIN;

ALTER TABLE room_assignment DROP CONSTRAINT bookings_room_no_span_excl;
ALTER TABLE room_assignment DROP CONSTRAINT room_assignment_pkey;
ALTER TABLE room_assignment
    ADD CONSTRAINT pk_room_assignment PRIMARY KEY (room_id, stay WITHOUT OVERLAPS);

COMMIT;
```

- **Unlogged / non-heap tables:** Convert durable `UNLOGGED` tables to crash-safe logged heap tables before assimilating, or isolate ephemeral caches with `--ignore-table`:

```sql
-- Make an UNLOGGED table WAL-logged before bringing it under pgdorm management
ALTER TABLE session_cache SET LOGGED;
```

---

## Complete Compatibility & Support Matrix

This matrix is generated directly from `pgdorm.migrate.ONBOARDING_RULES` — the exact same rule registry executed by `pgdorm adopt audit`.

<!-- dorm:onboarding-matrix -->
### Supported out of the box

Handled natively by `pgdorm` models and `pgdorm adopt scaffold` without schema rewrites.

| Rule code | Severity | Feature / pattern | Recommended action |
| :--- | :---: | :--- | :--- |
| `SERIAL_COLUMN` | `info` | **Legacy SERIAL / sequence `nextval(...)` default** — SERIAL PKs auto-upgrade to `pg.identity()`. | Assimilate upgrades SERIAL PKs to IDENTITY without rewriting the table. |
| `CUSTOM_OR_EXTENSION_TYPE` | `info` | **Extension, domain, or custom column type** — Types like `citext`, `ltree`, `vector`, or PG domains bind via `pg.CustomType`. | Scaffold emits `Annotated[str, pg.CustomType(pg_type=...)]` for review. |
| `TIMESTAMP_WITHOUT_TZ` | `info` | **`TIMESTAMP WITHOUT TIME ZONE` column** — Supported natively via `pg.Timestamp` (plain `datetime` maps to `TIMESTAMPTZ`). | Scaffold emits `pg.Col[pg.Timestamp]` automatically. |
| `MULTIDIM_ARRAY_TYPE` | `info` | **Multi-dimensional PostgreSQL array column** — Rectangular N-D arrays map to nested `list[...]` with an `array_ndims` CHECK. | Scaffold emits nested `list[...]` automatically. |

### Auto-migratable during assimilation

Flagged by `pgdorm adopt audit` and automatically planned by `AdoptionMap` + `plan_adoption()`.

| Rule code | Severity | Feature / pattern | Recommended action |
| :--- | :---: | :--- | :--- |
| `TABLE_NAME_NON_SNAKE` | `blocker` | **Non-snake_case or mixed-case table name** — Table name is not lowercase singular snake_case. | Assimilate via AdoptionMap so it is renamed, or exclude via `ignore_tables`. |
| `TABLE_NAME_BUILTIN_COLLISION` | `blocker` | **Table class name collides with a Python builtin** — PascalCase model name shadows a Python builtin (e.g. `ImportError`). | Assimilate to `<name>_record` via AdoptionMap, or exclude via `ignore_tables`. |
| `TABLE_NAME_PLURAL` | `migration_required` | **Plural table name** — Table name appears plural (`users`, `order_items`); pgdorm models are singular. | Rename table to singular snake_case via AdoptionMap. |
| `TABLE_NAME_RESERVED` | `migration_required` | **Python keyword or reserved identifier** — Table or column name collides with a Python keyword (`class`, `from`, `type`). | Rename table or column to a valid Python identifier via AdoptionMap. |
| `NON_TYPE_TABLE_ENDS_WITH_TYPE` | `migration_required` | **Regular entity table ending in `_type`** — The `_type` suffix is strictly reserved for `pg.TypeTable` enum lookup tables. | Either promote to `pg.TypeTable` or rename the entity table (e.g. `*_kind`). |
| `PK_NAME_MISMATCH` | `migration_required` | **Primary key not named `<table_name>_id`** — Permanent tables declare `<table_name>_id` so joins auto-emit `JOIN ... USING`. | Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK. |
| `PK_COMPOSITE` | `migration_required` | **Composite primary key on permanent table** — Junction/entity tables use a surrogate `<table_name>_id` PK + `pg.Unique(...)`. | Add surrogate `<table_name>_id` PK and demote composite PK to `pg.Unique(...)`. |
| `PK_MISSING` | `migration_required` | **Table has no primary key** — Permanent tables require a `<table_name>_id` primary key. | Add `<table_name>_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY`. |
| `TYPE_TABLE_CANDIDATE` | `info` | **Lookup table candidate for `pg.TypeTable`** — Referenced table has an int/UUID PK and unique short text column. | Review candidate; pass `--type-table <table>` or `as_type_table=True` to promote. |
| `PG_NATIVE_ENUM` | `info` | **PostgreSQL native `CREATE TYPE ... AS ENUM`** — Native PG enums map to `pg.CustomType` columns (no `CREATE TYPE` DDL). | Use `mode='assimilate'` to migrate PG enums into seeded `IntEnum` `pg.TypeTable`s. |
| `UNINDEXED_FK` | `info` | **Foreign key missing a leftmost-prefix B-tree index** — pgdorm enforces indexed FKs (`auto_index=True`) to avoid parent-delete seq scans. | Assimilation plans online `CREATE INDEX CONCURRENTLY` for uncovered FKs. |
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
| `EXTENSION_PRESENT` | `unmanaged` | **Installed PostgreSQL extension** — Extension installed inside the app schema; DROP SCHEMA ... CASCADE removes it. | pgdorm creates the extensions its models need (btree_gist) in `public`. |
| `LEGACY_MIGRATION_TABLE` | `unmanaged` | **Third-party migration ledger table** — Detected legacy tool ledger (`alembic_version`, `django_migrations`, etc.). | Auto-added to `ignore_tables` so `pgdorm.migrate` leaves it untouched. |
| `EXCLUSION_CONSTRAINT` | `unmanaged` | **Exclusion constraint (`EXCLUDE USING ...`)** — Arbitrary `EXCLUDE USING` constraints are preserved untouched during diffing. | Preserved automatically; replace overlaps with `WITHOUT OVERLAPS` if desired. |

### Unsupported blockers

Detected as `BLOCKER` findings (`migratable=false`, CLI exit code `3`). Resolve or isolate with `--ignore-table` before assimilating.

| Rule code | Severity | Feature / pattern | Recommended action |
| :--- | :---: | :--- | :--- |
| `PG_TABLE_INHERITANCE` | `blocker` | **PostgreSQL classical `INHERITS` table inheritance** — Classical `INHERITS` is unsupported; pgdorm uses STI/CTI or partitioning. | Flatten or convert to declarative partitioning / CTI before assimilating. |
| `FOREIGN_TABLE_PRESENT` | `blocker` | **Foreign table (`FDW` / `relkind = 'f'`)** — Foreign Data Wrapper tables cannot be migrated by `pgdorm.migrate`. | Exclude via `--ignore-table` or access via a separate `read_only=True` model. |
| `COMPOSITE_COLUMN_TYPE` | `blocker` | **User-defined composite column type** — Columns using custom `CREATE TYPE ... AS (...)` row types are not supported. | Normalize into columns or `JSONB` before assimilating. |
| `RESERVED_SCHEMA_PGDORM` | `blocker` | **Reserved `_pgdorm` schema** — The `_pgdorm` schema is reserved exclusively for pgdorm's internal ledger. | Move user tables into another schema (e.g. `public` or `app`). |
<!-- /dorm:onboarding-matrix -->

---

## Reporting an assimilation bug (schema-first TDD)

Hit a PostgreSQL schema that `pgdorm adopt audit`, `pgdorm adopt scaffold`, or `plan_adoption` handles poorly? You don't need to share application code — attach a minimal `.sql` reproducer modeled on `tests/integration/migrations/onboarding/cases/`:

```sql
-- schema.sql: minimal PostgreSQL DDL reproducing the issue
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
uv run --no-sync pytest tests/integration/migrations/onboarding/ --update-onboarding -v
```

Every case automatically seeds an isolated PostgreSQL schema via `psql`, runs `audit_schema()`, scaffolds and executes the generated Python models, compiles and applies the assimilation plan, and asserts `check_drift().in_sync`.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Porting Existing Apps](../guide/porting-existing-apps.md) | [Coming From Another ORM? →](../guide/coming-from-other-orms.md) |
<!-- /dorm:nav -->
