# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL + Python + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, Django, Tortoise, Piccolo, or Peewee — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, SQL plan hygiene, and zero-copy analytics — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and **🦀 Ferris' basement** deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 8 ORMs runs in a clean Python process so native physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`, `Tortoise.init`, Peewee `DatabaseProxy`, `SQLDataclass.bind`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->2.8%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own idiomatic ORM query builder (using minimal `set_config` calls only where an ORM lacks a typed RLS helper, and library-safe batch chunking where required) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 2,000 JSON · 200×10 split/nested · 20,000 Polars · 1,000u+1,000i merge · 20×25 RLS · 10,000 DuckDB Reverse ETL · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.13.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **SQLDataclass** `0.4.3` (psycopg3 (sync)) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-12-03T18:46:57+00:00` · rev `oylzzpwwvqly/cf016ebf0a75`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pg.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **3.1M** (1.0M + 2.1M) | 5.5M (Tortoise ORM) | 1.8× |
| [2. Bulk Insert (10k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **248.2M** (123.6M + 124.6M) | 669.7M (SQLAlchemy 2) | 2.7× |
| [3. OLTP Read (10k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **82.5M** (53.5M + 29.0M) | 166.2M (SQLDataclass) | 2.0× |
| [4. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **19.0M** (7.0M + 12.0M) | 91.2M (SQLDataclass) | 4.8× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **2** vs 2 | **54.6M** (41.2M + 13.4M) | 82.7M (SQLDataclass) | 1.5× |
| [6a. PG → Polars (50k)](../docs/benchmarks/arrow-polars.md) | **1** vs 1 | **224.3M** (100.7M + 123.6M) | 790.2M (Django ORM) | 3.5× |
| [6b. Polars → PG (50k)](../docs/benchmarks/arrow-polars.md) | **2** vs 3 | **419.6M** (128.1M + 291.4M) | 3.03B (SQLAlchemy 2) | 7.2× |
| [7. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 4 | **221.2M** (54.6M + 166.6M) | 534.5M (SQLAlchemy 2) | 2.4× |
| [8. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **3.5M** (1.8M + 1.8M) | 7.3M (SQLDataclass) | 2.1× |
| [9. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **87.9M** (2.5M + 85.4M) | 79.7M (Piccolo ORM) | 0.9× |
| [10. Reverse ETL DuckDB (20k)](../docs/benchmarks/reverse-etl-duckdb.md) | **5** vs 4 | **268.3M** (189.5M + 78.8M) | 576.1M (Django ORM) | 2.1× |
| [11. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **52.9M** (33.3M + 19.7M) | 146.2M (Django ORM) | 2.8× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pg.prepare()`)** | **1** | **3.1M** (1.0M + 2.1M) | 0.49 ms | 502 B / 495 B | 3.39 ms (IQR 1.01) |
| **pgdorm (ad-hoc AST)** | **1** | **4.8M** (2.6M + 2.2M) | 0.17 ms | 502 B / 495 B | 2.21 ms (IQR 1.23) |
| SQLDataclass | **4** | **5.6M** (1.9M + 3.7M) | 0.14 ms | 603 B / 209 B | 2.67 ms (IQR 0.10) |
| Peewee | **4** | **5.6M** (1.9M + 3.7M) | 0.15 ms | 766 B / 240 B | 2.76 ms (IQR 0.54) |
| Django ORM | **4** | **6.3M** (2.4M + 3.8M) | 0.10 ms | 589 B / 220 B | 3.00 ms (IQR 0.99) |
| SQLAlchemy 2 | **4** | **6.7M** (3.8M + 2.8M) | 0.13 ms | 395 B / 201 B | 3.40 ms (IQR 1.55) |
| SQLModel | **4** | **7.5M** (4.5M + 3.0M) | 0.14 ms | 395 B / 201 B | 3.18 ms (IQR 1.19) |
| Tortoise ORM | **5** | **5.5M** (1.7M + 3.7M) | 0.15 ms | 551 B / 322 B | 2.85 ms (IQR 0.49) |
| Piccolo ORM | **5** | **6.3M** (2.5M + 3.7M) | 0.14 ms | 467 B / 291 B | 3.30 ms (IQR 0.75) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->2.6M<!-- /dorm:benchval -->` instr) retires slightly more client instructions than Tortoise (`<!-- dorm:benchval pipeline_tx.tortoise.instr -->1.7M<!-- /dorm:benchval -->`) and Peewee (`<!-- dorm:benchval pipeline_tx.peewee.instr -->1.9M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->1.0M<!-- /dorm:benchval -->` instr** — beating every peer on CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–5<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **248.2M** (123.6M + 124.6M) | 1 | 8.03 ms | 264.3 KiB | 1 / 1 | 20.22 ms |
| SQLAlchemy 2 | **669.7M** (389.0M + 280.7M) | 3 | 12.23 ms | 528.0 KiB | 1 / 5 | 50.50 ms |
| SQLModel | **675.6M** (392.7M + 282.9M) | 3 | 11.70 ms | 528.0 KiB | 1 / 5 | 50.05 ms |
| Tortoise ORM | **1.01B** (685.3M + 328.4M) | 4 | 13.04 ms | 523.2 KiB | 1 / 5 | 73.13 ms |
| SQLDataclass | **1.16B** (560.8M + 596.8M) | 3 | 25.90 ms | 459.1 KiB | 1 / 5 | 75.29 ms |
| Django ORM | **1.21B** (1.05B + 160.2M) | 3 | 8.43 ms | 253.2 KiB | 5 / 5 | 80.78 ms |
| Peewee | **1.53B** (1.16B + 366.6M) | 3 | 8.42 ms | 565.6 KiB | 5 / 5 | 110.4 ms |
| Piccolo ORM | **2.25B** (1.86B + 391.2M) | 4 | 8.68 ms | 522.3 KiB | 5 / 5 | 155.1 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **82.5M** (53.5M + 29.0M) | 380 B | 1.82 MiB | 1 | 2.14 ms | 6.62 ms |
| SQLDataclass | **166.2M** (129.5M + 36.7M) | 361 B | 1.73 MiB | 3 | 2.64 ms | 12.24 ms |
| Django ORM | **250.5M** (215.1M + 35.4M) | 549 B | 2.94 MiB | 1 | 2.54 ms | 16.15 ms |
| SQLAlchemy 2 | **290.7M** (260.3M + 30.4M) | 1873 B | 9.80 MiB | 3 | 3.30 ms | 24.12 ms |
| Peewee | **301.1M** (268.4M + 32.7M) | 921 B | 4.43 MiB | 1 | 2.44 ms | 21.07 ms |
| SQLModel | **340.0M** (309.6M + 30.5M) | 2149 B | 10.99 MiB | 3 | 2.04 ms | 26.54 ms |
| Tortoise ORM | **395.9M** (365.0M + 30.9M) | 580 B | 3.14 MiB | 2 | 3.48 ms | 26.79 ms |
| Piccolo ORM | **420.8M** (390.4M + 30.4M) | 553 B | 4.11 MiB | 2 | 2.16 ms | 25.70 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pool.json()`)** | **19.0M** (7.0M + 12.0M) | 258.4 KiB | 1 | 2.84 ms | 4.53 ms |
| **pgdorm (`pool.json(mode="server")`)** | **32.3M** (900k + 31.4M) | 266.2 KiB | 1 | 3.77 ms | 5.17 ms |
| **pgdorm (`pool.all()` + Pydantic)** | **73.7M** (61.5M + 12.2M) | 977.2 KiB | 1 | 2.74 ms | 7.83 ms |
| SQLDataclass | **91.2M** (74.2M + 17.0M) | 939.8 KiB | 3 | 1.80 ms | 8.23 ms |
| Django ORM | **96.8M** (81.6M + 15.2M) | 1.77 MiB | 1 | 1.23 ms | 7.13 ms |
| Peewee | **104.2M** (89.6M + 14.6M) | 1.55 MiB | 1 | 1.15 ms | 7.67 ms |
| Piccolo ORM | **107.9M** (93.9M + 14.0M) | 1.71 MiB | 2 | 1.03 ms | 7.83 ms |
| Tortoise ORM | **124.7M** (110.5M + 14.3M) | 1.72 MiB | 2 | 1.50 ms | 8.91 ms |
| SQLAlchemy 2 | **133.7M** (120.7M + 13.0M) | 3.96 MiB | 3 | 2.48 ms | 14.72 ms |
| SQLModel | **161.6M** (147.0M + 14.6M) | 4.43 MiB | 3 | 1.07 ms | 14.69 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **54.6M** (41.2M + 13.4M) | 2 | 1005.9 KiB | 0.92 ms | 5.88 ms |
| SQLDataclass | **82.7M** (65.2M + 17.5M) | 4 | 818.0 KiB | 0.80 ms | 7.99 ms |
| SQLAlchemy 2 | **135.6M** (121.7M + 13.9M) | 4 | 4.42 MiB | 1.01 ms | 13.68 ms |
| Peewee | **140.8M** (126.3M + 14.5M) | 2 | 1.92 MiB | 0.92 ms | 10.84 ms |
| Tortoise ORM | **142.0M** (126.8M + 15.2M) | 4 | 1.16 MiB | 0.89 ms | 11.42 ms |
| SQLModel | **157.2M** (143.0M + 14.3M) | 4 | 4.85 MiB | 1.06 ms | 15.14 ms |
| Django ORM | **182.2M** (166.5M + 15.7M) | 2 | 2.21 MiB | 1.20 ms | 13.41 ms |
| Piccolo ORM | **187.6M** (172.6M + 15.0M) | 4 | 1.39 MiB | 0.77 ms | 13.27 ms |
<!-- /dorm:bench -->

### 6. PostgreSQL ↔ Polars Bridge (`arrow_polars`)

![PostgreSQL to Polars export and ingest CPU instructions](../docs/assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Exp Instr (C + PG) | Exp Peak Py | Exp RTTs | Ing Instr (C + PG) | Ing Peak Py | Ing RTTs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **224.3M** (100.7M + 123.6M) | 8.7 KiB | 1 | **419.6M** (128.1M + 291.4M) | 7.0 KiB | 2 |
| Django ORM | **790.2M** (610.1M + 180.1M) | 12.56 MiB | 1 | **5.13B** (4.54B + 587.4M) | 17.45 MiB | 3 |
| Piccolo ORM | **856.2M** (738.4M + 117.8M) | 12.76 MiB | 2 | **9.42B** (7.89B + 1.52B) | 20.26 MiB | 7 |
| SQLDataclass | **895.8M** (756.0M + 139.8M) | 7.47 MiB | 3 | **4.95B** (2.70B + 2.25B) | 14.21 MiB | 4 |
| Peewee | **933.6M** (801.8M + 131.8M) | 10.64 MiB | 1 | **5.83B** (5.12B + 706.9M) | 29.19 MiB | 4 |
| SQLAlchemy 2 | **1.06B** (939.1M + 119.2M) | 12.77 MiB | 3 | **3.03B** (1.94B + 1.09B) | 18.73 MiB | 4 |
| Tortoise ORM | **1.08B** (963.0M + 117.2M) | 13.27 MiB | 2 | **4.44B** (3.14B + 1.30B) | 12.30 MiB | 4 |
| SQLModel | **2.22B** (2.10B + 119.8M) | 44.46 MiB | 3 | **3.05B** (1.95B + 1.10B) | 18.73 MiB | 4 |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **221.2M** (54.6M + 166.6M) | 891.6 KiB | 13.05 ms | 127.9 KiB / 107.8 KiB | 21.63 ms |
| SQLAlchemy 2 | **5** | **534.5M** (304.3M + 230.2M) | 3.94 MiB | 16.46 ms | 259.7 KiB / 112.3 KiB | 54.94 ms |
| SQLModel | **5** | **546.2M** (317.4M + 228.8M) | 4.15 MiB | 19.40 ms | 259.7 KiB / 112.3 KiB | 66.21 ms |
| Peewee | **7** | **853.8M** (649.1M + 204.7M) | 3.33 MiB | 14.20 ms | 304.7 KiB / 82.0 KiB | 70.83 ms |
| Piccolo ORM | **6** | **1.07B** (757.1M + 316.1M) | 2.64 MiB | 26.25 ms | 240.6 KiB / 141.8 KiB | 90.75 ms |
| Tortoise ORM | **7** | **1.13B** (798.5M + 332.0M) | 3.83 MiB | 14.95 ms | 459.2 KiB / 147.6 KiB | 94.40 ms |
| SQLDataclass | **4** | **1.50B** (1.23B + 268.1M) | 8.04 MiB | 11.43 ms | 325.8 KiB / 30.2 KiB | 109.9 ms |
| Django ORM | **6** | **2.88B** (2.61B + 274.6M) | 7.91 MiB | 17.14 ms | 262.0 KiB / 82.0 KiB | 226.3 ms |
<!-- /dorm:bench -->

### 8. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.5M** (1.8M + 1.8M) | 0.10 ms | 351 B / 1.7 KiB | 1.70 ms |
| Peewee | **5** | **7.6M** (3.2M + 4.3M) | 0.11 ms | 607 B / 1.7 KiB | 3.93 ms |
| SQLAlchemy 2 | **5** | **9.9M** (6.0M + 3.9M) | 0.10 ms | 287 B / 1.7 KiB | 4.23 ms |
| SQLModel | **5** | **10.1M** (6.1M + 4.0M) | 0.11 ms | 287 B / 1.7 KiB | 3.88 ms |
| SQLDataclass | **6** | **7.3M** (2.7M + 4.5M) | 0.10 ms | 575 B / 1.7 KiB | 3.48 ms |
| Piccolo ORM | **6** | **7.5M** (3.3M + 4.2M) | 0.12 ms | 316 B / 1.8 KiB | 2.96 ms |
| Django ORM | **6** | **8.9M** (4.0M + 4.9M) | 0.11 ms | 686 B / 1.8 KiB | 3.49 ms |
| Tortoise ORM | **7** | **9.0M** (4.6M + 4.4M) | 0.17 ms | 398 B / 1.9 KiB | 3.68 ms |
<!-- /dorm:bench -->

### 9. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| Piccolo ORM | **79.7M** (64.1M + 15.6M) | 1.55 MiB | **4** | 1.43 ms | 7.40 ms |
| **pgdorm** | **87.9M** (2.5M + 85.4M) | 253.2 KiB | **1** | 6.65 ms | 7.59 ms |
| SQLDataclass | **97.3M** (79.8M + 17.5M) | 983.4 KiB | **4** | 0.77 ms | 8.46 ms |
| SQLAlchemy 2 | **149.6M** (135.5M + 14.2M) | 4.39 MiB | **4** | 1.08 ms | 16.01 ms |
| Tortoise ORM | **168.4M** (153.5M + 14.9M) | 2.08 MiB | **4** | 0.84 ms | 12.87 ms |
| SQLModel | **171.5M** (157.4M + 14.1M) | 4.94 MiB | **4** | 0.86 ms | 17.04 ms |
| Peewee | **178.6M** (161.9M + 16.8M) | 2.85 MiB | **2** | 1.22 ms | 13.51 ms |
| Django ORM | **212.4M** (193.4M + 18.9M) | 3.12 MiB | **2** | 0.81 ms | 14.74 ms |
<!-- /dorm:bench -->

### 10. Reverse ETL via DuckDB (`reverse_etl_duckdb`)

![Reverse ETL via DuckDB CPU instructions](../docs/assets/art/diagrams/bench-reverse-etl.svg)

<!-- dorm:bench reverse_etl_duckdb -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **268.3M** (189.5M + 78.8M) | 82.0 KiB | 5 | 6.54 ms | 25.25 ms |
| Django ORM | **576.1M** (483.7M + 92.4M) | 6.27 MiB | 5 | 8.98 ms | 50.11 ms |
| Piccolo ORM | **650.5M** (565.9M + 84.6M) | 6.37 MiB | 6 | 7.40 ms | 52.46 ms |
| Peewee | **680.5M** (583.3M + 97.2M) | 5.31 MiB | 4 | 7.93 ms | 56.60 ms |
| SQLDataclass | **732.8M** (627.0M + 105.7M) | 3.72 MiB | 8 | 8.19 ms | 61.57 ms |
| Tortoise ORM | **741.7M** (647.1M + 94.6M) | 6.86 MiB | 7 | 10.20 ms | 59.31 ms |
| SQLAlchemy 2 | **823.8M** (739.8M + 84.1M) | 6.54 MiB | 6 | 10.05 ms | 68.35 ms |
| SQLModel | **1.42B** (1.33B + 88.4M) | 22.49 MiB | 6 | 8.74 ms | 116.0 ms |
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
