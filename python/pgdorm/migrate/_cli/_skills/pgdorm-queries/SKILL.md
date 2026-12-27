---
name: pgdorm-queries
description: Build typed, O(1)-shape PostgreSQL 18+ SELECT, INSERT, UPDATE, DELETE, and MERGE queries in pgdorm.
---
<!-- pgdorm-skill-version: __VERSION__ -->

# `pgdorm` Typed Queries

Compose immutable query builders with `pg.select`, `pg.insert`, `pg.update`, `pg.delete`, and `pg.merge`.

```python
import pgdorm as pg


async def fetch_active(pool: pg.Pool, table: type[pg.Table]) -> list[object]:
    stmt = pg.select(table).limit(50)
    return await pool.all(stmt)
```

## What `pgdorm` Intentionally Does Not Do

- No raw SQL string execution (`pg.raw` is intentionally absent); use typed builders and `pg.func`.
- Joins on unindexed foreign keys fail at query-build time unless explicitly opted out with `.allow_seq_scan(reason=...)`.
