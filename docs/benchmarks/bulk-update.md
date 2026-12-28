# 3 · Bulk Update (`bulk_update`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Update **2,000 existing rows by primary key** (`label`, `rate`, `active` on `rate_feed`) in a single bulk operation. `pgdorm` emits a single constant-shape PostgreSQL `UPDATE ... FROM unnest($1::bigint[], $2::text[], $3::numeric[], $4::bool[])` via `pgd.update_many(RateFeed, updates, fields=..., by_name=True)` — completing in **1 RTT** with **1 SQL shape** regardless of batch size. Peer ORMs run pipelined `executemany` parameter batches or chunked `CASE WHEN` `bulk_update()` statements across **3–6 RTTs**.

## Chart & metrics

![Bulk update UNNEST benchmark chart](../assets/art/diagrams/bench-bulk-update.svg)

<!-- dorm:bench bulk_update -->
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Constant-shape `UPDATE ... FROM UNNEST` vs per-row statement framing**
>
> Instead of shipping 2,000 separate parameter sets over `executemany` or generating huge `CASE WHEN pk = ...` SQL strings that churn `pg_stat_statements`, `pgd.update_many()` sends four columnar arrays in **1 single wire round trip** (`autocommit=True` pipeline) and joins them inside PostgreSQL via `UNNEST(...)`.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code bulk_update -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
<!-- /dorm:nav -->
