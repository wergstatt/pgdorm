# 3 · Bulk Update (`bulk_update`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Update **2,000 existing rows by primary key** (`label`, `rate`, `active` on `rate_feed`) in a single bulk operation. `pgdorm` emits a single constant-shape PostgreSQL `UPDATE ... FROM unnest($1::bigint[], $2::text[], $3::numeric[], $4::bool[])` via `pgd.update_many(RateFeed, updates, fields=..., by_name=True)` — completing in **1 RTT** with **1 SQL shape** regardless of batch size. Peer ORMs run pipelined `executemany` parameter batches or chunked `CASE WHEN` `bulk_update()` statements across **3–6 RTTs**.

## Chart & metrics

![Bulk update UNNEST benchmark chart](../assets/art/diagrams/bench-bulk-update.svg)

<!-- dorm:bench bulk_update -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **198.7M** (65.8M + 132.8M) | 720.3 KiB | 11.66 ms | 106.5 KiB / 33 B | 18.27 ms |
| SQLDataclass | **3** | **385.3M** (105.8M + 279.5M) | 1.19 MiB | 24.18 ms | 207.9 KiB / 37.1 KiB | 47.92 ms |
| SQLAlchemy 2 | **3** | **444.7M** (164.4M + 280.3M) | 2.80 MiB | 23.51 ms | 207.9 KiB / 37.1 KiB | 51.15 ms |
| SQLModel | **3** | **447.2M** (163.8M + 283.4M) | 2.80 MiB | 23.91 ms | 207.9 KiB / 37.1 KiB | 51.70 ms |
| Oxyde | **4** | **868.2M** (248.1M + 620.2M) | 4.58 MiB | 62.76 ms | 176.7 KiB / 74 B | 96.71 ms |
| Iceaxe | **4** | **918.8M** (625.6M + 293.3M) | 3.01 MiB | 25.59 ms | 208.0 KiB / 184.5 KiB | 83.50 ms |
| Django ORM | **6** | **5.16B** (4.74B + 416.9M) | 10.66 MiB | 41.10 ms | 341.4 KiB / 123 B | 417.2 ms |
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
---

| Previous | Next |
| :--- | ---: |
| [← 2 · Bulk Insert](bulk-insert.md) | [4 · OLTP Read →](bulk-read-oltp.md) |
<!-- /dorm:nav -->
