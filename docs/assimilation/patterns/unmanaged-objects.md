# Pattern 3 — Views, Triggers, Functions & Specialized Indexes

[← Assimilation hub](../index.md) · **Live test fixture:** [`cases/03_unmanaged_functions_triggers_views/`](../../../tests/integration/migrations/onboarding/cases/03_unmanaged_functions_triggers_views/schema.sql)

Real PostgreSQL databases are more than tables: they hold `GIN` indexes on array/JSONB columns, expression indexes (`lower(email)`), covering `INCLUDE (...)` indexes, `PL/pgSQL` functions and stored procedures, `BEFORE INSERT` triggers, views, and materialized views.

## What this pattern demonstrates

- **Never dropped or versioned**: `pgdorm` classifies `GIN`, expression, and `INCLUDE` indexes as unmanaged indexes, and leaves functions, procedures, triggers, views, and materialized views outside `_pgdorm`.
- **Full agentic visibility**: `audit-schema --json` exports live `pg_get_viewdef`, `pg_get_triggerdef`, and `pg_get_functiondef` definitions so an agent or DBA can inspect every dependency before touching DDL.
- **Exact rename impact analysis**: `plan_adoption()` flags every view, materialized view, trigger, and routine referencing `accounts` so you can drop and recreate them inside one atomic external transaction via `execute_plan_tx()` + `finalize_external()`.

## Source DDL & seed data

<!-- dorm:assimilation-case cases/03_unmanaged_functions_triggers_views source -->
<details class="contender" data-label="PostgreSQL DDL (schema.sql)" markdown="1">
<summary>PostgreSQL DDL (schema.sql)</summary>

```sql title="tests/integration/migrations/onboarding/cases/03_unmanaged_functions_triggers_views/schema.sql"
CREATE TABLE accounts (
    id BIGSERIAL PRIMARY KEY,
    email TEXT NOT NULL,
    tags TEXT[] NOT NULL DEFAULT '{}',
    active BOOLEAN NOT NULL DEFAULT true
);

CREATE INDEX idx_accounts_tags_gin ON accounts USING gin (tags);
CREATE INDEX idx_accounts_lower_email ON accounts (lower(email));
CREATE INDEX idx_accounts_active_inc ON accounts (active) INCLUDE (email);

CREATE FUNCTION touch_account_fn() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.email := trim(NEW.email);
    RETURN NEW;
END;
$$;

CREATE PROCEDURE noop_account_proc()
LANGUAGE sql AS $$
    SELECT 1;
$$;

CREATE TRIGGER trg_accounts_touch
BEFORE INSERT OR UPDATE ON accounts
FOR EACH ROW EXECUTE FUNCTION touch_account_fn();

CREATE VIEW v_active_accounts AS
SELECT id, email FROM accounts WHERE active;

CREATE MATERIALIZED VIEW mv_account_counts AS
SELECT count(*) AS total FROM accounts;
```

</details>

<details class="contender" data-label="Live Seed Data (seed.sql)" markdown="1">
<summary>Live Seed Data (seed.sql)</summary>

```sql title="tests/integration/migrations/onboarding/cases/03_unmanaged_functions_triggers_views/seed.sql"
INSERT INTO accounts (email, tags, active) VALUES
    ('alice@example.org', ARRAY['vip', 'beta'], true),
    ('bob@example.org', ARRAY['beta'], false);
REFRESH MATERIALIZED VIEW mv_account_counts;
```

</details>
<!-- /dorm:assimilation-case -->

## Live audit

<!-- dorm:assimilation-case cases/03_unmanaged_functions_triggers_views audit -->
**Audit status:** `migratable: true` (exit `0`) · **11** finding(s)

| Rule code | Severity | Table | Target | Detail |
| :--- | :---: | :--- | :--- | :--- |
| `TABLE_NAME_PLURAL` | `migration_required` | `accounts` | `accounts` | Table 'accounts' appears plural; assimilate to singular snake_case. |
| `PK_NAME_MISMATCH` | `migration_required` | `accounts` | `id` | Table 'accounts' PK is 'id' instead of 'accounts_id'. |
| `VIEW_PRESENT` | `unmanaged` | — | `mv_account_counts` | Materialized view 'mv_account_counts' (depends on: accounts) is unmanaged by pgdorm.migrate. |
| `FUNCTION_OR_PROC_PRESENT` | `unmanaged` | — | `noop_account_proc` | Procedure 'noop_account_proc' is unmanaged by pgdorm.migrate. |
| `FUNCTION_OR_PROC_PRESENT` | `unmanaged` | — | `touch_account_fn` | Function 'touch_account_fn' is unmanaged by pgdorm.migrate. |
| `VIEW_PRESENT` | `unmanaged` | — | `v_active_accounts` | View 'v_active_accounts' (depends on: accounts) is unmanaged by pgdorm.migrate. |
| `UNMANAGED_INDEX_PRESENT` | `unmanaged` | `accounts` | `idx_accounts_active_inc` | Index 'idx_accounts_active_inc' on 'accounts' (btree, include_columns) will be preserved untouched. |
| `UNMANAGED_INDEX_PRESENT` | `unmanaged` | `accounts` | `idx_accounts_lower_email` | Index 'idx_accounts_lower_email' on 'accounts' (btree, expression_index) will be preserved untouched. |
| `UNMANAGED_INDEX_PRESENT` | `unmanaged` | `accounts` | `idx_accounts_tags_gin` | Index 'idx_accounts_tags_gin' on 'accounts' (gin, non_btree:gin) will be preserved untouched. |
| `TRIGGER_PRESENT` | `unmanaged` | `accounts` | `trg_accounts_touch` | Trigger 'trg_accounts_touch' on 'accounts' -> touch_account_fn() is unmanaged by pgdorm.migrate. |
| `SERIAL_COLUMN` | `info` | `accounts` | `id` | Column accounts.id uses owned SERIAL sequence default (nextval('accounts_id_seq'::regclass)). |

<details class="wire" markdown="1">
<summary>Inspect raw machine-readable audit JSON (tests/integration/migrations/onboarding/cases/03_unmanaged_functions_triggers_views/__captured__/audit.json)</summary>

```json
{
  "counts": {
    "blocker": 0,
    "info": 1,
    "migration_required": 2,
    "unmanaged": 8
  },
  "findings": [
    {
      "auto_fixable": true,
      "category": "naming",
      "code": "TABLE_NAME_PLURAL",
      "doc_anchor": "table-naming",
      "message": "Table 'accounts' appears plural; assimilate to singular snake_case.",
      "object_kind": "table",
      "object_name": "accounts",
      "severity": "migration_required",
      "suggestion": "Rename table to singular snake_case via AdoptionMap.",
      "table": "accounts"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "PK_NAME_MISMATCH",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Table 'accounts' PK is 'id' instead of 'accounts_id'.",
      "object_kind": "primary_key",
      "object_name": "id",
      "severity": "migration_required",
      "suggestion": "Rename single int/UUID PK to `<table_name>_id`, or add surrogate PK for natural keys.",
      "table": "accounts"
    },
    {
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "VIEW_PRESENT",
      "doc_anchor": "unmanaged-objects",
      "message": "Materialized view 'mv_account_counts' (depends on: accounts) is unmanaged by pgdorm.migrate.",
      "object_kind": "materialized_view",
      "object_name": "mv_account_counts",
      "severity": "unmanaged",
      "suggestion": "Use the external-TX bridge (`psycopg3`) to recreate impacted views atomically.",
      "table": null
    },
    {
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "FUNCTION_OR_PROC_PRESENT",
      "doc_anchor": "unmanaged-objects",
      "message": "Procedure 'noop_account_proc' is unmanaged by pgdorm.migrate.",
      "object_kind": "procedure",
      "object_name": "noop_account_proc",
      "severity": "unmanaged",
      "suggestion": "Preserved untouched; review any routine referencing renamed tables or columns.",
      "table": null
    },
    {
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "FUNCTION_OR_PROC_PRESENT",
      "doc_anchor": "unmanaged-objects",
      "message": "Function 'touch_account_fn' is unmanaged by pgdorm.migrate.",
      "object_kind": "function",
      "object_name": "touch_account_fn",
      "severity": "unmanaged",
      "suggestion": "Preserved untouched; review any routine referencing renamed tables or columns.",
      "table": null
    },
    {
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "VIEW_PRESENT",
      "doc_anchor": "unmanaged-objects",
      "message": "View 'v_active_accounts' (depends on: accounts) is unmanaged by pgdorm.migrate.",
      "object_kind": "view",
      "object_name": "v_active_accounts",
      "severity": "unmanaged",
      "suggestion": "Use the external-TX bridge (`psycopg3`) to recreate impacted views atomically.",
      "table": null
    },
    {
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "UNMANAGED_INDEX_PRESENT",
      "doc_anchor": "unmanaged-objects",
      "message": "Index 'idx_accounts_active_inc' on 'accounts' (btree, include_columns) will be preserved untouched.",
      "object_kind": "index",
      "object_name": "idx_accounts_active_inc",
      "severity": "unmanaged",
      "suggestion": "Preserved automatically; verify expression predicates if columns are renamed.",
      "table": "accounts"
    },
    {
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "UNMANAGED_INDEX_PRESENT",
      "doc_anchor": "unmanaged-objects",
      "message": "Index 'idx_accounts_lower_email' on 'accounts' (btree, expression_index) will be preserved untouched.",
      "object_kind": "index",
      "object_name": "idx_accounts_lower_email",
      "severity": "unmanaged",
      "suggestion": "Preserved automatically; verify expression predicates if columns are renamed.",
      "table": "accounts"
    },
    {
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "UNMANAGED_INDEX_PRESENT",
      "doc_anchor": "unmanaged-objects",
      "message": "Index 'idx_accounts_tags_gin' on 'accounts' (gin, non_btree:gin) will be preserved untouched.",
      "object_kind": "index",
      "object_name": "idx_accounts_tags_gin",
      "severity": "unmanaged",
      "suggestion": "Preserved automatically; verify expression predicates if columns are renamed.",
      "table": "accounts"
    },
    {
      "auto_fixable": false,
      "category": "unmanaged",
      "code": "TRIGGER_PRESENT",
      "doc_anchor": "unmanaged-objects",
      "message": "Trigger 'trg_accounts_touch' on 'accounts' -> touch_account_fn() is unmanaged by pgdorm.migrate.",
      "object_kind": "trigger",
      "object_name": "trg_accounts_touch",
      "severity": "unmanaged",
      "suggestion": "Preserved untouched; verify trigger function bodies after table/column renames.",
      "table": "accounts"
    },
    {
      "auto_fixable": true,
      "category": "primary_key",
      "code": "SERIAL_COLUMN",
      "doc_anchor": "primary-keys-and-serials",
      "message": "Column accounts.id uses owned SERIAL sequence default (nextval('accounts_id_seq'::regclass)).",
      "object_kind": "column",
      "object_name": "id",
      "severity": "info",
      "suggestion": "Preserved safely by default; set `migrate_serial_to_identity=True` to upgrade to PostgreSQL IDENTITY.",
      "table": "accounts"
    }
  ],
  "ignored_tables": [],
  "migratable": true,
  "schema": "public",
  "table_count": 1,
  "type_table_candidates": [],
  "unmanaged_objects": {
    "extensions": [],
    "indexes": [
      {
        "access_method": "btree",
        "indexdef": "CREATE INDEX idx_accounts_active_inc ON public.accounts USING btree (active) INCLUDE (email)",
        "name": "idx_accounts_active_inc",
        "reason": "include_columns",
        "table": "accounts"
      },
      {
        "access_method": "btree",
        "indexdef": "CREATE INDEX idx_accounts_lower_email ON public.accounts USING btree (lower(email))",
        "name": "idx_accounts_lower_email",
        "reason": "expression_index",
        "table": "accounts"
      },
      {
        "access_method": "gin",
        "indexdef": "CREATE INDEX idx_accounts_tags_gin ON public.accounts USING gin (tags)",
        "name": "idx_accounts_tags_gin",
        "reason": "non_btree:gin",
        "table": "accounts"
      }
    ],
    "rls_policies": [],
    "routines": [
      {
        "definition": "CREATE OR REPLACE PROCEDURE public.noop_account_proc()\n LANGUAGE sql\nAS $procedure$\n    SELECT 1;\n$procedure$\n",
        "kind": "procedure",
        "name": "noop_account_proc"
      },
      {
        "definition": "CREATE OR REPLACE FUNCTION public.touch_account_fn()\n RETURNS trigger\n LANGUAGE plpgsql\nAS $function$\nBEGIN\n    NEW.email := trim(NEW.email);\n    RETURN NEW;\nEND;\n$function$\n",
        "kind": "function",
        "name": "touch_account_fn"
      }
    ],
    "triggers": [
      {
        "definition": "CREATE TRIGGER trg_accounts_touch BEFORE INSERT OR UPDATE ON public.accounts FOR EACH ROW EXECUTE FUNCTION touch_account_fn()",
        "function_name": "touch_account_fn",
        "name": "trg_accounts_touch",
        "table": "accounts"
      }
    ],
    "views": [
      {
        "definition": " SELECT count(*) AS total\n   FROM accounts;",
        "depends_on_tables": [
          "accounts"
        ],
        "materialized": true,
        "name": "mv_account_counts"
      },
      {
        "definition": " SELECT id,\n    email\n   FROM accounts\n  WHERE active;",
        "depends_on_tables": [
          "accounts"
        ],
        "materialized": false,
        "name": "v_active_accounts"
      }
    ]
  },
  "workflow_steps": [
    {
      "detail": "Review 2 view(s), 1 trigger(s), and 2 routine(s); drop blocking views inside an external TX if altering columns.",
      "order": 1,
      "phase": "pre_ddl",
      "summary": "Inspect unmanaged views, triggers, and routines"
    },
    {
      "detail": "Run `pgdorm scaffold` and `pgdorm adopt-plan` (use `execute_plan_tx` inside a psycopg3 transaction when recreating views/functions atomically).",
      "order": 2,
      "phase": "ddl",
      "summary": "Scaffold models, review AdoptionMap, and execute transactional DDL"
    },
    {
      "detail": "Update SQL bodies to target assimilated table/column names before committing the external TX.",
      "order": 3,
      "phase": "post_ddl",
      "summary": "Recreate adjusted views, materialized views, and routines"
    },
    {
      "detail": "Run `finalize_external()` or `pgdorm upgrade`, then verify `pgdorm drift`.",
      "order": 4,
      "phase": "post_commit",
      "summary": "Run CONCURRENTLY indexes, VALIDATE constraints, and record ledger"
    }
  ]
}
```

</details>
<!-- /dorm:assimilation-case -->

## Scaffolded `pgdorm` models

<!-- dorm:assimilation-case cases/03_unmanaged_functions_triggers_views scaffold -->
```python title="Generated by pgdorm scaffold · tests/integration/migrations/onboarding/cases/03_unmanaged_functions_triggers_views/__captured__/scaffold.py.txt"
import pgdorm as pg
import pgdorm.migrate as pgm


class Account(pg.Table):
    account_id: pg.Col[int] = pg.pk(default=pg.default_expr("nextval('accounts_id_seq'::regclass)"))
    email: pg.Col[str] = pg.col()
    tags: pg.Col[list[str]] = pg.col(default=pg.default_literal('{}'))
    active: pg.Col[bool] = pg.col(default=pg.default_literal(True))


ADOPTION_MAP = pgm.AdoptionMap(
    tables={
        'accounts': pgm.TableMapping(target='account', columns={'id': 'account_id'}, pk_strategy='rename'),
    },
)


APP = pgm.MigrationApp(tables=(Account,))
```
<!-- /dorm:assimilation-case -->

## Compiled 4-phase assimilation SQL

Notice that `idx_accounts_tags_gin`, `idx_accounts_lower_email`, and `idx_accounts_active_inc` are completely preserved — zero `DROP INDEX` statements are emitted!

<!-- dorm:assimilation-case cases/03_unmanaged_functions_triggers_views plan -->
```sql title="Generated by pgdorm adopt-plan --format sql · tests/integration/migrations/onboarding/cases/03_unmanaged_functions_triggers_views/__captured__/plan.sql"
-- pgdorm Assimilation Plan: 0001_assimilate (03_unmanaged_functions_triggers_views)
-- Checksum: 6e62d5161751da7aa37e619041663171f2cb52b2df517f6c4e5961997b63c849
-- Ignored tables: (none)
-- Preserved unmanaged objects: 8

-- ===========================================================================
-- PHASE 1 (PRE-DDL): Review impacted unmanaged views, triggers, and routines
-- Drop any blocking views/matviews inside the transaction below before DDL.
-- ===========================================================================
-- [TRIGGER] trg_accounts_touch: Trigger 'trg_accounts_touch' on 'accounts' calls touch_account_fn(); verify trigger body against renamed table/columns.
--   CREATE TRIGGER trg_accounts_touch BEFORE INSERT OR UPDATE ON public.accounts FOR EACH ROW EXECUTE FUNCTION touch_account_fn()
-- [MATERIALIZED_VIEW] mv_account_counts: Materialized View 'mv_account_counts' depends on renamed table(s) accounts; recreate in external TX if column types or definitions change.
--   SELECT count(*) AS total
--      FROM accounts;
-- [VIEW] v_active_accounts: View 'v_active_accounts' depends on renamed table(s) accounts; recreate in external TX if column types or definitions change.
--   SELECT id,
--       email
--      FROM accounts
--     WHERE active;

-- ===========================================================================
-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation
-- ===========================================================================
BEGIN;

-- (Optional PRE-DDL hook: DROP blocking views/matviews here)

-- [1] (ACCESS EXCLUSIVE) Rename table accounts -> account
ALTER TABLE "public"."accounts" RENAME TO "account";
-- [2] (ACCESS EXCLUSIVE) Rename column account.id -> account_id
ALTER TABLE "public"."account" RENAME COLUMN "id" TO "account_id";

-- ===========================================================================
-- PHASE 3 (POST-DDL): Recreate adjusted views, matviews, and routines here
-- ===========================================================================
-- TODO: Verify/recreate trigger trg_accounts_touch
-- TODO: Verify/recreate materialized_view mv_account_counts
-- TODO: Verify/recreate view v_active_accounts

COMMIT;

-- ===========================================================================
-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps
-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).
-- ===========================================================================
-- (No post-commit online steps required)
```
<!-- /dorm:assimilation-case -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← TypeTables & _type Clashes](type-tables.md) | [Enums, Timestamps & Defaults →](types-and-defaults.md) |
<!-- /dorm:nav -->
