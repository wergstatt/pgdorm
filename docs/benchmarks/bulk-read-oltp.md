# 4 · Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 1 · First Check-In](../story/01_hello_dorm.md)

Hydrate **5,000 typed ORM model instances** in deterministic order. No pipelining, no wire JSON shortcuts — pure PostgreSQL binary wire decoding straight into Python `__slots__` models (`pgdorm`) versus peer ORM hydration and identity-map/session machinery.

## Chart & metrics

![Bulk OLTP read CPU instructions and retained memory per row chart](../assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **163.8M** (134.0M + 29.8M) | 389 B | 1.86 MiB | 1 | 2.10 ms | 10.15 ms |
| Iceaxe | **164.4M** (134.9M + 29.6M) | 1275 B | 6.08 MiB | 1 | 3.24 ms | 10.30 ms |
| Oxyde | **212.9M** (183.2M + 29.7M) | 1435 B | 8.71 MiB | 2 | 2.13 ms | 13.94 ms |
| SQLDataclass | **222.3M** (193.5M + 28.7M) | 474 B | 2.42 MiB | 1 | 1.98 ms | 14.53 ms |
| Django ORM | **235.0M** (199.9M + 35.1M) | 549 B | 2.94 MiB | 1 | 2.76 ms | 16.20 ms |
| SQLAlchemy 2 | **253.7M** (223.8M + 29.9M) | 1458 B | 7.57 MiB | 1 | 2.21 ms | 17.78 ms |
| SQLModel | **299.0M** (269.4M + 29.6M) | 1700 B | 8.72 MiB | 1 | 2.12 ms | 21.83 ms |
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
