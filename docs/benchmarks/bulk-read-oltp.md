# 4 · Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 1 · First Check-In](../story/01_hello_dorm.md)

Hydrate **5,000 typed ORM model instances** in deterministic order. No pipelining, no wire JSON shortcuts — pure PostgreSQL binary wire decoding straight into Python `__slots__` models (`pgdorm`) versus peer ORM hydration and identity-map/session machinery.

## Chart & metrics

![Bulk OLTP read CPU instructions and retained memory per row chart](../assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **104.9M** (75.6M + 29.3M) | 388 B | 1.86 MiB | 1 | 2.03 ms | 6.70 ms |
| Django ORM | **231.9M** (195.8M + 36.1M) | 549 B | 2.94 MiB | 1 | 4.04 ms | 17.30 ms |
| Oxyde | **273.2M** (183.9M + 89.3M) | 1435 B | 8.71 MiB | 2 | 1.98 ms | 13.61 ms |
| SQLModel | **297.9M** (269.9M + 28.0M) | 1695 B | 8.70 MiB | 1 | 4.16 ms | 27.04 ms |
| Iceaxe | **318.8M** (135.1M + 183.7M) | 1283 B | 6.12 MiB | 1 | 1.80 ms | 10.28 ms |
| SQLAlchemy 2 | **391.0M** (232.1M + 158.9M) | 1934 B | 9.84 MiB | 1 | 2.84 ms | 18.47 ms |
| SQLDataclass | **391.7M** (194.7M + 197.1M) | 476 B | 2.42 MiB | 1 | 1.85 ms | 18.07 ms |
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
