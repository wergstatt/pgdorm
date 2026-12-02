# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL + Python + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, Django, Tortoise, Piccolo, or Peewee — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, SQL plan hygiene, and zero-copy analytics — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and **🦀 Ferris' basement** deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 8 ORMs runs in a clean Python process so native physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`, `Tortoise.init`, Peewee `DatabaseProxy`, `SQLDataclass.bind`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->3.0%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own idiomatic ORM query builder (using minimal `set_config` calls only where an ORM lacks a typed RLS helper, and library-safe batch chunking where required) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 2,000 JSON · 200×10 split/nested · 20,000 Polars · 1,000u+1,000i merge · 20×25 RLS · 10,000 DuckDB Reverse ETL · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.10.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **SQLDataclass** `0.4.3` (psycopg3 (sync)) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-12-02T23:21:01+00:00` · rev `nptnxnwsxwqz/c4d0487a4e9d`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pg.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **2.8M** (977k + 1.8M) | 5.2M (SQLDataclass) | 1.9× |
| [2. Bulk Insert (10k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **235.1M** (110.4M + 124.7M) | 674.0M (SQLModel) | 2.9× |
| [3. OLTP Read (10k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **73.0M** (43.5M + 29.5M) | 165.7M (SQLDataclass) | 2.3× |
| [4. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **19.5M** (6.3M + 13.3M) | 91.1M (SQLDataclass) | 4.7× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **2** vs 2 | **51.6M** (38.4M + 13.2M) | 82.3M (SQLDataclass) | 1.6× |
| [6a. PG → Polars (50k)](../docs/benchmarks/arrow-polars.md) | **1** vs 1 | **216.3M** (91.0M + 125.3M) | 740.2M (Django ORM) | 3.4× |
| [6b. Polars → PG (50k)](../docs/benchmarks/arrow-polars.md) | **2** vs 3 | **395.0M** (101.6M + 293.4M) | 3.04B (SQLAlchemy 2) | 7.7× |
| [7. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 4 | **213.9M** (47.3M + 166.6M) | 532.3M (SQLAlchemy 2) | 2.5× |
| [8. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **3.4M** (1.7M + 1.7M) | 7.2M (Piccolo ORM) | 2.1× |
| [9. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **88.1M** (2.3M + 85.9M) | 79.0M (Piccolo ORM) | 0.9× |
| [10. Reverse ETL DuckDB (20k)](../docs/benchmarks/reverse-etl-duckdb.md) | **5** vs 4 | **262.8M** (184.3M + 78.5M) | 574.2M (Django ORM) | 2.2× |
| [11. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **51.4M** (31.1M + 20.3M) | 152.5M (SQLAlchemy 2) | 3.0× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pg.prepare()`)** | **1** | **2.8M** (977k + 1.8M) | 0.39 ms | 502 B / 495 B | 2.59 ms (IQR 0.71) |
| **pgdorm (ad-hoc AST)** | **1** | **4.6M** (2.6M + 2.1M) | 0.16 ms | 502 B / 495 B | 1.71 ms (IQR 0.15) |
| SQLDataclass | **4** | **5.2M** (1.9M + 3.4M) | 0.14 ms | 594 B / 206 B | 2.60 ms (IQR 0.16) |
| Peewee | **4** | **5.5M** (1.9M + 3.6M) | 0.13 ms | 745 B / 234 B | 2.67 ms (IQR 0.50) |
| Django ORM | **4** | **6.2M** (2.4M + 3.7M) | 0.09 ms | 568 B / 214 B | 2.84 ms (IQR 0.44) |
| SQLAlchemy 2 | **4** | **6.9M** (3.9M + 3.0M) | 0.17 ms | 395 B / 201 B | 3.34 ms (IQR 1.95) |
| SQLModel | **4** | **7.9M** (4.4M + 3.5M) | 0.13 ms | 395 B / 201 B | 3.12 ms (IQR 0.13) |
| Tortoise ORM | **5** | **5.5M** (1.7M + 3.8M) | 0.13 ms | 551 B / 322 B | 2.66 ms (IQR 0.55) |
| Piccolo ORM | **5** | **6.3M** (2.5M + 3.8M) | 0.14 ms | 467 B / 291 B | 2.59 ms (IQR 0.13) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->2.6M<!-- /dorm:benchval -->` instr) retires slightly more client instructions than Tortoise (`<!-- dorm:benchval pipeline_tx.tortoise.instr -->1.7M<!-- /dorm:benchval -->`) and Peewee (`<!-- dorm:benchval pipeline_tx.peewee.instr -->1.9M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->977k<!-- /dorm:benchval -->` instr** — beating every peer on CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–5<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **235.1M** (110.4M + 124.7M) | 1 | 7.36 ms | 264.3 KiB | 1 / 1 | 17.44 ms |
| SQLModel | **674.0M** (391.9M + 282.1M) | 3 | 11.82 ms | 528.0 KiB | 1 / 5 | 48.60 ms |
| SQLAlchemy 2 | **676.3M** (393.3M + 283.0M) | 3 | 11.76 ms | 528.0 KiB | 1 / 5 | 49.02 ms |
| Tortoise ORM | **1.01B** (684.0M + 330.1M) | 4 | 12.63 ms | 523.2 KiB | 1 / 5 | 71.32 ms |
| SQLDataclass | **1.15B** (560.7M + 591.5M) | 3 | 26.59 ms | 459.1 KiB | 1 / 5 | 77.09 ms |
| Django ORM | **1.21B** (1.05B + 161.0M) | 3 | 7.84 ms | 253.2 KiB | 5 / 5 | 78.98 ms |
| Peewee | **1.53B** (1.16B + 367.2M) | 3 | 8.96 ms | 565.6 KiB | 5 / 5 | 106.5 ms |
| Piccolo ORM | **2.25B** (1.86B + 392.3M) | 4 | 8.69 ms | 522.3 KiB | 5 / 5 | 154.4 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **73.0M** (43.5M + 29.5M) | 380 B | 1.82 MiB | 1 | 3.45 ms | 6.76 ms |
| SQLDataclass | **165.7M** (129.8M + 35.9M) | 361 B | 1.73 MiB | 3 | 3.47 ms | 13.91 ms |
| Django ORM | **249.5M** (214.7M + 34.8M) | 549 B | 2.94 MiB | 1 | 2.47 ms | 16.20 ms |
| SQLAlchemy 2 | **289.7M** (259.9M + 29.8M) | 1914 B | 9.84 MiB | 3 | 3.13 ms | 24.06 ms |
| Peewee | **301.8M** (268.4M + 33.4M) | 921 B | 4.43 MiB | 1 | 2.54 ms | 20.75 ms |
| SQLModel | **355.1M** (307.0M + 48.1M) | 2116 B | 10.96 MiB | 3 | 1.96 ms | 25.02 ms |
| Tortoise ORM | **396.5M** (365.0M + 31.4M) | 570 B | 3.09 MiB | 2 | 2.13 ms | 25.60 ms |
| Piccolo ORM | **420.5M** (390.0M + 30.5M) | 548 B | 4.09 MiB | 2 | 2.03 ms | 24.57 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pool.json()`)** | **19.5M** (6.3M + 13.3M) | 260.3 KiB | 1 | 1.58 ms | 2.67 ms |
| **pgdorm (`pool.json(mode="server")`)** | **32.4M** (941k + 31.5M) | 268.1 KiB | 1 | 3.30 ms | 4.59 ms |
| **pgdorm (`pool.all()` + Pydantic)** | **69.2M** (57.0M + 12.2M) | 978.9 KiB | 1 | 2.62 ms | 7.55 ms |
| SQLDataclass | **91.1M** (74.2M + 16.8M) | 941.7 KiB | 3 | 1.21 ms | 7.33 ms |
| Django ORM | **97.0M** (81.3M + 15.7M) | 1.78 MiB | 1 | 1.18 ms | 6.85 ms |
| Piccolo ORM | **108.1M** (93.9M + 14.2M) | 1.73 MiB | 2 | 1.56 ms | 7.76 ms |
| Peewee | **112.8M** (89.6M + 23.2M) | 1.56 MiB | 1 | 1.22 ms | 7.55 ms |
| Tortoise ORM | **124.5M** (110.2M + 14.4M) | 1.71 MiB | 2 | 1.04 ms | 8.85 ms |
| SQLAlchemy 2 | **134.9M** (120.9M + 13.9M) | 3.96 MiB | 3 | 2.46 ms | 12.76 ms |
| SQLModel | **160.0M** (146.8M + 13.2M) | 4.42 MiB | 3 | 0.71 ms | 13.13 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **51.6M** (38.4M + 13.2M) | 2 | 1006.1 KiB | 0.86 ms | 5.69 ms |
| SQLDataclass | **82.3M** (65.0M + 17.3M) | 4 | 816.1 KiB | 0.82 ms | 7.84 ms |
| SQLAlchemy 2 | **135.9M** (121.3M + 14.6M) | 4 | 4.38 MiB | 0.76 ms | 12.70 ms |
| Tortoise ORM | **141.5M** (126.5M + 14.9M) | 4 | 1.09 MiB | 1.28 ms | 11.17 ms |
| Peewee | **142.2M** (126.7M + 15.5M) | 2 | 1.92 MiB | 1.43 ms | 11.29 ms |
| SQLModel | **156.8M** (142.1M + 14.6M) | 4 | 4.92 MiB | 0.80 ms | 15.33 ms |
| Django ORM | **180.9M** (165.4M + 15.4M) | 2 | 2.21 MiB | 0.82 ms | 12.60 ms |
| Piccolo ORM | **187.3M** (172.7M + 14.6M) | 4 | 1.32 MiB | 0.73 ms | 13.00 ms |
<!-- /dorm:bench -->

### 6. PostgreSQL ↔ Polars Bridge (`arrow_polars`)

![PostgreSQL to Polars export and ingest CPU instructions](../docs/assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Exp Instr (C + PG) | Exp Peak Py | Exp RTTs | Ing Instr (C + PG) | Ing Peak Py | Ing RTTs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **216.3M** (91.0M + 125.3M) | 8.7 KiB | 1 | **395.0M** (101.6M + 293.4M) | 7.0 KiB | 2 |
| Django ORM | **740.2M** (603.6M + 136.5M) | 12.56 MiB | 1 | **5.12B** (4.53B + 587.7M) | 17.45 MiB | 3 |
| Piccolo ORM | **852.7M** (738.3M + 114.5M) | 12.78 MiB | 2 | **9.42B** (7.89B + 1.53B) | 20.26 MiB | 7 |
| SQLDataclass | **898.5M** (757.0M + 141.6M) | 7.47 MiB | 3 | **4.96B** (2.67B + 2.29B) | 14.21 MiB | 4 |
| Peewee | **926.2M** (799.6M + 126.6M) | 10.64 MiB | 1 | **5.88B** (5.11B + 772.9M) | 29.19 MiB | 4 |
| SQLAlchemy 2 | **1.06B** (939.4M + 116.1M) | 12.55 MiB | 3 | **3.04B** (1.95B + 1.08B) | 18.73 MiB | 4 |
| Tortoise ORM | **1.08B** (960.0M + 115.5M) | 13.29 MiB | 2 | **4.41B** (3.10B + 1.30B) | 12.31 MiB | 4 |
| SQLModel | **2.21B** (2.09B + 119.0M) | 44.49 MiB | 3 | **3.07B** (1.94B + 1.12B) | 18.73 MiB | 4 |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **213.9M** (47.3M + 166.6M) | 891.5 KiB | 13.32 ms | 127.9 KiB / 107.8 KiB | 20.86 ms |
| SQLAlchemy 2 | **5** | **532.3M** (304.3M + 228.1M) | 3.94 MiB | 15.84 ms | 259.7 KiB / 112.3 KiB | 53.42 ms |
| SQLModel | **5** | **545.9M** (318.6M + 227.4M) | 4.15 MiB | 15.93 ms | 259.7 KiB / 112.3 KiB | 54.77 ms |
| Peewee | **7** | **851.6M** (648.4M + 203.2M) | 3.33 MiB | 14.54 ms | 304.9 KiB / 82.1 KiB | 69.70 ms |
| Piccolo ORM | **6** | **1.08B** (759.4M + 317.6M) | 2.64 MiB | 27.02 ms | 240.6 KiB / 141.8 KiB | 90.70 ms |
| Tortoise ORM | **7** | **1.13B** (796.2M + 338.5M) | 3.89 MiB | 15.66 ms | 476.8 KiB / 147.6 KiB | 96.21 ms |
| SQLDataclass | **4** | **1.51B** (1.24B + 267.9M) | 8.04 MiB | 11.31 ms | 325.9 KiB / 30.2 KiB | 110.2 ms |
| Django ORM | **6** | **2.88B** (2.61B + 273.3M) | 8.00 MiB | 17.67 ms | 297.3 KiB / 82.0 KiB | 227.4 ms |
<!-- /dorm:bench -->

### 8. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.4M** (1.7M + 1.7M) | 0.11 ms | 351 B / 1.7 KiB | 1.55 ms |
| Peewee | **5** | **7.6M** (3.2M + 4.4M) | 0.11 ms | 621 B / 1.7 KiB | 3.58 ms |
| SQLAlchemy 2 | **5** | **9.9M** (5.9M + 4.0M) | 0.12 ms | 287 B / 1.7 KiB | 4.31 ms |
| SQLModel | **5** | **10.1M** (6.2M + 3.9M) | 0.11 ms | 287 B / 1.7 KiB | 4.48 ms |
| Piccolo ORM | **6** | **7.2M** (3.3M + 3.9M) | 0.11 ms | 316 B / 1.8 KiB | 3.32 ms |
| SQLDataclass | **6** | **7.2M** (2.7M + 4.5M) | 0.10 ms | 599 B / 1.7 KiB | 3.53 ms |
| Django ORM | **6** | **15.9M** (4.0M + 11.8M) | 0.11 ms | 722 B / 1.8 KiB | 4.14 ms |
| Tortoise ORM | **7** | **9.6M** (4.5M + 5.0M) | 0.15 ms | 398 B / 1.9 KiB | 4.16 ms |
<!-- /dorm:bench -->

### 9. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| Piccolo ORM | **79.0M** (63.7M + 15.3M) | 1.55 MiB | **4** | 0.87 ms | 6.88 ms |
| **pgdorm** | **88.1M** (2.3M + 85.9M) | 246.6 KiB | **1** | 6.38 ms | 7.06 ms |
| SQLDataclass | **97.2M** (79.8M + 17.4M) | 971.1 KiB | **4** | 1.33 ms | 9.28 ms |
| SQLAlchemy 2 | **149.8M** (135.3M + 14.5M) | 4.45 MiB | **4** | 2.06 ms | 15.36 ms |
| Tortoise ORM | **168.0M** (153.2M + 14.8M) | 2.05 MiB | **4** | 0.83 ms | 12.66 ms |
| SQLModel | **170.6M** (156.3M + 14.3M) | 4.92 MiB | **4** | 0.77 ms | 16.11 ms |
| Peewee | **178.2M** (162.0M + 16.2M) | 2.83 MiB | **2** | 1.04 ms | 13.30 ms |
| Django ORM | **222.0M** (192.9M + 29.0M) | 3.10 MiB | **2** | 0.77 ms | 14.53 ms |
<!-- /dorm:bench -->

### 10. Reverse ETL via DuckDB (`reverse_etl_duckdb`)

![Reverse ETL via DuckDB CPU instructions](../docs/assets/art/diagrams/bench-reverse-etl.svg)

<!-- dorm:bench reverse_etl_duckdb -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **262.8M** (184.3M + 78.5M) | 81.6 KiB | 5 | 6.34 ms | 24.94 ms |
| Django ORM | **574.2M** (480.1M + 94.1M) | 6.27 MiB | 5 | 8.49 ms | 48.59 ms |
| Piccolo ORM | **651.7M** (566.8M + 84.9M) | 6.38 MiB | 6 | 9.52 ms | 50.93 ms |
| Peewee | **676.5M** (582.4M + 94.0M) | 5.31 MiB | 4 | 7.54 ms | 54.74 ms |
| SQLDataclass | **734.8M** (628.0M + 106.9M) | 3.72 MiB | 8 | 8.01 ms | 61.91 ms |
| Tortoise ORM | **739.8M** (646.2M + 93.6M) | 6.92 MiB | 7 | 7.90 ms | 58.47 ms |
| SQLAlchemy 2 | **827.6M** (740.4M + 87.2M) | 6.52 MiB | 6 | 12.69 ms | 69.57 ms |
| SQLModel | **1.41B** (1.32B + 83.5M) | 22.50 MiB | 6 | 10.47 ms | 112.0 ms |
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
