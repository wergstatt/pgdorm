---
name: pgdorm-pipelines
description: Execute 1-RTT pipelined PostgreSQL batches, transactions, and high-throughput COPY in pgdorm.
---
<!-- pgdorm-skill-version: __VERSION__ -->

# `pgdorm` Pipelines & Transactions

`pgdorm` executes over `psycopg` / `libpq 18+` using 1-RTT `conn.pipeline()` batches (`pool.pipeline()` and `tx.pipeline(commit=True)`), native binary `pool.copy_in(...)`, `pg.PoolConfig` startup timeouts (`statement_timeout`, `lock_timeout`, `idle_in_transaction_session_timeout`), and rotating IAM/OAuth tokens via async `pg.PoolConfig(password=...)` or `libpq 18+` OAuth DSN keywords.

```python
import pgdorm as pg


async def run_tx(pool: pg.Pool, table: type[pg.Table]) -> list[object]:
    async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        handle = pipe.add(pg.select(table).limit(10, allow_unordered=True, reason="sample batch"))
    return handle.all()
```

## What `pgdorm` Intentionally Does Not Do

- No hidden N+1 queries or implicit session flushing; every round-trip is explicit and measurable with `pool.trace()`.
- No raw SQL execution (`pg.raw` does not exist).
