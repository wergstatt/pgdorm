# 11 · Native Binary COPY Ingest (`copy_ingest`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Ingest **20,000 typed event rows** into `door_event`. `pgdorm` streams PostgreSQL's native binary `COPY FROM STDIN (FORMAT binary)` protocol directly over `psycopg` via a single line: `await pool.copy_in(DoorEvent, rows, by_name=True)`. Peer ORMs must serialize parameters into chunked multi-row `INSERT` batches (`<= 65,535` bind parameters per statement), paying SQL parsing, planning, and dictionary allocation overhead on both client and server.

## Chart & metrics

![Native binary COPY ingest benchmark chart](../assets/art/diagrams/bench-copy-ingest.svg)

<!-- dorm:bench copy_ingest -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **2** | **998.3M** (434.8M + 563.5M) | 3.75 MiB | 45.24 ms | 1.07 MiB / 40 B | 60.74 ms |
| Django ORM | **3** | **5.10B** (4.22B + 873.8M) | 12.70 MiB | 56.97 ms | 1.00 MiB / 332.1 KiB | 346.2 ms |
| SQLDataclass | **4** | **2.51B** (1.12B + 1.39B) | 7.91 MiB | 64.46 ms | 2.08 MiB / 410.2 KiB | 179.4 ms |
| SQLModel | **4** | **2.99B** (1.58B + 1.40B) | 14.00 MiB | 67.19 ms | 2.08 MiB / 410.2 KiB | 206.9 ms |
| SQLAlchemy 2 | **4** | **3.02B** (1.58B + 1.44B) | 13.99 MiB | 64.02 ms | 2.08 MiB / 410.2 KiB | 210.6 ms |
| Oxyde | **5** | **4.14B** (3.16B + 984.5M) | 33.75 MiB | 57.11 ms | 1.11 MiB / 371.2 KiB | 296.3 ms |
| Iceaxe | **6** | **8.65B** (7.00B + 1.65B) | 25.08 MiB | 70.73 ms | 2.06 MiB / 781.3 KiB | 585.5 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why binary `COPY` beats chunked multi-row `INSERT`**
>
> PostgreSQL's binary `COPY` path bypasses the SQL parser, planner, and parameter-binding machinery entirely. Streaming binary `PGCOPY` frames over `psycopg` slashes PostgreSQL server CPU and Python peak heap across every Python peer and drops server response traffic to **40 bytes** — all in **one line of Python**.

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
