# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18+ + Python 3.15+ + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, SQLDataclass, Django, Tortoise, Piccolo, or Peewee — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, SQL plan hygiene, and zero-copy analytics — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and **🦀 Ferris' basement** deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 8 ORMs runs in a clean Python process so native physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`, `Tortoise.init`, Peewee `DatabaseProxy`, `SQLDataclass.bind`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->5.7%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own idiomatic ORM query builder (using minimal `set_config` calls only where an ORM lacks a typed RLS helper, and library-safe batch chunking where required) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 2,000 JSON · 200×10 split/nested · 20,000 Polars · 1,000u+1,000i merge · 20×25 RLS · 10,000 DuckDB Reverse ETL · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.96.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **SQLDataclass** `0.4.3` (psycopg3 (sync)) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-12-06T15:49:31+00:00` · rev `pylynzoozsvs/b90d919601ad`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pg.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **4.3M** (2.7M + 1.6M) | 5.2M (SQLDataclass) | 1.2× |
| [2. Bulk Insert (10k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **236.9M** (111.6M + 125.4M) | 676.0M (SQLAlchemy 2) | 2.9× |
| [3. OLTP Read (10k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **69.9M** (41.5M + 28.4M) | 165.9M (SQLDataclass) | 2.4× |
| [4. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **20.3M** (7.4M + 13.0M) | 90.9M (SQLDataclass) | 4.5× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **2** vs 2 | **37.5M** (24.6M + 13.0M) | 82.5M (SQLDataclass) | 2.2× |
| [6a. PG → Polars (50k)](../docs/benchmarks/arrow-polars.md) | **1** vs 1 | **217.6M** (92.3M + 125.3M) | 749.3M (Django ORM) | 3.4× |
| [6b. Polars → PG (50k)](../docs/benchmarks/arrow-polars.md) | **2** vs 3 | **396.1M** (103.3M + 292.7M) | 3.04B (SQLModel) | 7.7× |
| [7. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 4 | **217.2M** (49.9M + 167.3M) | 532.6M (SQLAlchemy 2) | 2.5× |
| [8. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **5.7M** (3.8M + 1.9M) | 6.7M (SQLDataclass) | 1.2× |
| [9. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **19.9M** (8.2M + 11.6M) | 79.9M (Piccolo ORM) | 4.0× |
| [10. Reverse ETL DuckDB (20k)](../docs/benchmarks/reverse-etl-duckdb.md) | **5** vs 4 | **266.6M** (185.9M + 80.7M) | 578.2M (Django ORM) | 2.2× |
| [11. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **50.7M** (31.1M + 19.6M) | 146.1M (Django ORM) | 2.9× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **4.3M** (2.7M + 1.6M) | 0.17 ms | 502 B / 495 B | 1.67 ms (IQR 0.49) |
| SQLDataclass | **4** | **5.2M** (1.9M + 3.3M) | 0.13 ms | 603 B / 209 B | 2.58 ms (IQR 0.34) |
| Peewee | **4** | **5.3M** (1.9M + 3.4M) | 0.12 ms | 766 B / 240 B | 2.20 ms (IQR 0.54) |
| Django ORM | **4** | **6.1M** (2.4M + 3.7M) | 0.09 ms | 589 B / 220 B | 2.66 ms (IQR 0.31) |
| SQLAlchemy 2 | **4** | **7.3M** (3.9M + 3.5M) | 0.14 ms | 395 B / 201 B | 3.46 ms (IQR 1.11) |
| SQLModel | **4** | **10.7M** (4.4M + 6.3M) | 0.13 ms | 395 B / 201 B | 3.40 ms (IQR 0.32) |
| Tortoise ORM | **5** | **5.5M** (1.7M + 3.8M) | 0.14 ms | 551 B / 322 B | 2.65 ms (IQR 0.27) |
| Piccolo ORM | **5** | **6.5M** (2.5M + 4.0M) | 0.14 ms | 467 B / 291 B | 3.17 ms (IQR 0.55) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->4.3M<!-- /dorm:benchval -->` instr) retires slightly more client instructions than Tortoise (`<!-- dorm:benchval pipeline_tx.tortoise.instr -->1.7M<!-- /dorm:benchval -->`) and Peewee (`<!-- dorm:benchval pipeline_tx.peewee.instr -->1.9M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->2.7M<!-- /dorm:benchval -->` instr** — beating every peer on CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–5<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **236.9M** (111.6M + 125.4M) | 1 | 7.70 ms | 264.3 KiB | 1 / 1 | 18.49 ms |
| SQLAlchemy 2 | **676.0M** (393.8M + 282.2M) | 3 | 11.27 ms | 528.0 KiB | 1 / 5 | 48.04 ms |
| SQLModel | **702.0M** (389.9M + 312.1M) | 3 | 11.06 ms | 528.0 KiB | 1 / 5 | 47.47 ms |
| Tortoise ORM | **1.01B** (684.1M + 329.5M) | 4 | 12.90 ms | 523.2 KiB | 1 / 5 | 71.55 ms |
| SQLDataclass | **1.14B** (559.6M + 584.0M) | 3 | 26.30 ms | 459.1 KiB | 1 / 5 | 75.41 ms |
| Django ORM | **1.21B** (1.05B + 158.4M) | 3 | 10.97 ms | 253.2 KiB | 5 / 5 | 82.92 ms |
| Peewee | **1.53B** (1.16B + 371.4M) | 3 | 9.18 ms | 565.6 KiB | 5 / 5 | 115.0 ms |
| Piccolo ORM | **2.26B** (1.87B + 392.3M) | 4 | 9.51 ms | 522.3 KiB | 5 / 5 | 156.3 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **69.9M** (41.5M + 28.4M) | 441 B | 2.63 MiB | 1 | 1.94 ms | 5.72 ms |
| SQLDataclass | **165.9M** (130.1M + 35.9M) | 361 B | 1.73 MiB | 3 | 2.53 ms | 12.15 ms |
| Django ORM | **249.8M** (214.4M + 35.4M) | 549 B | 2.94 MiB | 1 | 3.74 ms | 17.51 ms |
| SQLAlchemy 2 | **291.0M** (260.9M + 30.1M) | 1914 B | 9.84 MiB | 3 | 3.28 ms | 22.73 ms |
| Peewee | **303.0M** (269.9M + 33.1M) | 921 B | 4.43 MiB | 1 | 2.49 ms | 20.59 ms |
| SQLModel | **337.9M** (307.4M + 30.5M) | 2113 B | 10.94 MiB | 3 | 1.93 ms | 25.88 ms |
| Tortoise ORM | **396.3M** (364.5M + 31.8M) | 570 B | 3.09 MiB | 2 | 2.19 ms | 25.88 ms |
| Piccolo ORM | **421.8M** (391.2M + 30.6M) | 558 B | 4.14 MiB | 2 | 2.17 ms | 24.80 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **20.3M** (7.4M + 13.0M) | 787.5 KiB | 1 | 1.05 ms | 2.49 ms |
| SQLDataclass | **90.9M** (73.8M + 17.1M) | 939.8 KiB | 3 | 1.23 ms | 7.50 ms |
| Django ORM | **97.3M** (81.7M + 15.7M) | 1.77 MiB | 1 | 1.80 ms | 7.48 ms |
| Peewee | **104.9M** (89.8M + 15.0M) | 1.55 MiB | 1 | 1.22 ms | 7.30 ms |
| Piccolo ORM | **108.4M** (94.1M + 14.3M) | 1.71 MiB | 2 | 1.52 ms | 7.77 ms |
| Tortoise ORM | **124.6M** (110.3M + 14.2M) | 1.69 MiB | 2 | 1.04 ms | 8.82 ms |
| SQLAlchemy 2 | **135.6M** (121.3M + 14.3M) | 3.96 MiB | 3 | 2.37 ms | 12.66 ms |
| SQLModel | **160.3M** (146.0M + 14.3M) | 4.42 MiB | 3 | 0.99 ms | 13.85 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **37.5M** (24.6M + 13.0M) | 2 | 1.22 MiB | 0.81 ms | 4.50 ms |
| SQLDataclass | **82.5M** (65.2M + 17.3M) | 4 | 818.0 KiB | 0.80 ms | 7.74 ms |
| SQLAlchemy 2 | **136.2M** (121.7M + 14.5M) | 4 | 4.37 MiB | 0.83 ms | 13.26 ms |
| Peewee | **140.5M** (126.4M + 14.1M) | 2 | 1.92 MiB | 0.95 ms | 10.91 ms |
| Tortoise ORM | **143.0M** (127.9M + 15.0M) | 4 | 1.09 MiB | 1.38 ms | 10.95 ms |
| SQLModel | **157.2M** (142.2M + 15.0M) | 4 | 4.87 MiB | 1.26 ms | 14.33 ms |
| Django ORM | **181.2M** (165.6M + 15.5M) | 2 | 2.21 MiB | 0.82 ms | 12.78 ms |
| Piccolo ORM | **189.5M** (174.5M + 14.9M) | 4 | 1.39 MiB | 0.79 ms | 13.47 ms |
<!-- /dorm:bench -->

### 6. PostgreSQL ↔ Polars Bridge (`arrow_polars`)

![PostgreSQL to Polars export and ingest CPU instructions](../docs/assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Exp Instr (C + PG) | Exp Peak Py | Exp RTTs | Ing Instr (C + PG) | Ing Peak Py | Ing RTTs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **217.6M** (92.3M + 125.3M) | 538.0 KiB | 1 | **396.1M** (103.3M + 292.7M) | 535.8 KiB | 2 |
| Django ORM | **749.3M** (609.0M + 140.3M) | 12.56 MiB | 1 | **5.12B** (4.53B + 586.3M) | 17.45 MiB | 3 |
| Piccolo ORM | **862.2M** (738.8M + 123.3M) | 12.77 MiB | 2 | **9.46B** (7.90B + 1.56B) | 20.26 MiB | 7 |
| SQLDataclass | **898.8M** (757.6M + 141.2M) | 7.47 MiB | 3 | **4.93B** (2.70B + 2.23B) | 14.21 MiB | 4 |
| Peewee | **936.6M** (803.8M + 132.8M) | 10.64 MiB | 1 | **5.92B** (5.11B + 810.7M) | 29.18 MiB | 4 |
| SQLAlchemy 2 | **1.06B** (941.9M + 117.3M) | 12.62 MiB | 3 | **3.05B** (1.95B + 1.10B) | 18.73 MiB | 4 |
| Tortoise ORM | **1.09B** (961.7M + 124.8M) | 13.29 MiB | 2 | **4.40B** (3.12B + 1.28B) | 12.32 MiB | 4 |
| SQLModel | **2.22B** (2.10B + 119.3M) | 44.50 MiB | 3 | **3.04B** (1.94B + 1.10B) | 18.73 MiB | 4 |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **217.2M** (49.9M + 167.3M) | 1.29 MiB | 13.67 ms | 127.9 KiB / 107.8 KiB | 21.77 ms |
| SQLAlchemy 2 | **5** | **532.6M** (303.3M + 229.4M) | 3.94 MiB | 16.13 ms | 259.7 KiB / 112.3 KiB | 54.85 ms |
| SQLModel | **5** | **544.5M** (317.0M + 227.5M) | 4.15 MiB | 16.23 ms | 259.7 KiB / 112.3 KiB | 55.14 ms |
| Peewee | **7** | **851.5M** (647.7M + 203.9M) | 3.33 MiB | 16.01 ms | 304.7 KiB / 82.0 KiB | 71.10 ms |
| Piccolo ORM | **6** | **1.08B** (757.5M + 317.9M) | 2.64 MiB | 26.85 ms | 240.6 KiB / 141.8 KiB | 90.51 ms |
| Tortoise ORM | **7** | **1.13B** (795.4M + 333.8M) | 3.86 MiB | 15.94 ms | 459.2 KiB / 147.6 KiB | 95.94 ms |
| SQLDataclass | **4** | **1.50B** (1.24B + 268.4M) | 8.04 MiB | 12.90 ms | 325.8 KiB / 30.2 KiB | 112.4 ms |
| Django ORM | **6** | **2.90B** (2.60B + 297.7M) | 7.92 MiB | 20.72 ms | 262.0 KiB / 82.0 KiB | 222.9 ms |
<!-- /dorm:bench -->

### 8. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **5.7M** (3.8M + 1.9M) | 0.09 ms | 351 B / 1.7 KiB | 1.95 ms |
| Peewee | **5** | **8.5M** (3.2M + 5.3M) | 0.12 ms | 607 B / 1.7 KiB | 3.36 ms |
| SQLAlchemy 2 | **5** | **9.9M** (6.0M + 3.9M) | 0.11 ms | 287 B / 1.7 KiB | 3.83 ms |
| SQLModel | **5** | **10.2M** (6.1M + 4.1M) | 0.10 ms | 287 B / 1.7 KiB | 3.97 ms |
| SQLDataclass | **6** | **6.7M** (2.7M + 4.0M) | 0.10 ms | 575 B / 1.7 KiB | 3.27 ms |
| Piccolo ORM | **6** | **7.7M** (3.3M + 4.3M) | 0.11 ms | 316 B / 1.8 KiB | 3.17 ms |
| Django ORM | **6** | **9.1M** (4.0M + 5.1M) | 0.12 ms | 686 B / 1.8 KiB | 3.85 ms |
| Tortoise ORM | **7** | **9.7M** (4.6M + 5.2M) | 0.16 ms | 398 B / 1.9 KiB | 3.89 ms |
<!-- /dorm:bench -->

### 9. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **19.9M** (8.2M + 11.6M) | 768.8 KiB | **1** | 0.73 ms | 2.13 ms |
| Piccolo ORM | **79.9M** (63.9M + 16.0M) | 1.54 MiB | **4** | 1.37 ms | 6.91 ms |
| SQLDataclass | **97.1M** (79.8M + 17.3M) | 983.4 KiB | **4** | 0.78 ms | 8.64 ms |
| SQLAlchemy 2 | **150.1M** (135.6M + 14.4M) | 4.42 MiB | **4** | 1.67 ms | 15.51 ms |
| Tortoise ORM | **168.9M** (154.5M + 14.4M) | 2.07 MiB | **4** | 0.81 ms | 12.80 ms |
| SQLModel | **170.7M** (156.5M + 14.2M) | 4.95 MiB | **4** | 0.77 ms | 15.05 ms |
| Peewee | **178.3M** (161.9M + 16.4M) | 2.85 MiB | **2** | 1.12 ms | 12.84 ms |
| Django ORM | **211.9M** (193.0M + 18.9M) | 3.12 MiB | **2** | 0.83 ms | 14.87 ms |
<!-- /dorm:bench -->

### 10. Reverse ETL via DuckDB (`reverse_etl_duckdb`)

![Reverse ETL via DuckDB CPU instructions](../docs/assets/art/diagrams/bench-reverse-etl.svg)

<!-- dorm:bench reverse_etl_duckdb -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **266.6M** (185.9M + 80.7M) | 606.2 KiB | 5 | 8.33 ms | 26.07 ms |
| Django ORM | **578.2M** (483.2M + 95.0M) | 6.27 MiB | 5 | 8.74 ms | 48.22 ms |
| Piccolo ORM | **653.2M** (565.8M + 87.4M) | 6.39 MiB | 6 | 9.21 ms | 49.94 ms |
| Peewee | **682.6M** (584.8M + 97.8M) | 5.31 MiB | 4 | 10.23 ms | 57.91 ms |
| SQLDataclass | **735.4M** (628.5M + 107.0M) | 3.72 MiB | 8 | 7.92 ms | 59.99 ms |
| Tortoise ORM | **742.1M** (647.8M + 94.3M) | 6.90 MiB | 7 | 7.68 ms | 57.91 ms |
| SQLAlchemy 2 | **825.9M** (741.1M + 84.8M) | 6.51 MiB | 6 | 11.50 ms | 70.33 ms |
| SQLModel | **1.41B** (1.32B + 87.2M) | 22.52 MiB | 6 | 10.58 ms | 111.2 ms |
<!-- /dorm:bench -->

### 11. Deep 7-Table Stay Graph (`deep_join_graph`)

![Deep 7-table stay graph CPU instructions and RTTs](../docs/assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **50.7M** (31.1M + 19.6M) | 2.9 KiB | 2 | 0 | 1.58 ms | 5.88 ms |
| Django ORM | **146.1M** (121.2M + 24.9M) | 6.8 KiB | 3 | 6 | 1.12 ms | 12.88 ms |
| SQLAlchemy 2 | **151.6M** (119.7M + 31.9M) | 17.1 KiB | 5 | 0 | 2.09 ms | 16.89 ms |
| Peewee | **156.9M** (118.9M + 38.1M) | 9.6 KiB | 3 | 6 | 2.35 ms | 14.12 ms |
| SQLDataclass | **160.1M** (110.2M + 49.9M) | 2.5 KiB | 8 | 8 | 2.00 ms | 17.56 ms |
| Tortoise ORM | **166.6M** (139.0M + 27.6M) | 5.8 KiB | 6 | 3 | 1.62 ms | 13.75 ms |
| SQLModel | **170.3M** (137.9M + 32.4M) | 19.2 KiB | 5 | 0 | 1.87 ms | 18.37 ms |
| Piccolo ORM | **251.3M** (222.3M + 29.1M) | 4.0 KiB | 8 | 0 | 1.49 ms | 20.75 ms |
<!-- /dorm:bench -->

## Adapters

Every adapter lives in [`bench/adapters/`](./adapters/__init__.py) and implements the shared [`OrmAdapter`](./base.py) contract (8 ORMs total):

- [`pgdorm_adapter.py`](./adapters/pgdorm_adapter.py) — `pgdorm` (`pgdorm-wire` Rust binary client)
- [`sqlalchemy_adapter.py`](./adapters/sqlalchemy_adapter.py) — SQLAlchemy 2 (`asyncio` + `asyncpg`)
- [`sqlmodel_adapter.py`](./adapters/sqlmodel_adapter.py) — SQLModel (`asyncio` + `asyncpg`)
- [`sqldataclass_adapter.py`](./adapters/sqldataclass_adapter.py) — SQLDataclass (`psycopg` v3, sync)
- [`django_adapter.py`](./adapters/django_adapter.py) — Django ORM (`psycopg` v3, persistent connection)
- [`tortoise_adapter.py`](./adapters/tortoise_adapter.py) — Tortoise ORM (`asyncpg`)
- [`piccolo_adapter.py`](./adapters/piccolo_adapter.py) — Piccolo ORM (`asyncpg`)
- [`peewee_adapter.py`](./adapters/peewee_adapter.py) — Peewee (`psycopg` v3)

## Reproducing Locally

Requires **Python 3.15+** and **PostgreSQL 18+** (tested on PostgreSQL 18 and 19).

```bash
# 1. Install the optional `bench` dependency group and build `pgdorm` in --release mode
uv sync --group dev --group docs --group bench
uv run --no-sync maturin develop --release

# 2. Quick smoke test (~20s across all 8 ORMs and 11 scenarios using testcontainers postgres:18-alpine)
uv run --no-sync python -m bench.run --scale quick

# 3. Full benchmark run (writes bench/results.json)
uv run --no-sync python -m bench.run --scale full --output bench/results.json

# 4. Run the deterministic regression gate (0-flakiness __slots__, 1-RTT, Arrow heap)
uv run --no-sync python -m bench.check

# 5. Regenerate SVG charts, tables in bench/README.md & docs/benchmarks/index.md, and verify
uv run --no-sync python tools/docsgen sync
uv run --no-sync python tools/docsgen check
```

Pass `--dsn postgresql://...` to target an existing PostgreSQL instance, or `--adapters pgdorm,sqlalchemy --scenarios pipeline_tx,bulk_read_oltp` to run a subset.
