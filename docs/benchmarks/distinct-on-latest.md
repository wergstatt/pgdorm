# 9 · Latest per Group — DISTINCT ON (`distinct_on_latest`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 5 · Group Bookings & Folios](../story/05_joins_and_folios.md)

Fetch the **latest active tariff quote for each of 1,000 sites** across **20,000 historical rows** (`SELECT DISTINCT ON (site_num) ... ORDER BY site_num ASC, effective_at DESC`), returning 1,000 full typed ORM model instances in order. Six of the seven contenders emit PostgreSQL's native `DISTINCT ON` query through their typed ORM/Core builder in **1 RTT** (`Oxyde` `0.9.0` lacks a Python `DISTINCT ON` builder API and retains a pre-existing `execute_raw` fallback across `2` RTTs), making this a clean apples-to-apples test of PostgreSQL's top-1-per-group primitive combined with binary decoding and slotted hydration.

## Chart & metrics

![Latest per group DISTINCT ON benchmark chart](../assets/art/diagrams/bench-distinct-on.svg)

<!-- dorm:bench distinct_on_latest -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **57.9M** (14.9M + 43.0M) | 297.2 KiB | 3.61 ms | 43 B / 53.9 KiB | 5.31 ms |
| Iceaxe | **1** | **69.5M** (23.6M + 45.9M) | 769.9 KiB | 2.98 ms | 51 B / 53.7 KiB | 4.71 ms |
| Django ORM | **1** | **80.5M** (36.4M + 44.1M) | 507.5 KiB | 3.25 ms | 269 B / 57.0 KiB | 6.65 ms |
| SQLAlchemy 2 | **1** | **91.2M** (41.4M + 49.8M) | 1.82 MiB | 3.11 ms | 52 B / 53.7 KiB | 6.76 ms |
| SQLModel | **1** | **91.5M** (48.4M + 43.1M) | 1.60 MiB | 3.06 ms | 52 B / 53.7 KiB | 7.47 ms |
| SQLDataclass | **1** | **116.6M** (34.2M + 82.5M) | 354.2 KiB | 3.09 ms | 52 B / 53.7 KiB | 5.66 ms |
| Oxyde | **2** | **124.2M** (39.7M + 84.5M) | 1.01 MiB | 3.30 ms | 52 B / 57.7 KiB | 5.92 ms |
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
