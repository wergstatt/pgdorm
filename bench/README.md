# `bench/` — Opinionated PostgreSQL 18 ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18 + Python 3.15 + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, Django, Tortoise, Piccolo, or Peewee — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, SQL plan hygiene, and zero-copy analytics — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and **🦀 Ferris' basement** deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 7 ORMs runs in a clean Python process so native physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`, `Tortoise.init`, Peewee `DatabaseProxy`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — multiply `RTTs × your DB ping` for your own network topology.
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; `<1%` IQR jitter on every workload except the 4-row checkout at up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->2.6%<!-- /dorm:benchval -->). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs.
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peers, zero raw SQL:** Every peer ORM uses its own fastest idiomatic ORM path (zero raw SQL strings, driver/parameter-limit batch sizes) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`)
- **Scale (`full`):** 10,000 OLTP/bulk · 2,000 JSON · 200×10 split/nested · 50,000 Polars · 1,000u+1,000i merge · 20×25 RLS · 20,000 DuckDB Reverse ETL · warmup=3, repeats=11 (medians)
- **Libraries:** **pgdorm** `0.1.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-11-28T15:53:15+00:00` · rev `rnktxvqkprro/179a5ebc70b8`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pg.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **1.2M** | 1.7M (Tortoise ORM) | 1.4× |
| [2. Bulk Insert (10k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **645.5M** | 783.5M (SQLModel) | 1.2× |
| [3. OLTP Read (10k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **141.1M** | 434.4M (Django ORM) | 3.1× |
| [4. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **13.8M** | 81.3M (Django ORM) | 5.9× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **2** vs 2 | **50.2M** | 121.6M (SQLAlchemy 2) | 2.4× |
| [6a. PG → Polars (50k)](../docs/benchmarks/arrow-polars.md) | **1** vs 1 | **249.3M** | 1.52B (Django ORM) | 6.1× |
| [6b. Polars → PG (50k)](../docs/benchmarks/arrow-polars.md) | **2** vs 3 | **253.7M** | 4.94B (SQLModel) | 19.5× |
| [7. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 5 | **118.9M** | 303.1M (SQLAlchemy 2) | 2.5× |
| [8. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **1.9M** | 3.2M (Peewee) | 1.7× |
| [9. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **2.7M** | 63.8M (Piccolo ORM) | 23.8× |
| [10. Reverse ETL DuckDB (20k)](../docs/benchmarks/reverse-etl-duckdb.md) | **5** vs 4 | **250.5M** | 794.9M (Django ORM) | 3.2× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pg.prepare()`)** | **1** | 1.2M | 0.45 ms | 502 B / 495 B | 2.50 ms (IQR 0.98) |
| **pgdorm (ad-hoc AST)** | **1** | 2.4M | 0.17 ms | 502 B / 495 B | 1.60 ms (IQR 1.18) |
| Peewee | **4** | 1.9M | 0.16 ms | 745 B / 234 B | 2.21 ms (IQR 0.36) |
| Django ORM | **4** | 2.4M | 0.09 ms | 568 B / 214 B | 2.71 ms (IQR 0.36) |
| SQLAlchemy 2 | **4** | 3.8M | 0.19 ms | 395 B / 201 B | 3.42 ms (IQR 1.32) |
| SQLModel | **4** | 4.4M | 0.17 ms | 395 B / 201 B | 3.19 ms (IQR 1.20) |
| Tortoise ORM | **5** | 1.7M | 0.19 ms | 551 B / 322 B | 2.67 ms (IQR 0.58) |
| Piccolo ORM | **5** | 2.6M | 0.17 ms | 467 B / 291 B | 2.55 ms (IQR 0.60) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->2.4M<!-- /dorm:benchval -->` instr) retires slightly more client instructions than Tortoise (`<!-- dorm:benchval pipeline_tx.tortoise.instr -->1.7M<!-- /dorm:benchval -->`) and Peewee (`<!-- dorm:benchval pipeline_tx.peewee.instr -->1.9M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->1.2M<!-- /dorm:benchval -->` instr** — beating every peer on CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–5<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | 645.5M | 1 | 16.25 ms | 528.5 KiB | 1 / 1 | 59.77 ms |
| SQLModel | 783.5M | 3 | 22.71 ms | 1.03 MiB | 1 / 5 | 90.99 ms |
| SQLAlchemy 2 | 790.0M | 3 | 22.77 ms | 1.03 MiB | 1 / 5 | 90.85 ms |
| Tortoise ORM | 1.37B | 4 | 25.17 ms | 1.02 MiB | 1 / 5 | 140.0 ms |
| Django ORM | 2.11B | 3 | 18.27 ms | 507.2 KiB | 5 / 5 | 163.9 ms |
| Peewee | 2.33B | 3 | 19.44 ms | 1.12 MiB | 5 / 5 | 199.3 ms |
| Piccolo ORM | 3.71B | 5 | 19.54 ms | 1.02 MiB | 5 / 5 | 312.0 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 141.1M | 383 B | 3.66 MiB | 1 | 6.31 ms | 14.89 ms |
| Django ORM | 434.4M | 532 B | 5.89 MiB | 1 | 4.68 ms | 32.06 ms |
| SQLAlchemy 2 | 522.5M | 1834 B | 19.54 MiB | 3 | 5.32 ms | 43.01 ms |
| Peewee | 539.4M | 923 B | 8.89 MiB | 1 | 7.33 ms | 42.47 ms |
| SQLModel | 615.7M | 2075 B | 21.84 MiB | 3 | 4.21 ms | 49.93 ms |
| Tortoise ORM | 739.7M | 543 B | 6.32 MiB | 2 | 4.51 ms | 51.71 ms |
| Piccolo ORM | 790.3M | 535 B | 8.46 MiB | 2 | 4.31 ms | 48.63 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pool.json()`)** | 13.8M | 261.5 KiB | 1 | 1.47 ms | 3.28 ms |
| **pgdorm (`pool.all()` + Pydantic)** | 67.9M | 980.8 KiB | 1 | 2.19 ms | 7.29 ms |
| Django ORM | 81.3M | 1.78 MiB | 1 | 1.09 ms | 6.80 ms |
| Peewee | 89.8M | 1.56 MiB | 1 | 2.21 ms | 8.29 ms |
| Piccolo ORM | 93.8M | 1.73 MiB | 2 | 1.51 ms | 8.10 ms |
| Tortoise ORM | 110.1M | 1.74 MiB | 2 | 1.56 ms | 8.87 ms |
| SQLAlchemy 2 | 121.3M | 3.97 MiB | 3 | 2.37 ms | 12.85 ms |
| SQLModel | 147.1M | 4.42 MiB | 3 | 1.44 ms | 14.06 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 50.2M | 2 | 1007.0 KiB | 0.91 ms | 5.84 ms |
| SQLAlchemy 2 | 121.6M | 4 | 4.42 MiB | 0.73 ms | 13.15 ms |
| Peewee | 126.6M | 2 | 1.93 MiB | 0.91 ms | 10.39 ms |
| Tortoise ORM | 126.6M | 4 | 1.11 MiB | 0.81 ms | 10.52 ms |
| SQLModel | 142.2M | 4 | 4.92 MiB | 0.81 ms | 14.06 ms |
| Django ORM | 170.9M | 2 | 2.21 MiB | 0.96 ms | 13.53 ms |
| Piccolo ORM | 172.6M | 4 | 1.34 MiB | 1.43 ms | 12.88 ms |
<!-- /dorm:bench -->

### 6. PostgreSQL ↔ Polars Bridge (`arrow_polars`)

![PostgreSQL to Polars export and ingest CPU instructions](../docs/assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Exp Instr | Exp Peak Py | Exp RTTs | Ing Instr | Ing Peak Py | Ing RTTs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 249.3M | 8.3 KiB | 1 | 253.7M | 7.0 KiB | 2 |
| Django ORM | 1.52B | 31.44 MiB | 1 | 11.36B | 43.35 MiB | 3 |
| Piccolo ORM | 1.84B | 32.17 MiB | 2 | 19.66B | 34.56 MiB | 12 |
| Peewee | 2.01B | 26.63 MiB | 1 | 12.81B | 41.88 MiB | 7 |
| SQLAlchemy 2 | 2.36B | 31.15 MiB | 3 | 4.98B | 31.41 MiB | 7 |
| Tortoise ORM | 2.40B | 32.70 MiB | 2 | 7.78B | 30.08 MiB | 4 |
| SQLModel | 5.66B | 110.60 MiB | 3 | 4.94B | 31.41 MiB | 7 |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 118.9M | 1.04 MiB | 13.24 ms | 127.9 KiB / 107.8 KiB | 25.06 ms |
| SQLAlchemy 2 | **5** | 303.1M | 3.94 MiB | 16.53 ms | 259.7 KiB / 112.3 KiB | 54.29 ms |
| SQLModel | **5** | 316.4M | 4.15 MiB | 16.75 ms | 259.7 KiB / 112.3 KiB | 55.30 ms |
| Peewee | **6** | 648.1M | 3.33 MiB | 14.62 ms | 207.9 KiB / 82.0 KiB | 69.94 ms |
| Piccolo ORM | **6** | 756.6M | 2.64 MiB | 26.55 ms | 240.6 KiB / 141.8 KiB | 89.11 ms |
| Tortoise ORM | **7** | 797.0M | 3.88 MiB | 16.14 ms | 476.8 KiB / 147.6 KiB | 95.57 ms |
| Django ORM | **6** | 2.60B | 7.99 MiB | 26.06 ms | 297.3 KiB / 82.0 KiB | 241.5 ms |
<!-- /dorm:bench -->

### 8. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 1.9M | 0.09 ms | 351 B / 1.7 KiB | 1.47 ms |
| Peewee | **5** | 3.2M | 0.11 ms | 621 B / 1.7 KiB | 3.21 ms |
| SQLAlchemy 2 | **5** | 5.9M | 0.12 ms | 287 B / 1.7 KiB | 4.24 ms |
| SQLModel | **5** | 6.1M | 0.11 ms | 287 B / 1.7 KiB | 3.84 ms |
| Piccolo ORM | **6** | 3.3M | 0.11 ms | 316 B / 1.8 KiB | 2.93 ms |
| Django ORM | **6** | 4.0M | 0.11 ms | 722 B / 1.8 KiB | 3.36 ms |
| Tortoise ORM | **7** | 4.5M | 0.15 ms | 398 B / 1.9 KiB | 3.54 ms |
<!-- /dorm:bench -->

### 9. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 2.7M | 246.1 KiB | **1** | 6.59 ms | 7.24 ms |
| Piccolo ORM | 63.8M | 1.50 MiB | **4** | 0.92 ms | 6.56 ms |
| SQLAlchemy 2 | 135.9M | 4.45 MiB | **4** | 1.78 ms | 15.08 ms |
| Tortoise ORM | 153.2M | 2.02 MiB | **4** | 0.84 ms | 12.39 ms |
| SQLModel | 156.2M | 4.94 MiB | **4** | 1.82 ms | 16.98 ms |
| Peewee | 162.4M | 2.83 MiB | **2** | 1.01 ms | 12.74 ms |
| Django ORM | 193.8M | 3.10 MiB | **2** | 0.76 ms | 14.68 ms |
<!-- /dorm:bench -->

### 10. Reverse ETL via DuckDB (`reverse_etl_duckdb`)

![Reverse ETL via DuckDB CPU instructions](../docs/assets/art/diagrams/bench-reverse-etl.svg)

<!-- dorm:bench reverse_etl_duckdb -->
| ORM | Instr | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 250.5M | 82.5 KiB | 5 | 21.82 ms | 32.11 ms |
| Django ORM | 794.9M | 12.56 MiB | 5 | 17.52 ms | 78.52 ms |
| Piccolo ORM | 952.4M | 12.79 MiB | 6 | 10.79 ms | 74.72 ms |
| Peewee | 997.4M | 10.64 MiB | 4 | 10.91 ms | 83.68 ms |
| Tortoise ORM | 1.15B | 13.29 MiB | 7 | 14.87 ms | 95.37 ms |
| SQLAlchemy 2 | 1.24B | 12.63 MiB | 6 | 16.47 ms | 106.5 ms |
| SQLModel | 2.38B | 44.49 MiB | 6 | 15.84 ms | 188.9 ms |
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

# 2. Quick smoke test (~15s across all 7 ORMs using testcontainers postgres:18-alpine)
uv run --no-sync python -m bench.run --scale quick

# 3. Full benchmark run (writes bench/results.json)
uv run --no-sync python -m bench.run --scale full --output bench/results.json

# 4. Regenerate SVG charts, tables in bench/README.md & docs/benchmarks/index.md, and verify
uv run --no-sync python tools/docsgen sync
uv run --no-sync python tools/docsgen check
```

Pass `--dsn postgresql://...` to target an existing PostgreSQL 18+ instance, or `--adapters pgdorm,sqlalchemy --scenarios pipeline_tx,bulk_read_oltp` to run a subset.
