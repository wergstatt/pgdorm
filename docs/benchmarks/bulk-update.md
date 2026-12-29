# 3 · Bulk Update (`bulk_update`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Update **2,000 existing rows by primary key** (`label`, `rate`, `active` on `rate_feed`) in a single bulk operation. `pgdorm` emits a single constant-shape PostgreSQL `UPDATE ... FROM unnest($1::bigint[], $2::text[], $3::numeric[], $4::bool[])` via `pgd.update_many(RateFeed, updates, fields=..., by_name=True)` — completing in **1 RTT** with **1 SQL shape** regardless of batch size. `SQLAlchemy 2`, `SQLModel`, and `SQLDataclass` express the same 1-RTT `UPDATE ... FROM func.unnest(...)` join in typed Core (`187.6M–188.1M` total instr vs `pgdorm`'s `192.5M`), while `Iceaxe` (`3` RTTs), `Oxyde` (`4` RTTs), and `Django ORM` (`6` RTTs, chunked `CASE WHEN` `bulk_update()`) pay 3–6 RTTs and 3.8×–27× more total CPU.

## Chart & metrics

![Bulk update UNNEST benchmark chart](../assets/art/diagrams/bench-bulk-update.svg)

<!-- dorm:bench bulk_update -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLAlchemy 2 | **1** | **187.6M** (55.5M + 132.2M) | 512.0 KiB | 9.81 ms | 106.5 KiB / 28 B | 15.87 ms |
| SQLModel | **1** | **188.0M** (55.4M + 132.7M) | 513.1 KiB | 9.67 ms | 106.5 KiB / 28 B | 15.61 ms |
| SQLDataclass | **1** | **188.1M** (55.1M + 133.0M) | 508.1 KiB | 10.09 ms | 106.5 KiB / 28 B | 15.98 ms |
| **pgdorm** | **1** | **192.5M** (61.3M + 131.2M) | 720.3 KiB | 10.74 ms | 106.5 KiB / 33 B | 16.49 ms |
| Iceaxe | **3** | **899.2M** (612.1M + 287.1M) | 2.82 MiB | 25.58 ms | 207.9 KiB / 37.1 KiB | 81.36 ms |
| Oxyde | **4** | **732.1M** (246.8M + 485.3M) | 4.58 MiB | 59.26 ms | 176.7 KiB / 74 B | 87.95 ms |
| Django ORM | **6** | **5.23B** (4.74B + 493.2M) | 10.83 MiB | 39.21 ms | 520.6 KiB / 183 B | 420.6 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Constant-shape `UPDATE ... FROM UNNEST` vs per-row statement framing**
>
> Instead of shipping 2,000 separate parameter sets over `executemany` (`Iceaxe`, `Oxyde`) or generating huge `CASE WHEN pk = ...` SQL strings (`Django ORM`) that churn `pg_stat_statements`, `pgd.update_many()` sends four columnar arrays in **1 single wire round trip** (`autocommit=True` pipeline) and joins them inside PostgreSQL via `UNNEST(...)` — delivering the same 1-RTT plan as hand-wired SQLAlchemy Core `func.unnest()` without manual `table_valued().render_derived()` boilerplate.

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
