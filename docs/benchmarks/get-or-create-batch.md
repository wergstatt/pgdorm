# 13 · PG 19 ON CONFLICT DO SELECT (`get_or_create_batch`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Idempotently insert-or-fetch a batch of **500 rate-feed SKUs** where **80% already exist** in the table and **20% are new**, returning every row's `(rate_feed_id, sku)` without writing dummy no-op updates. `pgdorm` targets **PostgreSQL 19's native `INSERT ... ON CONFLICT DO SELECT RETURNING`** via `.on_conflict_do_select(RateFeed.sku).returning(...)` — finishing in **1 RTT**, **3 lines of Python**, and **zero dead-tuple bloat**. Peer ORMs must run a transactional 2-step `INSERT ... ON CONFLICT DO NOTHING` followed by `SELECT ... WHERE sku IN (...)` across **4–6 RTTs**.

## Chart & metrics

![PG 19 ON CONFLICT DO SELECT benchmark chart](../assets/art/diagrams/bench-get-or-create.svg)

<!-- dorm:bench get_or_create_batch -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **53.9M** (18.9M + 35.0M) | 195.8 KiB | 4.58 ms | 20.8 KiB / 16.2 KiB | 7.50 ms |
| SQLModel | **4** | **102.4M** (45.3M + 57.1M) | 621.3 KiB | 5.07 ms | 60.5 KiB / 26.4 KiB | 13.41 ms |
| SQLDataclass | **4** | **102.9M** (45.8M + 57.1M) | 616.5 KiB | 5.74 ms | 60.5 KiB / 26.4 KiB | 13.94 ms |
| SQLAlchemy 2 | **4** | **103.0M** (45.3M + 57.8M) | 598.2 KiB | 5.21 ms | 60.5 KiB / 26.4 KiB | 13.43 ms |
| Django ORM | **4** | **162.0M** (95.4M + 66.6M) | 371.9 KiB | 7.43 ms | 25.9 KiB / 14.8 KiB | 17.01 ms |
| Iceaxe | **4** | **191.4M** (136.2M + 55.2M) | 622.6 KiB | 5.18 ms | 59.1 KiB / 26.4 KiB | 18.16 ms |
| Oxyde | **5** | **74.0M** (23.3M + 50.7M) | 338.6 KiB | 4.22 ms | 30.6 KiB / 16.2 KiB | 9.79 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: PostgreSQL 19 `ON CONFLICT DO SELECT` — zero dead tuples, 1 RTT**
>
> Before PostgreSQL 19, bulk `get_or_create` forced an ugly dilemma: either issue a dummy `DO UPDATE SET sku = EXCLUDED.sku` (rewriting 80% of existing heap tuples, churning WAL, and firing `UPDATE` triggers) or split the operation into `DO NOTHING` + a follow-up `SELECT` across 4–6 round trips. Because `pgdorm` commits 100% to modern PostgreSQL, `on_conflict_do_select()` ships as a first-class typed primitive — retiring the **fewest PostgreSQL server instructions**, using the **lowest peak Python heap**, and completing in **1 RTT** across all 7 Python ORMs.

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
