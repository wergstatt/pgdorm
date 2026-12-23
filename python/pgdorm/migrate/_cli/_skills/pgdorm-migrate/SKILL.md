---
name: pgdorm-migrate
description: Manage forward-only PostgreSQL 18+ schema migrations, online lock-safe DDL, drift detection, adoption, and skills via the pgdorm CLI.
---
<!-- pgdorm-skill-version: __VERSION__ -->

# `pgdorm` Migrations & CLI Workflow

`pgdorm.migrate` (`import pgdorm.migrate as pgm`) stores migration state directly inside PostgreSQL's self-hosted `_pgdorm` schema with online, lock-safe DDL.

## Core Idioms

- **Project Entrypoint:** Export `APP = pgm.MigrationApp(SCHEMA, migrations=pgm.discover_migrations("app.migrations"))` and point `[tool.pgdorm].app = "app.db:APP"` in `pyproject.toml`.
- **Day-to-Day CLI Workflow:**
  - `pgdorm init` — scaffold starter models, `MigrationApp`, and zero-mock pytest fixtures.
  - `pgdorm doctor --write-probe` — verify PostgreSQL 18+ compatibility and pool settings.
  - `pgdorm plan --check --sql` — inspect lock modes, hazards, and compiled DDL without applying.
  - `pgdorm migration render --title "..."` — generate a typed Python `pgm.Migration` from live diff (or `--from-empty` / `--offline`).
  - `pgdorm migration upgrade --dry-run` / `pgdorm migration upgrade` — apply versioned migrations with online `CONCURRENTLY` and `NOT VALID` + `VALIDATE CONSTRAINT` phases.
  - `pgdorm drift` — detect out-of-band catalog drift against the last `_pgdorm` snapshot.
  - `pgdorm adopt --from-alembic` / `--from-django` — adopt an existing database into `_pgdorm`.
  - `pgdorm skills install` / `pgdorm skills install --check` — install or CI-verify version-pinned `pgdorm-*` Agent Skills.
- **Data Backfills:** Use `pgm.RunPython(name="...", fn=backfill)` with typed `pgdorm` queries inside `async def backfill(tx: pg.Transaction) -> None`.

```python
import pgdorm.migrate as pgm

APP = pgm.MigrationApp(
    SCHEMA,
    migrations=pgm.discover_migrations("app.migrations"),
)
```

## What `pgdorm` Intentionally Does Not Do

- **No down-migrations (`downgrade`):** Production schema changes are forward-only; reverse a bad rollout with a new forward migration (expand-and-contract).
- **No `RunSql` raw DDL escape hatch:** Every DDL operation is a typed `pgm.*` dataclass (`pgm.AddColumn`, `pgm.CreateIndex`, `pgm.CreatePolicy`, etc.) so lock-mode analysis and offline replay stay sound.
- **No silent destructive or breaking drops:** Dropping tables/columns or narrowing types fails fast unless explicitly acknowledged with `--allow-destructive` / `--allow-breaking`.
