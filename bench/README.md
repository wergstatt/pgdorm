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
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`)
- **Scale (`full`):** 10,000 OLTP/bulk · 2,000 JSON · 200×10 split/nested · 50,000 Polars · 1,000u+1,000i merge · 20×25 RLS · 20,000 DuckDB Reverse ETL · warmup=3, repeats=11 (medians)
- **Libraries:** **pgdorm** `0.7.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **SQLDataclass** `0.4.3` (psycopg3 (sync)) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-12-02T10:35:24+00:00` · rev `kpmqpywpmpkt/2ff74ae0a1cd`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pg.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **2.0M** | 1.7M (Tortoise ORM) | 0.9× |
| [2. Bulk Insert (10k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **623.7M** | 780.6M (SQLModel) | 1.3× |
| [3. OLTP Read (10k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **455.5M** | 258.3M (SQLDataclass) | 0.6× |
| [4. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **78.6M** | 73.8M (SQLDataclass) | 0.9× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **2** vs 2 | **109.2M** | 65.0M (SQLDataclass) | 0.6× |
| [6a. PG → Polars (50k)](../docs/benchmarks/arrow-polars.md) | **1** vs 1 | **1.07B** | 1.54B (Django ORM) | 1.4× |
| [6b. Polars → PG (50k)](../docs/benchmarks/arrow-polars.md) | **2** vs 3 | **1.70B** | 4.94B (SQLModel) | 2.9× |
| [7. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 4 | **173.0M** | 303.4M (SQLAlchemy 2) | 1.8× |
| [8. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **3.2M** | 2.7M (SQLDataclass) | 0.8× |
| [9. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **9.7M** | 63.7M (Piccolo ORM) | 6.6× |
| [10. Reverse ETL DuckDB (20k)](../docs/benchmarks/reverse-etl-duckdb.md) | **5** vs 4 | **596.2M** | 799.4M (Django ORM) | 1.3× |
| [11. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **82.1M** | 117.5M (SQLDataclass) | 1.4× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pg.prepare()`)** | **1** | 2.0M | 0.48 ms | 502 B / 495 B | 3.66 ms (IQR 1.39) |
| **pgdorm (ad-hoc AST)** | **1** | 3.9M | 0.45 ms | 502 B / 495 B | 3.58 ms (IQR 1.29) |
| SQLDataclass | **4** | 1.9M | 0.14 ms | 594 B / 206 B | 2.41 ms (IQR 0.44) |
| Peewee | **4** | 1.9M | 0.14 ms | 745 B / 234 B | 2.43 ms (IQR 0.52) |
| Django ORM | **4** | 2.4M | 0.10 ms | 568 B / 214 B | 2.79 ms (IQR 0.40) |
| SQLAlchemy 2 | **4** | 3.8M | 0.18 ms | 395 B / 201 B | 4.38 ms (IQR 2.14) |
| SQLModel | **4** | 4.4M | 0.16 ms | 395 B / 201 B | 3.52 ms (IQR 0.48) |
| Tortoise ORM | **5** | 1.7M | 0.16 ms | 551 B / 322 B | 3.43 ms (IQR 0.73) |
| Piccolo ORM | **5** | 2.5M | 0.16 ms | 467 B / 291 B | 2.94 ms (IQR 0.62) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->3.9M<!-- /dorm:benchval -->` instr) retires slightly more client instructions than Tortoise (`<!-- dorm:benchval pipeline_tx.tortoise.instr -->1.7M<!-- /dorm:benchval -->`) and Peewee (`<!-- dorm:benchval pipeline_tx.peewee.instr -->1.9M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->2.0M<!-- /dorm:benchval -->` instr** — beating every peer on CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–5<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | 623.7M | 1 | 15.48 ms | 528.5 KiB | 1 / 1 | 70.72 ms |
| SQLModel | 780.6M | 3 | 24.41 ms | 1.03 MiB | 1 / 5 | 95.45 ms |
| SQLAlchemy 2 | 781.7M | 3 | 23.70 ms | 1.03 MiB | 1 / 5 | 93.39 ms |
| SQLDataclass | 1.14B | 3 | 53.94 ms | 918.2 KiB | 1 / 5 | 157.2 ms |
| Tortoise ORM | 1.39B | 4 | 26.16 ms | 1.02 MiB | 1 / 5 | 142.7 ms |
| Django ORM | 2.10B | 3 | 16.82 ms | 507.2 KiB | 5 / 5 | 162.2 ms |
| Peewee | 2.33B | 3 | 18.36 ms | 1.12 MiB | 5 / 5 | 203.3 ms |
| Piccolo ORM | 3.71B | 5 | 17.44 ms | 1.02 MiB | 5 / 5 | 309.3 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | 258.3M | 364 B | 3.48 MiB | 3 | 5.22 ms | 22.95 ms |
| Django ORM | 436.4M | 532 B | 5.89 MiB | 1 | 5.42 ms | 32.92 ms |
| **pgdorm** | 455.5M | 383 B | 3.66 MiB | 1 | 7.99 ms | 49.05 ms |
| SQLAlchemy 2 | 522.3M | 1839 B | 19.58 MiB | 3 | 4.63 ms | 44.88 ms |
| Peewee | 543.9M | 923 B | 8.89 MiB | 1 | 5.11 ms | 40.79 ms |
| SQLModel | 617.4M | 2077 B | 21.85 MiB | 3 | 4.33 ms | 50.25 ms |
| Tortoise ORM | 748.4M | 544 B | 6.33 MiB | 2 | 4.68 ms | 52.11 ms |
| Piccolo ORM | 789.8M | 533 B | 8.43 MiB | 2 | 4.44 ms | 49.68 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | 73.8M | 943.7 KiB | 3 | 1.67 ms | 7.91 ms |
| **pgdorm (`pool.json()`)** | 78.6M | 262.4 KiB | 1 | 4.08 ms | 12.25 ms |
| Django ORM | 81.7M | 1.78 MiB | 1 | 1.72 ms | 7.44 ms |
| Peewee | 89.8M | 1.56 MiB | 1 | 1.65 ms | 7.96 ms |
| Piccolo ORM | 93.7M | 1.71 MiB | 2 | 1.51 ms | 8.20 ms |
| Tortoise ORM | 110.5M | 1.72 MiB | 2 | 1.52 ms | 9.53 ms |
| SQLAlchemy 2 | 120.4M | 3.97 MiB | 3 | 1.54 ms | 13.18 ms |
| **pgdorm (`pool.all()` + Pydantic)** | 131.9M | 981.0 KiB | 1 | 3.46 ms | 16.32 ms |
| SQLModel | 147.5M | 4.43 MiB | 3 | 1.56 ms | 15.51 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | 65.0M | 4 | 816.5 KiB | 0.79 ms | 7.71 ms |
| **pgdorm** | 109.2M | 2 | 1006.8 KiB | 2.75 ms | 15.69 ms |
| SQLAlchemy 2 | 121.6M | 4 | 4.42 MiB | 0.77 ms | 13.58 ms |
| Tortoise ORM | 126.5M | 4 | 1.16 MiB | 0.78 ms | 11.06 ms |
| Peewee | 127.3M | 2 | 1.93 MiB | 0.95 ms | 10.46 ms |
| SQLModel | 142.3M | 4 | 4.89 MiB | 0.92 ms | 15.82 ms |
| Django ORM | 165.9M | 2 | 2.21 MiB | 0.77 ms | 12.79 ms |
| Piccolo ORM | 172.1M | 4 | 1.26 MiB | 0.77 ms | 13.34 ms |
<!-- /dorm:bench -->

### 6. PostgreSQL ↔ Polars Bridge (`arrow_polars`)

![PostgreSQL to Polars export and ingest CPU instructions](../docs/assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Exp Instr | Exp Peak Py | Exp RTTs | Ing Instr | Ing Peak Py | Ing RTTs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 1.07B | 8.7 KiB | 1 | 1.70B | 7.0 KiB | 2 |
| Django ORM | 1.54B | 31.44 MiB | 1 | 11.35B | 43.35 MiB | 3 |
| Piccolo ORM | 1.84B | 32.21 MiB | 2 | 19.65B | 34.56 MiB | 12 |
| SQLDataclass | 1.90B | 18.75 MiB | 3 | 6.83B | 26.90 MiB | 7 |
| Peewee | 2.01B | 26.63 MiB | 1 | 12.84B | 41.88 MiB | 7 |
| SQLAlchemy 2 | 2.34B | 31.16 MiB | 3 | 4.95B | 31.41 MiB | 7 |
| Tortoise ORM | 2.40B | 32.71 MiB | 2 | 7.85B | 30.08 MiB | 4 |
| SQLModel | 5.69B | 110.58 MiB | 3 | 4.94B | 31.41 MiB | 7 |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 173.0M | 891.5 KiB | 13.46 ms | 127.9 KiB / 107.8 KiB | 31.52 ms |
| SQLAlchemy 2 | **5** | 303.4M | 3.94 MiB | 16.98 ms | 259.7 KiB / 112.3 KiB | 58.78 ms |
| SQLModel | **5** | 316.7M | 4.15 MiB | 16.95 ms | 259.7 KiB / 112.3 KiB | 57.25 ms |
| Peewee | **6** | 648.3M | 3.33 MiB | 14.12 ms | 207.9 KiB / 82.0 KiB | 69.79 ms |
| Piccolo ORM | **6** | 757.0M | 2.64 MiB | 26.36 ms | 240.6 KiB / 141.8 KiB | 89.82 ms |
| Tortoise ORM | **7** | 798.1M | 3.88 MiB | 15.34 ms | 476.8 KiB / 147.6 KiB | 96.67 ms |
| SQLDataclass | **4** | 1.24B | 8.04 MiB | 11.84 ms | 325.9 KiB / 30.2 KiB | 106.5 ms |
| Django ORM | **6** | 2.62B | 7.99 MiB | 19.75 ms | 297.3 KiB / 82.0 KiB | 231.7 ms |
<!-- /dorm:bench -->

### 8. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 3.2M | 0.11 ms | 351 B / 1.7 KiB | 2.75 ms |
| Peewee | **5** | 3.2M | 0.11 ms | 621 B / 1.7 KiB | 3.05 ms |
| SQLAlchemy 2 | **5** | 6.0M | 0.13 ms | 287 B / 1.7 KiB | 5.15 ms |
| SQLModel | **5** | 6.2M | 0.13 ms | 287 B / 1.7 KiB | 5.77 ms |
| SQLDataclass | **6** | 2.7M | 0.11 ms | 599 B / 1.7 KiB | 3.30 ms |
| Piccolo ORM | **6** | 3.3M | 0.13 ms | 316 B / 1.8 KiB | 3.29 ms |
| Django ORM | **6** | 4.0M | 0.13 ms | 722 B / 1.8 KiB | 3.72 ms |
| Tortoise ORM | **7** | 4.6M | 0.16 ms | 398 B / 1.9 KiB | 3.92 ms |
<!-- /dorm:bench -->

### 9. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 9.7M | 246.8 KiB | **1** | 6.52 ms | 7.86 ms |
| Piccolo ORM | 63.7M | 1.56 MiB | **4** | 0.90 ms | 6.97 ms |
| SQLDataclass | 79.6M | 971.1 KiB | **4** | 0.81 ms | 8.80 ms |
| SQLAlchemy 2 | 135.8M | 4.44 MiB | **4** | 0.98 ms | 15.84 ms |
| Tortoise ORM | 153.1M | 2.05 MiB | **4** | 0.90 ms | 12.94 ms |
| SQLModel | 156.4M | 4.95 MiB | **4** | 1.46 ms | 19.07 ms |
| Peewee | 163.3M | 2.83 MiB | **2** | 1.57 ms | 13.76 ms |
| Django ORM | 193.2M | 3.10 MiB | **2** | 0.82 ms | 14.94 ms |
<!-- /dorm:bench -->

### 10. Reverse ETL via DuckDB (`reverse_etl_duckdb`)

![Reverse ETL via DuckDB CPU instructions](../docs/assets/art/diagrams/bench-reverse-etl.svg)

<!-- dorm:bench reverse_etl_duckdb -->
| ORM | Instr | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 596.2M | 81.4 KiB | 5 | 15.11 ms | 75.08 ms |
| Django ORM | 799.4M | 12.56 MiB | 5 | 16.07 ms | 76.08 ms |
| Piccolo ORM | 952.2M | 12.78 MiB | 6 | 10.61 ms | 76.87 ms |
| Peewee | 999.8M | 10.64 MiB | 4 | 11.96 ms | 87.13 ms |
| SQLDataclass | 1.02B | 7.47 MiB | 8 | 15.54 ms | 97.55 ms |
| Tortoise ORM | 1.15B | 13.28 MiB | 7 | 12.34 ms | 92.66 ms |
| SQLAlchemy 2 | 1.23B | 12.64 MiB | 6 | 16.09 ms | 109.9 ms |
| SQLModel | 2.39B | 44.43 MiB | 6 | 13.91 ms | 194.7 ms |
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
