# 13 · PG 19 ON CONFLICT DO SELECT (`get_or_create_batch`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Idempotently insert-or-fetch a batch of **500 rate-feed SKUs** where **80% already exist** in the table and **20% are new**, returning every row's `(rate_feed_id, sku)` without writing dummy no-op updates. `pgdorm` targets **PostgreSQL 19's native `INSERT ... ON CONFLICT DO SELECT RETURNING`** via `.on_conflict_do_select(RateFeed.sku).returning(...)` — finishing in **1 RTT**, **3 lines of Python**, and **zero dead-tuple bloat**. `SQLDataclass`, `SQLModel`, and `SQLAlchemy 2` also complete in **1 RTT** via a hand-crafted `WITH ins AS (INSERT ... ON CONFLICT DO NOTHING RETURNING) UNION ALL existing` CTE (see concurrency caveat below), while `Django ORM` (`4` RTTs), `Iceaxe` (`4` RTTs), and `Oxyde` (`5` RTTs — note `Oxyde` `0.9.0` lacks an `ON CONFLICT` Python ORM API and retains a pre-existing `execute_raw` fallback) run a transactional 2-step `DO NOTHING` + `SELECT`.

## Chart & metrics

![PG 19 ON CONFLICT DO SELECT benchmark chart](../assets/art/diagrams/bench-get-or-create.svg)

<!-- dorm:bench get_or_create_batch -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **51.1M** (16.3M + 34.8M) | 179.3 KiB | 4.33 ms | 25.9 KiB / 16.2 KiB | 7.07 ms |
| SQLDataclass | **1** | **55.1M** (18.2M + 36.8M) | 429.8 KiB | 4.37 ms | 26.9 KiB / 16.1 KiB | 7.02 ms |
| SQLModel | **1** | **58.4M** (18.5M + 39.9M) | 435.0 KiB | 4.55 ms | 26.9 KiB / 16.1 KiB | 7.91 ms |
| SQLAlchemy 2 | **1** | **61.5M** (18.4M + 43.1M) | 433.9 KiB | 4.31 ms | 26.9 KiB / 16.1 KiB | 7.72 ms |
| Django ORM | **4** | **155.3M** (94.3M + 61.1M) | 395.7 KiB | 7.19 ms | 31.8 KiB / 14.8 KiB | 16.55 ms |
| Iceaxe | **4** | **191.4M** (136.4M + 55.0M) | 617.5 KiB | 5.40 ms | 59.1 KiB / 26.4 KiB | 18.88 ms |
| Oxyde | **5** | **73.7M** (23.3M + 50.4M) | 338.6 KiB | 4.33 ms | 30.6 KiB / 16.2 KiB | 9.96 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: PostgreSQL 19 `ON CONFLICT DO SELECT` — zero dead tuples, concurrency-safe in 1 RTT**
>
> Before PostgreSQL 19, bulk `get_or_create` forced an ugly three-way compromise: (1) issue a dummy `DO UPDATE SET sku = EXCLUDED.sku` (rewriting 80% of existing heap tuples, churning WAL, and firing `UPDATE` triggers); (2) split the operation into `DO NOTHING` + a follow-up `SELECT` across 4–5 round trips (`Django ORM`, `Iceaxe`, `Oxyde`); or (3) fold `INSERT ... ON CONFLICT DO NOTHING RETURNING` + `UNION ALL SELECT existing` into a single CTE (`SQLDataclass`, `SQLModel`, `SQLAlchemy 2`). While that CTE runs in `1` RTT under single-writer load, it has a real **`READ COMMITTED` concurrent-insert snapshot gap**: both CTE branches read the statement's starting snapshot, so if another transaction inserts and commits a brand-new SKU concurrently, `DO NOTHING` skips it *and* the `existing` branch cannot see it — silently dropping that row from the result set. PostgreSQL 19's native `ON CONFLICT DO SELECT` eliminates that race atomically, and `pgdorm` delivers it in 3 lines while retiring the **fewest total CPU instructions (`51.0M`)**, **fewest PostgreSQL server instructions (`34.7M`)**, **lowest Peak Python heap (`179.2 KiB`)**, and **fastest wall time (`7.05 ms`)** across all 7 ORMs.

## Everyday ORM vs hand-tuned peer code

<!-- dorm:bench-everyday get_or_create_batch -->
<!-- /dorm:bench-everyday -->

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code get_or_create_batch -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 12 · Nightly Merge](staging-merge.md) | [14 · Multi-Tenant RLS →](rls-tenant-query.md) |
<!-- /dorm:nav -->
