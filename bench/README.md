# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL + Python + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, Django, Tortoise, Piccolo, or Peewee — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, SQL plan hygiene, and zero-copy analytics — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and **🦀 Ferris' basement** deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 8 ORMs runs in a clean Python process so native physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`, `Tortoise.init`, Peewee `DatabaseProxy`, `SQLDataclass.bind`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->3.6%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own idiomatic ORM query builder (using minimal `set_config` calls only where an ORM lacks a typed RLS helper, and library-safe batch chunking where required) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 10,000 OLTP/bulk · 2,000 JSON · 200×10 split/nested · 50,000 Polars · 1,000u+1,000i merge · 20×25 RLS · 20,000 DuckDB Reverse ETL · warmup=3, repeats=11 (medians)
- **Libraries:** **pgdorm** `0.8.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **SQLDataclass** `0.4.3` (psycopg3 (sync)) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-12-02T14:11:52+00:00` · rev `tmtmknzymrxo/f246a26df86c`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pg.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **3.4M** (981k + 2.4M) | 5.2M (Peewee) | 1.5× |
| [2. Bulk Insert (10k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **465.6M** (217.1M + 248.4M) | 1.35B (SQLAlchemy 2) | 2.9× |
| [3. OLTP Read (10k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **147.1M** (86.7M + 60.4M) | 331.4M (SQLDataclass) | 2.3× |
| [4. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **21.9M** (6.3M + 15.7M) | 92.5M (SQLDataclass) | 4.2× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **2** vs 2 | **51.4M** (38.3M + 13.0M) | 82.3M (SQLDataclass) | 1.6× |
| [6a. PG → Polars (50k)](../docs/benchmarks/arrow-polars.md) | **1** vs 1 | **540.2M** (226.2M + 314.0M) | 1.88B (Django ORM) | 3.5× |
| [6b. Polars → PG (50k)](../docs/benchmarks/arrow-polars.md) | **2** vs 3 | **965.9M** (254.2M + 711.7M) | 7.66B (SQLAlchemy 2) | 7.9× |
| [7. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 4 | **214.4M** (47.4M + 166.9M) | 532.2M (SQLAlchemy 2) | 2.5× |
| [8. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **3.4M** (1.7M + 1.7M) | 7.0M (SQLDataclass) | 2.1× |
| [9. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **85.8M** (2.2M + 83.6M) | 83.3M (Piccolo ORM) | 1.0× |
| [10. Reverse ETL DuckDB (20k)](../docs/benchmarks/reverse-etl-duckdb.md) | **5** vs 4 | **395.5M** (242.1M + 153.4M) | 966.6M (Django ORM) | 2.4× |
| [11. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **51.4M** (30.9M + 20.5M) | 146.3M (SQLAlchemy 2) | 2.8× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pg.prepare()`)** | **1** | **3.4M** (981k + 2.4M) | 0.48 ms | 502 B / 495 B | 3.06 ms (IQR 0.94) |
| **pgdorm (ad-hoc AST)** | **1** | **4.7M** (2.6M + 2.1M) | 0.18 ms | 502 B / 495 B | 1.91 ms (IQR 0.66) |
| Peewee | **4** | **5.2M** (1.9M + 3.3M) | 0.14 ms | 745 B / 234 B | 2.64 ms (IQR 0.48) |
| SQLDataclass | **4** | **5.3M** (1.9M + 3.4M) | 0.13 ms | 594 B / 206 B | 2.29 ms (IQR 0.33) |
| Django ORM | **4** | **6.3M** (2.4M + 3.9M) | 0.10 ms | 568 B / 214 B | 3.29 ms (IQR 0.60) |
| SQLAlchemy 2 | **4** | **7.6M** (3.9M + 3.7M) | 0.34 ms | 395 B / 201 B | 5.27 ms (IQR 1.44) |
| SQLModel | **4** | **7.9M** (4.5M + 3.4M) | 0.15 ms | 395 B / 201 B | 3.54 ms (IQR 0.51) |
| Tortoise ORM | **5** | **5.6M** (1.7M + 3.9M) | 0.15 ms | 551 B / 322 B | 2.69 ms (IQR 0.41) |
| Piccolo ORM | **5** | **6.6M** (2.6M + 4.0M) | 0.15 ms | 467 B / 291 B | 3.55 ms (IQR 0.22) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->2.6M<!-- /dorm:benchval -->` instr) retires slightly more client instructions than Tortoise (`<!-- dorm:benchval pipeline_tx.tortoise.instr -->1.7M<!-- /dorm:benchval -->`) and Peewee (`<!-- dorm:benchval pipeline_tx.peewee.instr -->1.9M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->981k<!-- /dorm:benchval -->` instr** — beating every peer on CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–5<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **465.6M** (217.1M + 248.4M) | 1 | 15.11 ms | 528.5 KiB | 1 / 1 | 33.75 ms |
| SQLAlchemy 2 | **1.35B** (778.4M + 568.8M) | 3 | 24.00 ms | 1.03 MiB | 1 / 5 | 93.05 ms |
| SQLModel | **1.35B** (789.9M + 563.0M) | 3 | 23.38 ms | 1.03 MiB | 1 / 5 | 92.93 ms |
| Tortoise ORM | **2.04B** (1.38B + 659.2M) | 4 | 24.86 ms | 1.02 MiB | 1 / 5 | 138.2 ms |
| SQLDataclass | **2.29B** (1.17B + 1.12B) | 3 | 73.27 ms | 918.2 KiB | 1 / 5 | 174.3 ms |
| Django ORM | **2.44B** (2.12B + 318.6M) | 3 | 16.46 ms | 507.2 KiB | 5 / 5 | 164.3 ms |
| Peewee | **2.82B** (2.33B + 486.1M) | 3 | 18.38 ms | 1.12 MiB | 5 / 5 | 197.8 ms |
| Piccolo ORM | **4.50B** (3.71B + 791.6M) | 5 | 17.49 ms | 1.02 MiB | 5 / 5 | 305.6 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **147.1M** (86.7M + 60.4M) | 383 B | 3.66 MiB | 1 | 6.70 ms | 13.13 ms |
| SQLDataclass | **331.4M** (258.7M + 72.7M) | 364 B | 3.48 MiB | 3 | 8.09 ms | 25.57 ms |
| Django ORM | **503.0M** (433.6M + 69.4M) | 532 B | 5.89 MiB | 1 | 5.37 ms | 33.38 ms |
| SQLAlchemy 2 | **581.5M** (522.8M + 58.7M) | 1840 B | 19.59 MiB | 3 | 6.52 ms | 45.23 ms |
| Peewee | **603.1M** (535.7M + 67.3M) | 923 B | 8.89 MiB | 1 | 5.17 ms | 40.47 ms |
| SQLModel | **683.7M** (622.0M + 61.7M) | 2080 B | 21.88 MiB | 3 | 6.65 ms | 49.90 ms |
| Tortoise ORM | **804.6M** (741.6M + 63.0M) | 551 B | 6.40 MiB | 2 | 4.50 ms | 53.39 ms |
| Piccolo ORM | **859.2M** (796.7M + 62.5M) | 535 B | 8.45 MiB | 2 | 6.93 ms | 50.10 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pool.json()`)** | **21.9M** (6.3M + 15.7M) | 262.2 KiB | 1 | 2.09 ms | 3.19 ms |
| **pgdorm (`pool.json(mode="server")`)** | **34.8M** (904k + 33.9M) | 270.0 KiB | 1 | 5.44 ms | 6.67 ms |
| **pgdorm (`pool.all()` + Pydantic)** | **72.1M** (56.8M + 15.3M) | 981.0 KiB | 1 | 2.36 ms | 7.09 ms |
| SQLDataclass | **92.5M** (73.5M + 19.0M) | 943.7 KiB | 3 | 1.76 ms | 7.94 ms |
| Django ORM | **99.2M** (81.3M + 17.9M) | 1.78 MiB | 1 | 1.84 ms | 8.31 ms |
| Peewee | **106.9M** (89.8M + 17.1M) | 1.56 MiB | 1 | 1.67 ms | 8.13 ms |
| Piccolo ORM | **110.4M** (93.8M + 16.6M) | 1.70 MiB | 2 | 1.65 ms | 8.47 ms |
| Tortoise ORM | **127.1M** (110.2M + 16.9M) | 1.71 MiB | 2 | 1.66 ms | 9.70 ms |
| SQLAlchemy 2 | **137.0M** (120.6M + 16.4M) | 3.96 MiB | 3 | 3.07 ms | 13.69 ms |
| SQLModel | **164.8M** (147.8M + 17.0M) | 4.43 MiB | 3 | 1.48 ms | 14.83 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **51.4M** (38.3M + 13.0M) | 2 | 1006.9 KiB | 2.09 ms | 7.68 ms |
| SQLDataclass | **82.3M** (65.0M + 17.3M) | 4 | 816.5 KiB | 0.74 ms | 7.52 ms |
| SQLAlchemy 2 | **135.9M** (121.8M + 14.1M) | 4 | 4.36 MiB | 2.15 ms | 15.83 ms |
| Peewee | **140.0M** (126.1M + 13.9M) | 2 | 1.93 MiB | 1.42 ms | 11.09 ms |
| Tortoise ORM | **143.3M** (128.4M + 14.9M) | 4 | 1.11 MiB | 0.84 ms | 10.79 ms |
| SQLModel | **157.0M** (142.2M + 14.7M) | 4 | 4.92 MiB | 0.83 ms | 15.64 ms |
| Django ORM | **181.4M** (166.3M + 15.2M) | 2 | 2.21 MiB | 1.24 ms | 14.07 ms |
| Piccolo ORM | **187.2M** (172.6M + 14.7M) | 4 | 1.35 MiB | 0.76 ms | 13.30 ms |
<!-- /dorm:bench -->

### 6. PostgreSQL ↔ Polars Bridge (`arrow_polars`)

![PostgreSQL to Polars export and ingest CPU instructions](../docs/assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Exp Instr (C + PG) | Exp Peak Py | Exp RTTs | Ing Instr (C + PG) | Ing Peak Py | Ing RTTs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **540.2M** (226.2M + 314.0M) | 8.7 KiB | 1 | **965.9M** (254.2M + 711.7M) | 7.0 KiB | 2 |
| Django ORM | **1.88B** (1.53B + 353.1M) | 31.44 MiB | 1 | **12.82B** (11.36B + 1.46B) | 43.35 MiB | 3 |
| Piccolo ORM | **2.12B** (1.84B + 281.8M) | 32.22 MiB | 2 | **23.54B** (19.67B + 3.87B) | 34.56 MiB | 12 |
| SQLDataclass | **2.26B** (1.90B + 359.6M) | 18.75 MiB | 3 | **12.61B** (6.61B + 6.00B) | 26.88 MiB | 7 |
| Peewee | **2.33B** (2.01B + 316.9M) | 26.63 MiB | 1 | **14.60B** (12.83B + 1.78B) | 41.88 MiB | 7 |
| SQLAlchemy 2 | **2.63B** (2.35B + 284.2M) | 31.16 MiB | 3 | **7.66B** (4.93B + 2.73B) | 31.41 MiB | 7 |
| Tortoise ORM | **2.71B** (2.40B + 312.3M) | 32.70 MiB | 2 | **11.04B** (7.84B + 3.19B) | 30.05 MiB | 4 |
| SQLModel | **5.99B** (5.69B + 304.7M) | 110.61 MiB | 3 | **7.72B** (4.97B + 2.75B) | 31.41 MiB | 7 |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **214.4M** (47.4M + 166.9M) | 891.5 KiB | 13.32 ms | 127.9 KiB / 107.8 KiB | 20.84 ms |
| SQLAlchemy 2 | **5** | **532.2M** (304.6M + 227.6M) | 3.94 MiB | 15.65 ms | 259.7 KiB / 112.3 KiB | 53.06 ms |
| SQLModel | **5** | **545.2M** (316.5M + 228.8M) | 4.15 MiB | 15.91 ms | 259.7 KiB / 112.3 KiB | 54.81 ms |
| Peewee | **6** | **853.0M** (649.4M + 203.6M) | 3.33 MiB | 14.47 ms | 207.9 KiB / 82.0 KiB | 70.30 ms |
| Piccolo ORM | **6** | **1.07B** (756.7M + 316.2M) | 2.64 MiB | 25.93 ms | 240.6 KiB / 141.8 KiB | 89.75 ms |
| Tortoise ORM | **7** | **1.13B** (799.9M + 334.1M) | 3.87 MiB | 15.04 ms | 476.8 KiB / 147.6 KiB | 95.85 ms |
| SQLDataclass | **4** | **1.41B** (1.24B + 178.9M) | 8.04 MiB | 11.86 ms | 325.9 KiB / 30.2 KiB | 104.9 ms |
| Django ORM | **6** | **2.87B** (2.60B + 275.0M) | 7.99 MiB | 19.66 ms | 297.3 KiB / 82.0 KiB | 230.3 ms |
<!-- /dorm:bench -->

### 8. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.4M** (1.7M + 1.7M) | 0.11 ms | 351 B / 1.7 KiB | 1.70 ms |
| Peewee | **5** | **7.3M** (3.2M + 4.1M) | 0.12 ms | 621 B / 1.7 KiB | 3.37 ms |
| SQLAlchemy 2 | **5** | **9.9M** (6.0M + 3.9M) | 0.11 ms | 287 B / 1.7 KiB | 3.93 ms |
| SQLModel | **5** | **10.1M** (6.2M + 3.9M) | 0.12 ms | 287 B / 1.7 KiB | 4.03 ms |
| SQLDataclass | **6** | **7.0M** (2.7M + 4.3M) | 0.10 ms | 599 B / 1.7 KiB | 3.37 ms |
| Piccolo ORM | **6** | **7.6M** (3.3M + 4.3M) | 0.13 ms | 316 B / 1.8 KiB | 3.29 ms |
| Django ORM | **6** | **8.9M** (4.0M + 4.9M) | 0.12 ms | 722 B / 1.8 KiB | 3.68 ms |
| Tortoise ORM | **7** | **9.4M** (4.6M + 4.8M) | 0.16 ms | 398 B / 1.9 KiB | 4.00 ms |
<!-- /dorm:bench -->

### 9. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| Piccolo ORM | **83.3M** (64.0M + 19.3M) | 1.46 MiB | **4** | 0.85 ms | 7.00 ms |
| **pgdorm** | **85.8M** (2.2M + 83.6M) | 246.6 KiB | **1** | 6.59 ms | 7.34 ms |
| SQLDataclass | **96.7M** (79.6M + 17.1M) | 971.1 KiB | **4** | 0.80 ms | 8.42 ms |
| SQLAlchemy 2 | **153.5M** (135.9M + 17.6M) | 4.45 MiB | **4** | 1.38 ms | 16.68 ms |
| SQLModel | **170.8M** (156.3M + 14.5M) | 4.91 MiB | **4** | 0.78 ms | 16.03 ms |
| Tortoise ORM | **174.1M** (155.5M + 18.6M) | 2.02 MiB | **4** | 0.87 ms | 14.06 ms |
| Peewee | **178.2M** (161.5M + 16.6M) | 2.83 MiB | **2** | 1.52 ms | 13.60 ms |
| Django ORM | **211.8M** (193.2M + 18.6M) | 3.10 MiB | **2** | 0.77 ms | 15.02 ms |
<!-- /dorm:bench -->

### 10. Reverse ETL via DuckDB (`reverse_etl_duckdb`)

![Reverse ETL via DuckDB CPU instructions](../docs/assets/art/diagrams/bench-reverse-etl.svg)

<!-- dorm:bench reverse_etl_duckdb -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **395.5M** (242.1M + 153.4M) | 81.4 KiB | 5 | 16.59 ms | 38.05 ms |
| Django ORM | **966.6M** (795.0M + 171.6M) | 12.56 MiB | 5 | 14.47 ms | 75.22 ms |
| Piccolo ORM | **1.09B** (951.6M + 137.1M) | 12.79 MiB | 6 | 10.06 ms | 75.84 ms |
| Peewee | **1.15B** (997.3M + 151.3M) | 10.64 MiB | 4 | 11.54 ms | 84.74 ms |
| SQLDataclass | **1.21B** (1.02B + 190.8M) | 7.47 MiB | 8 | 15.35 ms | 93.33 ms |
| Tortoise ORM | **1.29B** (1.15B + 145.8M) | 13.29 MiB | 7 | 14.14 ms | 96.12 ms |
| SQLAlchemy 2 | **1.38B** (1.23B + 147.3M) | 12.62 MiB | 6 | 19.21 ms | 106.6 ms |
| SQLModel | **2.54B** (2.39B + 153.3M) | 44.46 MiB | 6 | 14.78 ms | 187.4 ms |
<!-- /dorm:bench -->

## Adapters

Every adapter lives in [`bench/adapters/`](./adapters/__init__.py) and implements the shared [`OrmAdapter`](./base.py) contract:

- [`pgdorm_adapter.py`](./adapters/pgdorm_adapter.py) — `pgdorm` (`pgdorm-wire` Rust binary client)
- [`sqlalchemy_adapter.py`](./adapters/sqlalchemy_adapter.py) — SQLAlchemy 2 (`asyncio` + `asyncpg`)
- [`sqlmodel_adapter.py`](./adapters/sqlmodel_adapter.py) — SQLModel (`asyncio` + `asyncpg`)
- [`django_adapter.py`](./adapters/django_adapter.py) — Django ORM (`psycopg` v3, persistent connection)
- [`tortoise_adapter.py`](./adapters/tortoise_adapter.py) — Tortoise ORM (`asyncpg`)
- [`piccolo_adapter.py`](./adapters/piccolo_adapter.py) — Piccolo ORM (`asyncpg`)
- [`peewee_adapter.py`](./adapters/peewee_adapter.py) — Peewee (`psycopg` v3)

## Reproducing Locally

```bash
# 1. Install the optional `bench` dependency group and build `pgdorm` in --release mode
uv sync --group dev --group docs --group bench
uv run --no-sync maturin develop --release

# 2. Quick smoke test (~20s across all 8 ORMs using testcontainers postgres:18-alpine)
uv run --no-sync python -m bench.run --scale quick

# 3. Full benchmark run (writes bench/results.json)
uv run --no-sync python -m bench.run --scale full --output bench/results.json

# 4. Regenerate SVG charts, tables in bench/README.md & docs/benchmarks/index.md, and verify
uv run --no-sync python tools/docsgen sync
uv run --no-sync python tools/docsgen check
```

Pass `--dsn postgresql://...` to target an existing PostgreSQL instance, or `--adapters pgdorm,sqlalchemy --scenarios pipeline_tx,bulk_read_oltp` to run a subset.
