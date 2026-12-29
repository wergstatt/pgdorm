# 2 · Bulk Insert & Plan Hygiene (`bulk_insert`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Insert **5,000 rows** with mixed types (`TEXT`, `INT4`, `NUMERIC(12,2)`, `BOOLEAN`, `TIMESTAMPTZ`), then audit distinct SQL shapes sent across **5 varying batch sizes** (`10, 37, 100, 250, 500`) and **5 varying `IN` / `= ANY($1)` list lengths** (`3, 17, 50, 120, 300`). `pgdorm` compiles `insert_many()` to `UNNEST(...) WITH ORDINALITY` and `in_any()` to `= ANY($1)` so PostgreSQL parses, plans, and caches one prepared statement regardless of cardinality.

## Chart & metrics

![Bulk insert CPU instructions and SQL plan shapes chart](../assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **324.8M** (155.1M + 169.7M) | 1 | 12.09 ms | 264.4 KiB | 1 / 1 | 25.04 ms |
| SQLAlchemy 2 | **362.9M** (189.7M + 173.2M) | 1 | 11.68 ms | 264.5 KiB | 1 / 1 | 26.96 ms |
| SQLModel | **378.0M** (189.1M + 189.0M) | 1 | 11.09 ms | 264.5 KiB | 1 / 1 | 27.91 ms |
| SQLDataclass | **379.4M** (190.0M + 189.4M) | 1 | 12.48 ms | 264.5 KiB | 1 / 1 | 27.99 ms |
| Oxyde | **1.03B** (790.0M + 238.5M) | 4 | 14.46 ms | 283.8 KiB | 5 / 5 | 73.49 ms |
| Django ORM | **1.26B** (1.04B + 216.7M) | 1 | 13.61 ms | 253.2 KiB | 1 / 5 | 83.91 ms |
| Iceaxe | **2.15B** (1.75B + 402.4M) | 3 | 20.21 ms | 523.1 KiB | 1 / 1 | 154.1 ms |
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
