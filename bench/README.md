# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL + Python + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, Django, Tortoise, Piccolo, or Peewee — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, SQL plan hygiene, and zero-copy analytics — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and **🦀 Ferris' basement** deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 8 ORMs runs in a clean Python process so native physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`, `Tortoise.init`, Peewee `DatabaseProxy`, `SQLDataclass.bind`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->3.4%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own idiomatic ORM query builder (using minimal `set_config` calls only where an ORM lacks a typed RLS helper, and library-safe batch chunking where required) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 2,000 JSON · 200×10 split/nested · 20,000 Polars · 1,000u+1,000i merge · 20×25 RLS · 10,000 DuckDB Reverse ETL · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.14.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **SQLDataclass** `0.4.3` (psycopg3 (sync)) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-12-03T22:03:07+00:00` · rev `opvvsskwknxu/436d0243cd0f`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pg.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **3.1M** (996k + 2.1M) | 5.1M (SQLDataclass) | 1.7× |
| [2. Bulk Insert (10k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **247.1M** (122.9M + 124.2M) | 671.4M (SQLAlchemy 2) | 2.7× |
| [3. OLTP Read (10k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **82.2M** (53.4M + 28.8M) | 166.7M (SQLDataclass) | 2.0× |
| [4. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **20.1M** (7.2M + 12.9M) | 90.8M (SQLDataclass) | 4.5× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **2** vs 2 | **54.3M** (41.2M + 13.1M) | 82.2M (SQLDataclass) | 1.5× |
| [6a. PG → Polars (50k)](../docs/benchmarks/arrow-polars.md) | **1** vs 1 | **212.2M** (99.1M + 113.2M) | 746.5M (Django ORM) | 3.5× |
| [6b. Polars → PG (50k)](../docs/benchmarks/arrow-polars.md) | **2** vs 3 | **419.7M** (128.2M + 291.5M) | 3.04B (SQLAlchemy 2) | 7.3× |
| [7. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 4 | **220.9M** (54.5M + 166.4M) | 536.4M (SQLAlchemy 2) | 2.4× |
| [8. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **3.5M** (1.8M + 1.7M) | 7.1M (SQLDataclass) | 2.0× |
| [9. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **86.0M** (2.4M + 83.6M) | 79.3M (Piccolo ORM) | 0.9× |
| [10. Reverse ETL DuckDB (20k)](../docs/benchmarks/reverse-etl-duckdb.md) | **5** vs 4 | **267.6M** (189.7M + 77.9M) | 574.9M (Django ORM) | 2.1× |
| [11. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **52.6M** (33.3M + 19.3M) | 145.6M (Django ORM) | 2.8× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pg.prepare()`)** | **1** | **3.1M** (996k + 2.1M) | 0.38 ms | 502 B / 495 B | 2.32 ms (IQR 1.32) |
| **pgdorm (ad-hoc AST)** | **1** | **4.6M** (2.6M + 2.0M) | 0.15 ms | 502 B / 495 B | 1.80 ms (IQR 0.14) |
| SQLDataclass | **4** | **5.1M** (1.9M + 3.2M) | 0.14 ms | 603 B / 209 B | 2.46 ms (IQR 0.44) |
| Peewee | **4** | **5.8M** (1.9M + 3.8M) | 0.14 ms | 766 B / 240 B | 3.16 ms (IQR 1.91) |
| Django ORM | **4** | **6.0M** (2.4M + 3.6M) | 0.09 ms | 589 B / 220 B | 2.72 ms (IQR 0.49) |
| SQLAlchemy 2 | **4** | **7.4M** (3.9M + 3.5M) | 0.14 ms | 395 B / 201 B | 3.80 ms (IQR 0.60) |
| SQLModel | **4** | **7.8M** (4.4M + 3.4M) | 0.16 ms | 395 B / 201 B | 3.31 ms (IQR 0.70) |
| Tortoise ORM | **5** | **5.5M** (1.7M + 3.8M) | 0.12 ms | 551 B / 322 B | 2.56 ms (IQR 0.29) |
| Piccolo ORM | **5** | **6.4M** (2.5M + 3.9M) | 0.14 ms | 467 B / 291 B | 2.66 ms (IQR 0.31) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->2.6M<!-- /dorm:benchval -->` instr) retires slightly more client instructions than Tortoise (`<!-- dorm:benchval pipeline_tx.tortoise.instr -->1.7M<!-- /dorm:benchval -->`) and Peewee (`<!-- dorm:benchval pipeline_tx.peewee.instr -->1.9M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->996k<!-- /dorm:benchval -->` instr** — beating every peer on CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–5<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **247.1M** (122.9M + 124.2M) | 1 | 8.23 ms | 264.3 KiB | 1 / 1 | 20.23 ms |
| SQLAlchemy 2 | **671.4M** (391.0M + 280.4M) | 3 | 12.50 ms | 528.0 KiB | 1 / 5 | 50.60 ms |
| SQLModel | **674.1M** (391.7M + 282.3M) | 3 | 11.97 ms | 528.0 KiB | 1 / 5 | 49.49 ms |
| Tortoise ORM | **1.02B** (690.2M + 329.2M) | 4 | 12.51 ms | 523.2 KiB | 1 / 5 | 72.61 ms |
| SQLDataclass | **1.15B** (561.7M + 590.4M) | 3 | 24.19 ms | 459.1 KiB | 1 / 5 | 80.24 ms |
| Django ORM | **1.21B** (1.05B + 159.3M) | 3 | 10.17 ms | 253.2 KiB | 5 / 5 | 80.61 ms |
| Peewee | **1.52B** (1.16B + 365.4M) | 3 | 8.82 ms | 565.6 KiB | 5 / 5 | 109.2 ms |
| Piccolo ORM | **2.25B** (1.86B + 393.7M) | 4 | 9.11 ms | 522.3 KiB | 5 / 5 | 157.9 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **82.2M** (53.4M + 28.8M) | 380 B | 1.82 MiB | 1 | 1.92 ms | 6.13 ms |
| SQLDataclass | **166.7M** (129.9M + 36.8M) | 361 B | 1.73 MiB | 3 | 3.89 ms | 13.58 ms |
| Django ORM | **249.6M** (213.9M + 35.7M) | 549 B | 2.94 MiB | 1 | 2.63 ms | 15.87 ms |
| Peewee | **303.5M** (269.9M + 33.6M) | 921 B | 4.43 MiB | 1 | 3.61 ms | 21.56 ms |
| SQLAlchemy 2 | **303.7M** (274.3M + 29.4M) | 1907 B | 9.84 MiB | 3 | 2.10 ms | 22.81 ms |
| SQLModel | **339.4M** (309.4M + 30.1M) | 2149 B | 10.99 MiB | 3 | 1.93 ms | 26.39 ms |
| Tortoise ORM | **398.5M** (366.8M + 31.7M) | 566 B | 3.08 MiB | 2 | 2.08 ms | 25.02 ms |
| Piccolo ORM | **421.1M** (390.2M + 30.9M) | 548 B | 4.09 MiB | 2 | 2.08 ms | 24.51 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pool.json()`)** | **20.1M** (7.2M + 12.9M) | 258.4 KiB | 1 | 2.40 ms | 3.89 ms |
| **pgdorm (`pool.json(mode="server")`)** | **32.5M** (936k + 31.6M) | 266.2 KiB | 1 | 3.39 ms | 6.15 ms |
| **pgdorm (`pool.all()` + Pydantic)** | **74.0M** (61.8M + 12.2M) | 977.0 KiB | 1 | 2.71 ms | 7.88 ms |
| SQLDataclass | **90.8M** (74.0M + 16.8M) | 939.8 KiB | 3 | 1.68 ms | 7.90 ms |
| Django ORM | **97.0M** (81.2M + 15.8M) | 1.77 MiB | 1 | 1.22 ms | 6.80 ms |
| Peewee | **104.1M** (89.6M + 14.5M) | 1.55 MiB | 1 | 1.31 ms | 7.92 ms |
| Piccolo ORM | **107.9M** (94.3M + 13.6M) | 1.73 MiB | 2 | 1.06 ms | 7.77 ms |
| Tortoise ORM | **124.7M** (110.4M + 14.3M) | 1.72 MiB | 2 | 1.04 ms | 8.71 ms |
| SQLAlchemy 2 | **140.9M** (126.9M + 14.0M) | 3.96 MiB | 3 | 2.33 ms | 13.38 ms |
| SQLModel | **162.5M** (147.6M + 14.9M) | 4.43 MiB | 3 | 1.48 ms | 14.22 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **54.3M** (41.2M + 13.1M) | 2 | 1005.9 KiB | 0.86 ms | 5.70 ms |
| SQLDataclass | **82.2M** (65.1M + 17.2M) | 4 | 818.0 KiB | 1.21 ms | 8.24 ms |
| Peewee | **140.9M** (126.8M + 14.1M) | 2 | 1.92 MiB | 1.43 ms | 11.34 ms |
| Tortoise ORM | **142.2M** (127.1M + 15.1M) | 4 | 1.10 MiB | 1.36 ms | 10.88 ms |
| SQLAlchemy 2 | **142.4M** (128.0M + 14.4M) | 4 | 4.36 MiB | 1.26 ms | 13.08 ms |
| SQLModel | **157.3M** (142.6M + 14.7M) | 4 | 4.92 MiB | 0.78 ms | 14.51 ms |
| Django ORM | **180.9M** (165.1M + 15.7M) | 2 | 2.21 MiB | 0.76 ms | 12.28 ms |
| Piccolo ORM | **187.3M** (172.3M + 15.0M) | 4 | 1.28 MiB | 0.78 ms | 13.27 ms |
<!-- /dorm:bench -->

### 6. PostgreSQL ↔ Polars Bridge (`arrow_polars`)

![PostgreSQL to Polars export and ingest CPU instructions](../docs/assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Exp Instr (C + PG) | Exp Peak Py | Exp RTTs | Ing Instr (C + PG) | Ing Peak Py | Ing RTTs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **212.2M** (99.1M + 113.2M) | 8.7 KiB | 1 | **419.7M** (128.2M + 291.5M) | 7.0 KiB | 2 |
| Django ORM | **746.5M** (605.0M + 141.6M) | 12.56 MiB | 1 | **5.16B** (4.54B + 620.8M) | 17.45 MiB | 3 |
| Piccolo ORM | **858.8M** (739.2M + 119.5M) | 12.78 MiB | 2 | **9.43B** (7.88B + 1.55B) | 20.26 MiB | 7 |
| SQLDataclass | **897.1M** (754.6M + 142.5M) | 7.47 MiB | 3 | **4.94B** (2.68B + 2.26B) | 14.23 MiB | 4 |
| Peewee | **932.2M** (800.9M + 131.3M) | 10.64 MiB | 1 | **5.81B** (5.11B + 706.5M) | 29.19 MiB | 4 |
| SQLAlchemy 2 | **1.05B** (940.0M + 111.7M) | 12.64 MiB | 3 | **3.04B** (1.94B + 1.10B) | 18.74 MiB | 4 |
| Tortoise ORM | **1.08B** (962.5M + 117.9M) | 13.28 MiB | 2 | **4.43B** (3.13B + 1.30B) | 12.33 MiB | 4 |
| SQLModel | **2.22B** (2.10B + 119.7M) | 44.45 MiB | 3 | **3.06B** (1.95B + 1.12B) | 18.76 MiB | 4 |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **220.9M** (54.5M + 166.4M) | 891.6 KiB | 13.27 ms | 127.9 KiB / 107.8 KiB | 21.41 ms |
| SQLAlchemy 2 | **5** | **536.4M** (307.1M + 229.3M) | 3.94 MiB | 16.92 ms | 259.7 KiB / 112.3 KiB | 60.88 ms |
| SQLModel | **5** | **549.0M** (320.0M + 228.9M) | 4.15 MiB | 16.71 ms | 259.7 KiB / 112.3 KiB | 55.70 ms |
| Peewee | **7** | **851.1M** (648.9M + 202.3M) | 3.33 MiB | 14.23 ms | 304.7 KiB / 82.0 KiB | 68.21 ms |
| Piccolo ORM | **6** | **1.07B** (756.4M + 316.8M) | 2.64 MiB | 26.80 ms | 240.6 KiB / 141.8 KiB | 89.97 ms |
| Tortoise ORM | **7** | **1.13B** (798.2M + 333.1M) | 3.82 MiB | 15.83 ms | 459.2 KiB / 147.6 KiB | 97.09 ms |
| SQLDataclass | **4** | **1.51B** (1.24B + 270.4M) | 8.04 MiB | 13.60 ms | 325.8 KiB / 30.2 KiB | 107.7 ms |
| Django ORM | **6** | **3.25B** (2.60B + 650.4M) | 7.91 MiB | 20.15 ms | 262.0 KiB / 82.0 KiB | 222.9 ms |
<!-- /dorm:bench -->

### 8. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.5M** (1.8M + 1.7M) | 0.10 ms | 351 B / 1.7 KiB | 1.80 ms |
| Peewee | **5** | **7.5M** (3.2M + 4.3M) | 0.12 ms | 607 B / 1.7 KiB | 3.16 ms |
| SQLModel | **5** | **9.5M** (6.1M + 3.4M) | 0.11 ms | 287 B / 1.7 KiB | 3.65 ms |
| SQLAlchemy 2 | **5** | **9.9M** (6.0M + 4.0M) | 0.10 ms | 287 B / 1.7 KiB | 4.61 ms |
| SQLDataclass | **6** | **7.1M** (2.7M + 4.4M) | 0.09 ms | 575 B / 1.7 KiB | 3.47 ms |
| Piccolo ORM | **6** | **7.9M** (3.3M + 4.5M) | 0.12 ms | 316 B / 1.8 KiB | 3.32 ms |
| Django ORM | **6** | **8.9M** (4.0M + 4.9M) | 0.11 ms | 686 B / 1.8 KiB | 3.45 ms |
| Tortoise ORM | **7** | **9.5M** (4.5M + 5.0M) | 0.13 ms | 398 B / 1.9 KiB | 3.62 ms |
<!-- /dorm:bench -->

### 9. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| Piccolo ORM | **79.3M** (63.8M + 15.5M) | 1.57 MiB | **4** | 0.87 ms | 7.00 ms |
| **pgdorm** | **86.0M** (2.4M + 83.6M) | 253.2 KiB | **1** | 6.69 ms | 7.46 ms |
| SQLDataclass | **97.3M** (79.6M + 17.7M) | 983.4 KiB | **4** | 0.90 ms | 8.47 ms |
| SQLAlchemy 2 | **156.1M** (142.0M + 14.0M) | 4.41 MiB | **4** | 0.79 ms | 14.19 ms |
| Tortoise ORM | **168.9M** (153.4M + 15.5M) | 2.07 MiB | **4** | 0.83 ms | 12.23 ms |
| SQLModel | **171.4M** (156.7M + 14.7M) | 4.95 MiB | **4** | 0.76 ms | 14.79 ms |
| Peewee | **178.7M** (162.2M + 16.5M) | 2.85 MiB | **2** | 1.07 ms | 13.67 ms |
| Django ORM | **211.4M** (192.4M + 19.0M) | 3.12 MiB | **2** | 0.78 ms | 14.66 ms |
<!-- /dorm:bench -->

### 10. Reverse ETL via DuckDB (`reverse_etl_duckdb`)

![Reverse ETL via DuckDB CPU instructions](../docs/assets/art/diagrams/bench-reverse-etl.svg)

<!-- dorm:bench reverse_etl_duckdb -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **267.6M** (189.7M + 77.9M) | 82.0 KiB | 5 | 6.54 ms | 25.35 ms |
| Django ORM | **574.9M** (482.0M + 93.0M) | 6.27 MiB | 5 | 8.25 ms | 48.07 ms |
| Piccolo ORM | **653.3M** (566.4M + 86.9M) | 6.40 MiB | 6 | 9.09 ms | 49.49 ms |
| Peewee | **674.4M** (581.8M + 92.6M) | 5.31 MiB | 4 | 7.46 ms | 56.31 ms |
| SQLDataclass | **732.4M** (626.4M + 106.0M) | 3.72 MiB | 8 | 8.17 ms | 63.63 ms |
| Tortoise ORM | **742.0M** (648.1M + 94.0M) | 6.90 MiB | 7 | 7.83 ms | 56.51 ms |
| SQLAlchemy 2 | **827.5M** (741.5M + 86.0M) | 6.55 MiB | 6 | 9.18 ms | 69.34 ms |
| SQLModel | **1.42B** (1.33B + 86.9M) | 22.47 MiB | 6 | 8.31 ms | 109.7 ms |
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
