# Migrations Quickstart

`pgdorm` ships with one recommended default path for teams and one fast path for local scratch databases:

- **Shared environments (staging, production, CI):** **Mode B — Versioned migrations** (`pgdorm migration render --offline` + `pgdorm migration upgrade`). Every schema change is a committed, checksummed Python revision in `<pkg>/migrations/`.
- **Local scratch databases & throwaway tests:** **Mode A — Declarative sync** (`pgdorm sync --title "..."`). Zero migration files; `_pgdorm` records every snapshot automatically.

---

## 1. Scaffold a starter project

Run `pgdorm init` (install the CLI extra with `uv add --dev "pgdorm[cli]"` — no database connection required) or copy the tested [`starter/`](https://gitlab.com/wergstatt/pgdorm/-/tree/main/starter) directory:

```bash
pgdorm init --package dorm
```

This creates:

```text
pyproject.toml              # [tool.pgdorm] app = "dorm.db:APP"
dorm/
├── models.py               # Canonical Region, Dormitory, Guest tables + SCHEMA = pg.Registry(...)
├── db.py                   # APP = pgm.MigrationApp(SCHEMA, migrations=pgm.discover_migrations("dorm.migrations"))
└── migrations/__init__.py  # Auto-discovered by pgm.discover_migrations(...)
tests/
└── test_migrations.py      # Upgrades from empty + asserts check_drift(...).in_sync
```

Passing your `SCHEMA = pg.Registry(...)` manifest directly to `pgm.MigrationApp(SCHEMA, ...)` automatically infers `tables`, `views`, `routines`, and `schemas` from one source of truth (so you don't repeat schema lists across runtime, migrations, ERDs, and test fixtures).

---

## 2. The 4-command daily loop (Mode B)

1. **Edit `dorm/models.py`** in place (add, alter, rename, or remove columns/tables).
2. **Preview the plan offline** (replays `dorm/migrations/` in memory — no live database needed):
   ```bash
   pgdorm plan --offline
   ```
3. **Render a versioned migration file** (stamped automatically with a monotonic UTC version and auto-discovered by `pgm.discover_migrations`):
   ```bash
   pgdorm migration render --offline --title "add_quiet_hours" --out-dir dorm/migrations
   ```
4. **Commit and deploy** via `pgdorm migration upgrade` in your release step:
   ```bash
   pgdorm migration upgrade --dsn "$DATABASE_URL"
   ```

---

## 3. Switching from Mode A (`sync`) to Mode B (`migration upgrade`)

If an existing database was created with `create_all()` or `pgdorm sync`, adopt it into Mode B in two commands:

```bash
pgdorm baseline --title "adopt_existing" --dsn "$DATABASE_URL"
pgdorm migration render --offline --title "next_change" --out-dir dorm/migrations
```

---

## 4. Must-knows

- **Offline vs. live render:** `pgdorm migration render --offline` diffs against your committed `app.migrations` history (no database required). Live `pgdorm migration render` diffs against `pg_catalog`, which requires the database to be at head.
- **Renames:** `plan` prints rename hints (`table.old -> table.new`). Pass `--rename table.old=new` (or `--rename-table old=new`) to `pgdorm migration render` so data is preserved instead of emitting `DROP` + `ADD`.
- **Destructive changes:** `DROP COLUMN` / `DROP TABLE` require `--allow-destructive` and an app-first deploy ordering (stop reading the column before dropping it).
- **Data backfills:** Use `pgdorm migration new --title "backfill_phones" --out-dir dorm/migrations` to scaffold a `pgm.RunPython` migration. For large live tables, set `pgm.RunPython(..., atomic=False)` and drive chunked, PK-ordered updates via `pgm.backfill_batches(...)` — each batch commits its own short transaction with `55P03` lock-timeout retries and automatic migration-lease renewal instead of holding row locks for the entire backfill. See **[Renovations Ch. 4 — Moving Elephants Mid-Renovation](../migrations/04_backfills_expand_contract.md)**.

For copy-paste recipes covering every common schema change, see the **[Migration Cookbook](../migrations/cookbook.md)**.
