# 4 · Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 1 · First Check-In](../story/01_hello_dorm.md)

Hydrate **5,000 typed ORM model instances** in deterministic order. No pipelining, no wire JSON shortcuts — pure PostgreSQL binary wire decoding straight into Python `__slots__` models (`pgdorm`) versus peer ORM hydration and identity-map/session machinery.

## Chart & metrics

![Bulk OLTP read CPU instructions and retained memory per row chart](../assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Iceaxe | **163.8M** (134.8M + 29.0M) | 1275 B | 6.08 MiB | 1 | 1.90 ms | 9.90 ms |
| **pgdorm** | **188.0M** (158.5M + 29.5M) | 389 B | 1.86 MiB | 1 | 2.05 ms | 11.66 ms |
| Oxyde | **212.1M** (182.7M + 29.4M) | 1435 B | 8.71 MiB | 2 | 2.07 ms | 13.68 ms |
| Django ORM | **230.6M** (194.9M + 35.7M) | 549 B | 2.94 MiB | 1 | 2.68 ms | 15.35 ms |
| SQLAlchemy 2 | **261.6M** (231.0M + 30.6M) | 1880 B | 9.83 MiB | 3 | 2.05 ms | 19.05 ms |
| SQLModel | **309.4M** (278.8M + 30.6M) | 2133 B | 10.98 MiB | 3 | 2.00 ms | 23.21 ms |
| SQLDataclass | **360.1M** (330.5M + 29.6M) | 456 B | 2.54 MiB | 3 | 2.00 ms | 26.45 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why some peers need 3 RTTs for one `SELECT`**
>
> Watching the raw PostgreSQL v3 wire caught a real-world protocol cost you never see in SQL logs:
>
> - **SQLAlchemy 2 & SQLModel (`3 RTTs`)**: `AsyncSession` implicitly issues `BEGIN` before the first `SELECT` and `ROLLBACK` on session close unless explicitly placed in `AUTOCOMMIT` mode.
> - **`pgdorm` (`1 RTT`)** keeps pooled connections clean **by construction**: no raw SQL execution, no session-mutating functions in `pgd.func()`, transaction-scoped `local_settings=`, and immediate discard of non-idle connections on drop — so idle checkouts never pay an extra `BEGIN`/`ROLLBACK` or `RESET ALL` round trip.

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
