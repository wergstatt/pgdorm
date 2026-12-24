---
name: pgdorm-pipelines
description: Execute 1-RTT pipelined queries, transactions, optimistic locking, COPY/UNNEST bulk loads, LISTEN/NOTIFY, and EXPLAIN guardrails.
---
<!-- pgdorm-skill-version: __VERSION__ -->

# `pgdorm` Runtime, Pipelines & Transactions

`pgdorm` executes directly over a Rust PostgreSQL v3 binary wire pool with explicit transactions and 1-RTT pipelining.

## Core Idioms

- **Pool & Explicit Transactions:** Open a pool with `await pgd.Pool.connect(dsn, config=pgd.PoolConfig(...))` (tune `prepared_cache_capacity`, pool bounds, and timeouts explicitly). Scope writes in `async with pool.transaction(options=pgd.TxOptions(...)) as tx:` with typed `lock_timeout`, `statement_timeout`, and `idle_in_transaction_session_timeout`.
- **1-RTT Pipelining:** Batch independent statements into a single network round trip using `async with tx.pipeline(commit=True) as pipe:`.
- **CRUD Shortcuts & Optimistic Locking:** Use `tx.insert(row)`, `tx.update(row)`, `tx.delete(row)` for single-row writes, and `tx.save_versioned(row)` / `tx.delete_versioned(row)` for symmetric `xmin` optimistic concurrency checks.
- **Query Context on Errors:** `await tx.one(q, error=lambda e: DomainNotFound(e))` wraps `pgd.NoResultError` / `pgd.MultipleResultsError` with structured query context.
- **Bulk Ingestion:** Use `tx.copy_in(...)` (native binary `PGCOPY`) or `tx.stage(...)` + `pgd.merge(...)` for high-throughput bulk loads.
- **Prepared Queries & Streaming:** Pre-compile hot query shapes with `pgd.prepare(q)` and iterate large result sets without full buffering via `pool.stream(q)`.
- **Typed `LISTEN`/`NOTIFY`:** Declare `EVENTS = pgd.Channel("events", EventPayload)` and consume validated payloads via `pool.listen(EVENTS)`.
- **Planner Verification:** Inspect query plans with `await tx.explain(q)` and enforce planner budgets via `plan.assert_policy(pgd.ExplainPolicy(...))`.

```python
from datetime import timedelta

import pgdorm as pgd

async with pool.transaction(options=pgd.TxOptions(statement_timeout=timedelta(seconds=5))) as tx:
    async with tx.pipeline(commit=True) as pipe:
        created = pipe.insert(doc)
        total = pipe.scalar(pgd.select(Document).columns(pgd.count()))
```

## What `pgdorm` Intentionally Does Not Do

- **No `Session`, Unit-of-Work, or Identity Map:** Rows are plain slotted Python objects, not session-tracked proxies. Mutations happen only when you explicitly execute `tx.insert` / `tx.update` / `tx.delete` / `tx.save_versioned`.
- **No PK deduplication aliasing:** Returning the same parent row across joins instantiates independent objects so mutating one instance never silently mutates another.
- **No implicit `QueryBudget` row truncation:** Use `TxOptions` server-side timeouts, `ExplainPolicy` planner checks, and `pool.stream()` for bounded memory consumption.
- **No client-side post-commit optimistic checks:** Guard concurrent invariants inside the transaction with `SELECT ... FOR SHARE/UPDATE` or `xmin` `save_versioned`/`delete_versioned`.
