---
name: pgdorm-queries
description: Build typed, O(1)-shape PostgreSQL 18+ SELECT, INSERT, UPDATE, DELETE, and MERGE queries in pgdorm.
---
<!-- pgdorm-skill-version: __VERSION__ -->

# `pgdorm` Typed Queries

Compose immutable query builders with `pg.select`, `pg.insert` (accepting either a single row or a batch sequence), `pg.update`, `pg.delete`, and `pg.merge`. Hydrate into Pydantic `BaseModel` DTOs (honoring `validation_alias`, `AliasChoices`, and `by_name=True`) via `.into(Dto)`, use `pool.json()` (`JsonMode.SERVER` default) for decorrelated CTE JSON aggregation, and rely on automatic `xmin` optimistic locking when passing loaded instances to `pool.update(instance, patch)` or `pool.delete(instance)`.

```python
import pgdorm as pg


async def fetch_active(pool: pg.Pool, table: type[pg.Table]) -> list[object]:
    stmt = pg.select(table).limit(50, allow_unordered=True, reason="arbitrary sample")
    return await pool.all(stmt)
```

## What `pgdorm` Intentionally Does Not Do

- No raw SQL string execution (`pg.raw` is intentionally absent); use typed builders and `pg.func`.
- No SQL JSON operators (`->`, `->>`, `@>`, `?`) or built-in JSON SQL functions: filter on real relational columns (promoting fields out of `pg.jsonb()` models) or load the typed document and filter in Python.
- Joins on unindexed foreign keys fail at query-build time unless explicitly opted out with `.allow_seq_scan(reason=...)`.
