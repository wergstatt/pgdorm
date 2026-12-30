# 9 · Latest per Group — DISTINCT ON (`distinct_on_latest`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 5 · Group Bookings & Folios](../story/05_joins_and_folios.md)

Fetch the **latest active tariff quote for each of 1,000 sites** across **20,000 historical rows** (`SELECT DISTINCT ON (site_num) ... ORDER BY site_num ASC, effective_at DESC`), returning 1,000 full typed ORM model instances in order. Six of the seven contenders emit PostgreSQL's native `DISTINCT ON` query through their typed ORM/Core builder in **1 RTT** (`Oxyde` `0.9.0` lacks a Python `DISTINCT ON` builder API and retains a pre-existing `execute_raw` fallback across `2` RTTs), making this a clean apples-to-apples test of PostgreSQL's top-1-per-group primitive combined with binary decoding and slotted hydration.

## Chart & metrics

![Latest per group DISTINCT ON benchmark chart](../assets/art/diagrams/bench-distinct-on.svg)

<!-- dorm:bench distinct_on_latest -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **57.3M** (14.8M + 42.5M) | 297.3 KiB | 2.94 ms | 43 B / 53.9 KiB | 4.39 ms |
| Iceaxe | **1** | **66.3M** (23.5M + 42.8M) | 769.9 KiB | 2.98 ms | 51 B / 53.7 KiB | 4.64 ms |
| SQLDataclass | **1** | **76.7M** (33.8M + 42.9M) | 354.2 KiB | 2.85 ms | 52 B / 53.7 KiB | 5.40 ms |
| Django ORM | **1** | **80.4M** (36.3M + 44.1M) | 507.6 KiB | 3.16 ms | 269 B / 57.0 KiB | 6.18 ms |
| SQLModel | **1** | **91.3M** (48.4M + 42.9M) | 1.60 MiB | 2.92 ms | 52 B / 53.7 KiB | 6.73 ms |
| SQLAlchemy 2 | **1** | **95.1M** (41.6M + 53.5M) | 1.82 MiB | 2.97 ms | 52 B / 53.7 KiB | 6.45 ms |
| Oxyde | **2** | **83.3M** (39.4M + 43.9M) | 1.01 MiB | 2.99 ms | 52 B / 57.7 KiB | 5.69 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Native `DISTINCT ON` + binary decoding into `__slots__`**
>
> All 7 Python ORMs execute the same PostgreSQL `SELECT DISTINCT ON (site_num)` plan against the composite `(site_num, effective_at)` index (`pgdorm`, `SQLDataclass`, `SQLAlchemy 2`, `SQLModel`, `Iceaxe`, and `Django ORM` via typed builders in **1 RTT**; `Oxyde` `0.9.0` via a pre-existing `execute_raw` fallback in **2 RTTs**). `pgdorm` decodes all 1,000 rows directly from PG v3 binary wire frames into `__slots__` objects — achieving the **lowest Peak Python heap (`301.1 KiB`)**, staying within ~3% of Cython-compiled `Iceaxe` on total CPU (`68.5M` vs `66.4M`), and beating `SQLDataclass`, `SQLAlchemy 2`, `SQLModel`, `Django ORM`, and `Oxyde` across every latency tier.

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
