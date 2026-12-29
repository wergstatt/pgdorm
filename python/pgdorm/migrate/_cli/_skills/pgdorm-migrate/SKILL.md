---
name: pgdorm-migrate
description: Plan, lint, render, verify, and execute zero-downtime PostgreSQL 18+ migrations with pgdorm.migrate.
---
<!-- pgdorm-skill-version: __VERSION__ -->

# `pgdorm` Migrations & Drift Gates

Bind your `pg.Registry` to `pgm.MigrationApp` for online DDL planning, versioned Python migrations tracked in the self-hosted `_pgdm` ledger, CI drift checks, and the built-in Typer `pgdorm` CLI (`pgdorm init`, `plan`, `baseline`, `migration render`, `migration upgrade`, `drift`).

```python
import pgdorm as pg
import pgdorm.migrate as pgm


async def verify_schema(pool: pg.Pool, app: pgm.MigrationApp) -> bool:
    await app.upgrade(pool)
    report = await app.check_drift(pool)
    return report.in_sync
```

## What `pgdorm` Intentionally Does Not Do

- No raw SQL migration files (`pg.raw` does not exist); migrations are typed, tamper-sealed `pgm.Migration` modules.
- Destructive and breaking DDL operations are blocked by default unless explicitly authorized via `pgm.MigrationPolicy`.
