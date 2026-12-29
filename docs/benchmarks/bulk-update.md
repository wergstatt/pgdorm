# 3 · Bulk Update (`bulk_update`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Update **2,000 existing rows by primary key** (`label`, `rate`, `active` on `rate_feed`) in a single bulk operation. `pgdorm` emits a single constant-shape PostgreSQL `UPDATE ... FROM unnest($1::bigint[], $2::text[], $3::numeric[], $4::bool[])` via `pgd.update_many(RateFeed, updates, fields=..., by_name=True)` — completing in **1 RTT** with **1 SQL shape** regardless of batch size. `SQLAlchemy 2`, `SQLModel`, and `SQLDataclass` express the same 1-RTT `UPDATE ... FROM func.unnest(...)` join in typed Core (`187.6M–188.1M` total instr vs `pgdorm`'s `192.5M`), while `Iceaxe` (`3` RTTs), `Oxyde` (`4` RTTs), and `Django ORM` (`6` RTTs, chunked `CASE WHEN` `bulk_update()`) pay 3–6 RTTs and 3.8×–27× more total CPU.

## Chart & metrics

![Bulk update UNNEST benchmark chart](../assets/art/diagrams/bench-bulk-update.svg)

<!-- dorm:bench bulk_update -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLAlchemy 2 | **1** | **187.6M** (55.3M + 132.3M) | 512.0 KiB | 10.36 ms | 106.5 KiB / 28 B | 17.25 ms |
| SQLDataclass | **1** | **187.7M** (55.4M + 132.3M) | 508.1 KiB | 10.58 ms | 106.5 KiB / 28 B | 16.32 ms |
| SQLModel | **1** | **187.8M** (55.4M + 132.5M) | 513.1 KiB | 9.78 ms | 106.5 KiB / 28 B | 15.78 ms |
| **pgdorm** | **1** | **192.3M** (61.2M + 131.1M) | 720.3 KiB | 10.62 ms | 106.5 KiB / 33 B | 16.69 ms |
| Iceaxe | **3** | **899.8M** (613.9M + 285.9M) | 2.82 MiB | 26.21 ms | 207.9 KiB / 37.1 KiB | 83.53 ms |
| Oxyde | **4** | **733.5M** (249.3M + 484.3M) | 4.58 MiB | 54.22 ms | 176.7 KiB / 74 B | 83.41 ms |
| Django ORM | **6** | **5.23B** (4.75B + 475.5M) | 10.82 MiB | 43.83 ms | 520.6 KiB / 183 B | 419.8 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Constant-shape `UPDATE ... FROM UNNEST` vs per-row statement framing**
>
> Instead of shipping 2,000 separate parameter sets over `executemany` (`Iceaxe`, `Oxyde`) or generating huge `CASE WHEN pk = ...` SQL strings (`Django ORM`) that churn `pg_stat_statements`, `pgd.update_many()` sends four columnar arrays in **1 single wire round trip** (`autocommit=True` pipeline) and joins them inside PostgreSQL via `UNNEST(...)` — delivering the same 1-RTT plan as hand-wired SQLAlchemy Core `func.unnest()` without manual `table_valued().render_derived()` boilerplate.

## Everyday ORM vs hand-tuned peer code

<!-- dorm:bench-everyday bulk_update -->
<!-- /dorm:bench-everyday -->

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
