# 4 · Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 1 · First Check-In](../story/01_hello_dorm.md)

Hydrate **5,000 typed ORM model instances** in deterministic order. No pipelining, no wire JSON shortcuts — pure PostgreSQL binary wire decoding straight into Python `__slots__` models (`pgdorm`) versus peer ORM hydration and identity-map/session machinery.

## Chart & metrics

![Bulk OLTP read CPU instructions and retained memory per row chart](../assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **103.9M** (75.6M + 28.4M) | 388 B | 1.86 MiB | 1 | 1.93 ms | 6.45 ms |
| Iceaxe | **164.6M** (134.9M + 29.7M) | 1282 B | 6.12 MiB | 1 | 2.00 ms | 10.21 ms |
| Oxyde | **215.0M** (183.9M + 31.1M) | 1435 B | 8.71 MiB | 2 | 3.30 ms | 13.99 ms |
| SQLDataclass | **221.7M** (193.1M + 28.6M) | 471 B | 2.40 MiB | 1 | 1.91 ms | 14.35 ms |
| Django ORM | **229.3M** (194.6M + 34.7M) | 549 B | 2.94 MiB | 1 | 2.71 ms | 15.69 ms |
| SQLAlchemy 2 | **266.2M** (236.0M + 30.2M) | 1930 B | 9.82 MiB | 1 | 3.16 ms | 19.41 ms |
| SQLModel | **298.7M** (268.8M + 29.9M) | 1696 B | 8.71 MiB | 1 | 3.02 ms | 21.77 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Clean `1 RTT` reads by default + `__slots__` memory density**
>
> Watching the raw PostgreSQL v3 wire highlights two structural costs you never see in SQL logs:
>
> - **Explicit `AUTOCOMMIT` vs implicit session transactions**: `SQLAlchemy 2`, `SQLModel`, and `SQLDataclass` reach `1 RTT` here by explicitly configuring an `AUTOCOMMIT` connection/session factory (avoiding `AsyncSession`'s default 3-RTT `BEGIN` / `SELECT` / `ROLLBACK` framing), while `Oxyde` still emits `2 RTTs`. `pgdorm` achieves **`1 RTT` by default** because pooled connections stay clean by construction — no raw SQL execution, no session-mutating functions in `pgd.func()`, transaction-scoped `local_settings=`, and immediate discard of non-idle connections on drop.
> - **Slotted binary hydration**: Even when every peer runs in `1 RTT`, `pgdorm`'s direct binary decoding into `__slots__` models achieves the **lowest total CPU (`163.8M`)**, **fastest wall time (`10.15 ms`)**, and **lowest retained heap (`389 B/row` vs `474–1,700 B/row`)** across all 7 Python ORMs.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code bulk_read_oltp -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 3 · Bulk Update](bulk-update.md) | [5 · Point Lookup →](point-lookup.md) |
<!-- /dorm:nav -->
