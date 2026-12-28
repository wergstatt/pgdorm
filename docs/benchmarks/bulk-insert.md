# 2 · Bulk Insert & Plan Hygiene (`bulk_insert`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Insert **5,000 rows** with mixed types (`TEXT`, `INT4`, `NUMERIC(12,2)`, `BOOLEAN`, `TIMESTAMPTZ`), then audit distinct SQL shapes sent across **5 varying batch sizes** (`10, 37, 100, 250, 500`) and **5 varying `IN` / `= ANY($1)` list lengths** (`3, 17, 50, 120, 300`). `pgdorm` compiles `insert_many()` to `UNNEST(...) WITH ORDINALITY` and `in_any()` to `= ANY($1)` so PostgreSQL parses, plans, and caches one prepared statement regardless of cardinality.

## Chart & metrics

![Bulk insert CPU instructions and SQL plan shapes chart](../assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **543.6M** (356.8M + 186.9M) | 1 | 13.01 ms | 267.7 KiB | 1 / 1 | 39.63 ms |
| SQLDataclass | **635.4M** (277.9M + 357.5M) | 3 | 16.24 ms | 528.0 KiB | 1 / 5 | 47.26 ms |
| SQLAlchemy 2 | **751.8M** (396.8M + 355.1M) | 3 | 16.48 ms | 528.0 KiB | 1 / 5 | 55.81 ms |
| SQLModel | **756.6M** (396.5M + 360.0M) | 3 | 15.93 ms | 528.0 KiB | 1 / 5 | 54.29 ms |
| Oxyde | **1.02B** (790.8M + 233.4M) | 4 | 14.06 ms | 283.8 KiB | 5 / 5 | 74.07 ms |
| Django ORM | **1.26B** (1.05B + 209.4M) | 3 | 13.07 ms | 253.2 KiB | 5 / 5 | 85.23 ms |
| Iceaxe | **2.16B** (1.75B + 405.3M) | 3 | 17.45 ms | 523.1 KiB | 1 / 1 | 147.3 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why `1` SQL shape protects prepared statements and plan caches**
>
> Multi-row `VALUES ($1..$5), ($6..$10), ...` and variable-length `WHERE code IN ($1, ..., $N)` emit a different SQL text for every distinct batch or list length — forcing auto-preparing drivers to parse and cache a separate prepared statement per length, splitting query logs, and creating separate `pg_stat_statements` entries for multi-row inserts. (Django 6.1+ also uses `UNNEST` on PostgreSQL under the hood, though its client-side parameter binding still produces 5 distinct wire shapes here.) With binary `UNNEST` and `= ANY($1)` parameters, `pgdorm` guarantees **1 insert shape** and **1 lookup shape** at the protocol level across every batch and list size.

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
