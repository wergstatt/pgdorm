# Migrations Quickstart

`pgdorm` ships with one recommended default path for teams and one fast path for local scratch databases:

- **Shared environments (staging, production, CI):** **Mode B — Versioned migrations** (`pgdorm migration render` + `pgdorm migration upgrade`). Every schema change is a committed, checksummed Python revision in `<pkg>/migrations/`.
- **Local scratch databases & throwaway tests:** **Mode A — Declarative sync** (`pgdorm sync --title "..."`). Zero migration files; `_pgdm` records every snapshot automatically.

---

## 1. Scaffold a starter project

Run `pgdorm init` (the Typer CLI ships built into `pgdorm` — no database connection required) or copy the tested [`starter/`](https://gitlab.com/wergstatt/pgdorm/-/tree/v0.137.0/starter) directory:

```bash
pgdorm init --package dorm
```

This creates:

```text
pyproject.toml              # [tool.pgdorm] app = "dorm.db:APP"
dorm/
├── models.py               # Canonical Region, Dormitory, Guest tables + SCHEMA = pgd.Registry(...)
├── db.py                   # APP = pgdm.MigrationApp(SCHEMA, migrations=pgdm.discover_migrations(package="dorm.migrations"))
└── migrations/__init__.py  # Auto-discovered by pgdm.discover_migrations(...)
tests/
└── test_migrations.py      # Upgrades from empty + asserts check_drift(...).in_sync
```

Passing your `SCHEMA = pgd.Registry(...)` manifest directly to `pgdm.MigrationApp(SCHEMA, ...)` automatically infers `tables`, `roles`, and `schemas` from one source of truth (so you don't repeat schema lists across runtime, migrations, ERDs, and test fixtures).

---

## 2. Programmatic `MigrationApp` & Multi-Schema Boundaries

In tests, startup hooks, and admin scripts you do not have to shell out to the CLI — `pgdm.MigrationApp` exposes async methods that carry your manifest's `tables`, `roles`, `schemas`, `lock_policy`, and `ignore_tables` automatically:

- `await app.plan(pool, title="...")` — diff live `pg_catalog` against your registry and return a `pgdorm.typing.MigrationPlan`
- `await app.upgrade(pool, to=..., policy=pgdm.MigrationPolicy(...))` — apply pending versioned migrations
- `await app.sync(pool, title="...")` — Mode A declarative sync for local/scratch databases
- `await app.baseline(pool, title="...")` — record a Mode B baseline snapshot on an existing database
- `await app.check_drift(pool)` — verify live `pg_catalog` matches your declared registry (`DriftReport.in_sync`)

<!-- dorm:test-code tests/unit/docs/test_doc_guide_recipes.py#mig_app_programmatic -->
```python title="tests/unit/docs/test_doc_guide_recipes.py · mig_app_programmatic"
APP_SCHEMA = pgd.Registry(Region, Guest, GuestReview)
MIGRATION_APP = pgdm.MigrationApp(APP_SCHEMA)


async def sync_and_verify(pool: pgd.Pool) -> None:
    plan = await MIGRATION_APP.plan(pool, title="preview")
    if not plan.is_empty:
        await MIGRATION_APP.sync(pool, title="local_dev_sync")
    drift = await MIGRATION_APP.check_drift(pool)
    assert drift.in_sync
```
<!-- /dorm:test-code -->

When calling the low-level runner functions directly (`pgdm.plan_migration`, `pgdm.upgrade_schema`, `pgdm.sync_schema`, `pgdm.baseline_schema`, `pgdm.check_drift`), every function accepts the same `schemas=(...)` keyword argument (alongside `schema="..."` for the default schema). For multi-schema versioned chains, `pgdm.upgrade_schema` also infers the full managed schema boundary across the entire migration chain — so cross-schema FKs introduced in earlier or later revisions pass closed-world validation cleanly without hand-wiring a `MigrationPolicy(schemas=...)` object.

---

## 3. The 4-command daily loop (Mode B)

1. **Edit `dorm/models.py`** in place (add, alter, rename, comment, or remove columns/tables).
2. **Preview the plan (or pure reviewable SQL) against your local database**:
   ```bash
   pgdorm plan --dsn "$DATABASE_URL"
   pgdorm plan --sql --dsn "$DATABASE_URL"
   ```
3. **Render a versioned migration file** (stamped automatically with a monotonic UTC version and auto-discovered by `pgdm.discover_migrations`; pass `--from-empty` for an offline initial migration with zero database connection):
   ```bash
   pgdorm migration render --title "add_quiet_hours" --dir dorm/migrations --dsn "$DATABASE_URL"
   pgdorm migration render --from-empty --title "initial_schema" --dir dorm/migrations
   ```
4. **Dry-run and deploy** via `pgdorm migration upgrade`:
   ```bash
   pgdorm migration upgrade --dry-run --sql --dsn "$DATABASE_URL"
   pgdorm migration upgrade --dsn "$DATABASE_URL"
   ```

---

## 4. Switching from Mode A (`sync`) to Mode B (`migration upgrade`)

If an existing database was created with `create_all()` or `pgdorm sync`, adopt it into Mode B in two commands:

```bash
pgdorm baseline --title "adopt_existing" --dsn "$DATABASE_URL"
pgdorm migration render --title "next_change" --dir dorm/migrations --dsn "$DATABASE_URL"
```

Taking over a database with an existing external migration table (`alembic_version` or `django_migrations`)? Render an initial migration with `pgdorm migration render --from-empty --title initial --dir dorm/migrations` and baseline with `pgdorm baseline --as-of <version> --ignore-table alembic_version` (see [Coming From Another ORM?](coming-from-other-orms.md) and [Adopting Existing Databases](../assimilation/index.md)).

---

## 5. Must-knows

- **Live & offline diff rendering:** `pgdorm migration render` diffs your typed `pgd.Registry` against live `pg_catalog` by default, or renders an initial migration offline with `--from-empty`.
- **Rebasing & squashing local branches:** When parallel branches collide on UTC timestamps, run `pgdorm migration rebase` (or `--after <version>` offline) to re-stamp unapplied local revisions cleanly. Collapse a long prefix of revisions into one file with `pgdorm migration squash --through <version>`.
- **Comments as schema state:** Declaring `comment="..."` on `pgd.Table`, `pgd.TypeTable`, or column helpers emits declarative `pgdm.SetComment` operations and includes `pg_description` comments in canonical snapshot hashes.
- **Renames:** `plan` prints column and table rename hints. Pass `--rename table.old=new` (or `schema.table.old=new`) and `--rename-table old=new` to `pgdorm migration render` — multi-schema apps validate overrides strictly so data is preserved as a rename rather than a `DROP` + `ADD`.
- **Crash-safe partial resume:** If a mixed transactional and non-transactional migration fails mid-way, re-running `pgdorm migration upgrade` resumes from the first incomplete step and logs already-committed steps as `MigrationEventType.STEP_SKIP`.
- **Destructive changes:** `DROP COLUMN` / `DROP TABLE` require `--allow-destructive` and an app-first deploy ordering (stop reading the column before dropping it).
- **Data backfills:** Use `pgdorm migration new --title "backfill_phones" --dir dorm/migrations` to scaffold a `pgdm.RunPython` migration. For large live tables, set `pgdm.RunPython(..., atomic=False)` and drive chunked, PK-ordered updates via `pgdm.backfill_batches(...)` — each batch commits its own short transaction with `55P03` lock-timeout retries and automatic migration-lease renewal instead of holding row locks for the entire backfill. See **[Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md)**.

For copy-paste recipes covering every common schema change, see the **[Migration Cookbook](../migrations/cookbook.md)**.
