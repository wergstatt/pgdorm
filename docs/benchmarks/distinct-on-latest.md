# 9 · Latest per Group — DISTINCT ON (`distinct_on_latest`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 5 · Group Bookings & Folios](../story/05_joins_and_folios.md)

Fetch the **latest active tariff quote for each of 1,000 sites** across **20,000 historical rows** (`SELECT DISTINCT ON (site_num) ... ORDER BY site_num ASC, effective_at DESC`), returning 1,000 full typed ORM model instances in order. Every contender emits PostgreSQL's native `DISTINCT ON` query against the same composite `(site_num, effective_at)` index, making this a clean apples-to-apples test of PostgreSQL's top-1-per-group primitive combined with binary decoding and slotted hydration.

## Chart & metrics

![Latest per group DISTINCT ON benchmark chart](../assets/art/diagrams/bench-distinct-on.svg)

<!-- dorm:bench distinct_on_latest -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Iceaxe | **1** | **66.1M** (23.6M + 42.5M) | 769.9 KiB | 3.03 ms | 51 B / 53.7 KiB | 4.65 ms |
| **pgdorm** | **1** | **68.7M** (25.7M + 43.0M) | 301.1 KiB | 2.83 ms | 48 B / 53.9 KiB | 5.07 ms |
| Django ORM | **1** | **80.7M** (36.6M + 44.1M) | 507.8 KiB | 3.08 ms | 269 B / 57.0 KiB | 6.19 ms |
| Oxyde | **2** | **83.2M** (39.5M + 43.7M) | 1.01 MiB | 2.82 ms | 52 B / 57.7 KiB | 5.41 ms |
| SQLAlchemy 2 | **3** | **86.4M** (42.0M + 44.4M) | 2.01 MiB | 2.98 ms | 79 B / 53.8 KiB | 7.15 ms |
| SQLModel | **3** | **95.3M** (51.4M + 43.9M) | 2.24 MiB | 2.91 ms | 79 B / 53.8 KiB | 7.72 ms |
| SQLDataclass | **3** | **103.2M** (59.7M + 43.5M) | 598.3 KiB | 2.96 ms | 79 B / 53.8 KiB | 8.01 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Native `DISTINCT ON` + binary decoding into `__slots__`**
>
> All 7 Python ORMs emit the exact same PostgreSQL `SELECT DISTINCT ON (site_num)` query against the composite `(site_num, effective_at)` index. `pgdorm` executes it in **1 RTT** with zero session `BEGIN`/`ROLLBACK` framing and decodes all 1,000 rows directly from PG v3 binary wire frames into `__slots__` objects — keeping peak Python heap and client CPU lean while beating `Oxyde`, `SQLDataclass`, `SQLAlchemy 2`, `SQLModel`, and `Django ORM` across networked latencies (`1 ms/RTT` One-Zone and `10 ms/RTT` Remote).

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code distinct_on_latest -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 8 · M:N Pydantic DTO](nested-m2m-api.md) | [10 · Nested JSON API →](nested-json-api.md) |
<!-- /dorm:nav -->
