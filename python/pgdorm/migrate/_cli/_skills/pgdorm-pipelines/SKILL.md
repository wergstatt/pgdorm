---
name: pgdorm-pipelines
description: Execute 1-RTT pipelined PostgreSQL batches, transactions, and high-throughput COPY in pgdorm.
---
<!-- pgdorm-skill-version: __VERSION__ -->

# `pgdorm` Pipelines & Transactions

Use `pool.pipeline()` and `pool.transaction()` to fuse multiple statements into a single network round-trip.

```python
import pgdorm as pg


async def run_tx(pool: pg.Pool, table: type[pg.Table]) -> list[object]:
    async with pool.transaction() as tx:
        return await tx.all(pg.select(table).limit(10))
```

## What `pgdorm` Intentionally Does Not Do

- No hidden N+1 queries or implicit session flushing; every round-trip is explicit and measurable with `pool.trace()`.
- No raw SQL execution (`pg.raw` does not exist).
