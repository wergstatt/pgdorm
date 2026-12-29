# 11 · Native Binary COPY Ingest (`copy_ingest`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Ingest **20,000 typed event rows** into `door_event`. `pgdorm` streams PostgreSQL's native binary `COPY FROM STDIN (FORMAT binary)` protocol directly over `psycopg` via a single line: `await pool.copy_in(DoorEvent, rows, by_name=True)`. `SQLDataclass`, `SQLModel`, and `SQLAlchemy 2` avoid the 65,535-parameter limit by passing five columnar arrays to a single 1-RTT `INSERT ... SELECT FROM func.unnest(...)` statement (`1.47B` total instr), while `Django ORM` (`4` RTTs), `Oxyde` (`5` RTTs), and `Iceaxe` (`6` RTTs) chunk multi-row `INSERT` batches (`4.12B–8.67B` total instr).

## Chart & metrics

![Native binary COPY ingest benchmark chart](../assets/art/diagrams/bench-copy-ingest.svg)

<!-- dorm:bench copy_ingest -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **1** | **1.47B** (751.2M + 719.7M) | 3.69 MiB | 47.51 ms | 1.03 MiB / 31 B | 107.2 ms |
| SQLModel | **1** | **1.47B** (752.7M + 720.1M) | 3.69 MiB | 46.65 ms | 1.03 MiB / 31 B | 108.2 ms |
| SQLAlchemy 2 | **1** | **1.47B** (752.5M + 721.4M) | 3.69 MiB | 47.00 ms | 1.03 MiB / 31 B | 109.2 ms |
| **pgdorm** | **2** | **994.0M** (434.9M + 559.2M) | 3.75 MiB | 44.51 ms | 1.07 MiB / 40 B | 58.85 ms |
| Django ORM | **4** | **5.04B** (4.21B + 830.0M) | 10.11 MiB | 59.43 ms | 1.00 MiB / 332.2 KiB | 341.9 ms |
| Oxyde | **5** | **4.12B** (3.17B + 949.9M) | 33.75 MiB | 59.58 ms | 1.11 MiB / 371.2 KiB | 283.6 ms |
| Iceaxe | **6** | **8.67B** (7.01B + 1.65B) | 25.08 MiB | 79.51 ms | 2.06 MiB / 781.3 KiB | 610.8 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why binary `COPY` beats even 1-RTT `UNNEST` `INSERT`**
>
> PostgreSQL's binary `COPY` protocol requires a 2-RTT handshake (`CopyInResponse` + `CommandComplete`, vs `1` RTT for `AUTOCOMMIT` `UNNEST` `INSERT` in `SQLDataclass`/`SQLAlchemy 2`/`SQLModel`, and `3.75 MiB` vs `3.69 MiB` Peak Py), yet bypassing SQL parsing, executor `UNNEST` projection, and array binding still cuts **total CPU by 1.5×** (`994.0M` vs `1.47B` instr) and **localhost wall time by ~1.8×** (`58.85 ms` vs `107.2–109.2 ms`) against the fastest `UNNEST` peers — and **4.1×–8.7× CPU** against chunked `Oxyde`/`Django ORM`/`Iceaxe`, beating every contender across `0 ms`, `1 ms/RTT`, and `10 ms/RTT` in **one line of Python**.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code copy_ingest -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 10 · Nested JSON API](nested-json-api.md) | [12 · Nightly Merge →](staging-merge.md) |
<!-- /dorm:nav -->
