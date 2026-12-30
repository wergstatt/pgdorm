# 2 · Bulk Insert & Plan Hygiene (`bulk_insert`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Insert **5,000 rows** with mixed types (`TEXT`, `INT4`, `NUMERIC(12,2)`, `BOOLEAN`, `TIMESTAMPTZ`), then audit distinct SQL shapes sent across **5 varying batch sizes** (`10, 37, 100, 250, 500`) and **5 varying `IN` / `= ANY($1)` list lengths** (`3, 17, 50, 120, 300`). `pgdorm` compiles bulk `insert()` to `UNNEST(...) WITH ORDINALITY` and `in_any()` to `= ANY($1)` so PostgreSQL parses, plans, and caches one prepared statement regardless of cardinality.

## Chart & metrics

![Bulk insert CPU instructions and SQL plan shapes chart](../assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **324.2M** (154.8M + 169.4M) | 1 | 12.51 ms | 264.4 KiB | 1 / 1 | 24.84 ms |
| SQLAlchemy 2 | **361.5M** (188.7M + 172.8M) | 1 | 11.10 ms | 264.5 KiB | 1 / 1 | 27.61 ms |
| SQLModel | **362.5M** (189.4M + 173.1M) | 1 | 11.13 ms | 264.5 KiB | 1 / 1 | 27.93 ms |
| SQLDataclass | **377.7M** (188.4M + 189.3M) | 1 | 11.87 ms | 264.5 KiB | 1 / 1 | 28.06 ms |
| Oxyde | **1.04B** (794.3M + 244.1M) | 4 | 14.65 ms | 283.8 KiB | 5 / 5 | 72.91 ms |
| Django ORM | **1.24B** (1.04B + 199.8M) | 1 | 12.59 ms | 253.2 KiB | 1 / 5 | 82.17 ms |
| Iceaxe | **2.15B** (1.75B + 398.4M) | 3 | 17.34 ms | 523.1 KiB | 1 / 1 | 147.8 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why `1` SQL shape protects prepared statements and plan caches**
>
> Multi-row `VALUES ($1..$5), ($6..$10), ...` and variable-length `WHERE code IN ($1, ..., $N)` emit a different SQL text for every distinct batch or list length — forcing auto-preparing drivers to parse and cache a separate prepared statement per length, splitting query logs, and creating separate `pg_stat_statements` entries for multi-row inserts. `SQLAlchemy 2`, `SQLModel`, `SQLDataclass`, and `Iceaxe` reach `1 / 1` shapes here by explicitly opting into `func.unnest()` / pipelined `executemany` and `= ANY($1)`, and Django 6.1+ emits `1` insert shape via `UNNEST` with `server_side_binding=True` (while still emitting `5` distinct `IN` shapes; `Oxyde` emits `5 / 5`). With binary `UNNEST` and `= ANY($1)` parameters enforced unconditionally by the compiler, `pgdorm` guarantees **1 insert shape** and **1 lookup shape** by default while retiring the **fewest total CPU instructions (`324.7M`)** and fastest localhost wall time (`24.73 ms`).

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code bulk_insert -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 1 · Multi-Stmt Tx](pipeline-tx.md) | [3 · Bulk Update →](bulk-update.md) |
<!-- /dorm:nav -->
