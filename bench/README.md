# `bench/` — Opinionated PostgreSQL 18 ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18 + Python 3.15 + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, Django, Tortoise, Piccolo, or Peewee — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, SQL plan hygiene, and zero-copy analytics — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and **🦀 Ferris' basement** deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 7 ORMs runs in a clean Python process so native physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`, `Tortoise.init`, Peewee `DatabaseProxy`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — multiply `RTTs × your DB ping` for your own network topology.
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; `<1%` IQR jitter on every workload except the 4-row checkout at up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->1.7%<!-- /dorm:benchval -->). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs.
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peers, zero raw SQL:** Every peer ORM uses its own fastest idiomatic ORM path (zero raw SQL strings, driver/parameter-limit batch sizes) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`)
- **Scale (`full`):** 10,000 OLTP/bulk · 2,000 JSON · 200×10 split-load · 50,000 Polars · 1,000u+1,000i merge · warmup=3, repeats=11 (medians)
- **Libraries:** **pgdorm** `0.1.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-11-28T14:48:58+00:00` · rev `zyppomksoons/7638e00e466a`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| 1. Multi-Stmt Transaction | **1** vs 4 | **2.4M** | 1.7M (Tortoise ORM) | 0.7× |
| 2. Bulk Insert (10k) | **1** vs 3 | **643.9M** | 781.1M (SQLAlchemy 2) | 1.2× |
| 3. OLTP Read (10k) | **1** vs 1 | **139.8M** | 435.4M (Django ORM) | 3.1× |
| 4. API JSON (2k) | **1** vs 1 | **14.0M** | 81.6M (Django ORM) | 5.8× |
| 5. Split Load (200+2k) | **2** vs 2 | **50.0M** | 121.5M (SQLAlchemy 2) | 2.4× |
| 6a. PG → Polars (50k) | **1** vs 1 | **247.4M** | 1.53B (Django ORM) | 6.2× |
| 6b. Polars → PG (50k) | **2** vs 3 | **253.8M** | 4.94B (SQLModel) | 19.5× |
| 7. Nightly Merge (2k) | **1** vs 5 | **119.3M** | 304.5M (SQLAlchemy 2) | 2.6× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM | RTTs | Instr | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 2.4M | 0.44 ms | 502 B / 495 B | 2.42 ms (IQR 0.56) |
| Peewee | **4** | 1.9M | 0.14 ms | 745 B / 234 B | 2.04 ms (IQR 0.78) |
| Django ORM | **4** | 2.4M | 0.08 ms | 568 B / 214 B | 2.61 ms (IQR 0.66) |
| SQLAlchemy 2 | **4** | 3.8M | 0.31 ms | 395 B / 201 B | 4.32 ms (IQR 1.62) |
| SQLModel | **4** | 4.4M | 0.18 ms | 395 B / 201 B | 3.69 ms (IQR 1.25) |
| Tortoise ORM | **5** | 1.7M | 0.17 ms | 551 B / 322 B | 2.63 ms (IQR 0.41) |
| Piccolo ORM | **5** | 2.5M | 0.15 ms | 465 B / 291 B | 2.71 ms (IQR 0.54) |
<!-- /dorm:bench -->

*Honest note:* On 0 ms localhost, Tortoise (`<!-- dorm:benchval pipeline_tx.tortoise.instr -->1.7M<!-- /dorm:benchval -->` instr), Peewee (`<!-- dorm:benchval pipeline_tx.peewee.instr -->1.9M<!-- /dorm:benchval -->`), and Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`) retire slightly fewer client CPU instructions than `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->2.4M<!-- /dorm:benchval -->`) on this tiny 4-row checkout because `pgdorm` compiles four un-prepared ASTs per call across PyO3/Tokio. `pgdorm`'s advantage here is **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–5<!-- /dorm:benchval --> RTTs**, which dominates over any real network link.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | 643.9M | 1 | 15.91 ms | 528.5 KiB | 1 / 1 | 59.40 ms |
| SQLAlchemy 2 | 781.1M | 3 | 22.01 ms | 1.03 MiB | 1 / 5 | 89.49 ms |
| SQLModel | 783.3M | 3 | 21.78 ms | 1.03 MiB | 1 / 5 | 89.32 ms |
| Tortoise ORM | 1.37B | 4 | 24.99 ms | 1.02 MiB | 1 / 5 | 138.4 ms |
| Django ORM | 2.10B | 3 | 20.55 ms | 507.2 KiB | 5 / 5 | 162.9 ms |
| Peewee | 2.33B | 3 | 19.71 ms | 1.12 MiB | 5 / 5 | 199.9 ms |
| Piccolo ORM | 3.72B | 5 | 19.39 ms | 1.02 MiB | 5 / 5 | 312.6 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 139.8M | 383 B | 3.66 MiB | 1 | 4.12 ms | 12.56 ms |
| Django ORM | 435.4M | 532 B | 5.89 MiB | 1 | 5.42 ms | 32.73 ms |
| SQLAlchemy 2 | 522.1M | 1839 B | 19.58 MiB | 3 | 4.45 ms | 41.96 ms |
| Peewee | 540.5M | 923 B | 8.89 MiB | 1 | 4.91 ms | 40.51 ms |
| SQLModel | 617.4M | 2079 B | 21.87 MiB | 3 | 5.97 ms | 50.15 ms |
| Tortoise ORM | 746.2M | 548 B | 6.37 MiB | 2 | 4.34 ms | 50.62 ms |
| Piccolo ORM | 789.9M | 533 B | 8.43 MiB | 2 | 4.17 ms | 49.47 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pool.json()`)** | 14.0M | 261.5 KiB | 1 | 1.84 ms | 3.16 ms |
| **pgdorm (`pool.all()` + Pydantic)** | 67.8M | 980.8 KiB | 1 | 2.91 ms | 8.13 ms |
| Django ORM | 81.6M | 1.78 MiB | 1 | 2.46 ms | 8.19 ms |
| Peewee | 89.9M | 1.56 MiB | 1 | 1.57 ms | 7.87 ms |
| Piccolo ORM | 93.8M | 1.70 MiB | 2 | 0.82 ms | 7.25 ms |
| Tortoise ORM | 110.2M | 1.72 MiB | 2 | 1.57 ms | 8.91 ms |
| SQLAlchemy 2 | 120.7M | 3.96 MiB | 3 | 3.10 ms | 12.66 ms |
| SQLModel | 146.9M | 4.43 MiB | 3 | 2.76 ms | 16.07 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 50.0M | 2 | 1005.1 KiB | 0.83 ms | 5.49 ms |
| SQLAlchemy 2 | 121.5M | 4 | 4.39 MiB | 2.32 ms | 13.87 ms |
| Tortoise ORM | 127.0M | 4 | 1.09 MiB | 0.76 ms | 10.81 ms |
| Peewee | 127.8M | 2 | 1.93 MiB | 1.36 ms | 10.65 ms |
| SQLModel | 142.3M | 4 | 4.87 MiB | 1.31 ms | 14.29 ms |
| Django ORM | 165.6M | 2 | 2.21 MiB | 2.11 ms | 15.10 ms |
| Piccolo ORM | 173.0M | 4 | 1.39 MiB | 1.32 ms | 13.26 ms |
<!-- /dorm:bench -->

### 6. PostgreSQL ↔ Polars Bridge (`arrow_polars`)

![PostgreSQL to Polars export and ingest CPU instructions](../docs/assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Exp Instr | Exp Peak Py | Exp RTTs | Ing Instr | Ing Peak Py | Ing RTTs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 247.4M | 8.3 KiB | 1 | 253.8M | 7.0 KiB | 2 |
| Django ORM | 1.53B | 31.44 MiB | 1 | 11.35B | 43.35 MiB | 3 |
| Piccolo ORM | 1.84B | 32.21 MiB | 2 | 19.70B | 34.56 MiB | 12 |
| Peewee | 2.02B | 26.63 MiB | 1 | 12.81B | 41.88 MiB | 7 |
| SQLAlchemy 2 | 2.35B | 31.18 MiB | 3 | 4.94B | 31.41 MiB | 7 |
| Tortoise ORM | 2.40B | 32.73 MiB | 2 | 7.74B | 30.05 MiB | 4 |
| SQLModel | 5.69B | 110.61 MiB | 3 | 4.94B | 31.42 MiB | 7 |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 119.3M | 1.04 MiB | 13.12 ms | 127.9 KiB / 107.8 KiB | 24.71 ms |
| SQLAlchemy 2 | **5** | 304.5M | 3.94 MiB | 16.90 ms | 259.7 KiB / 112.3 KiB | 54.20 ms |
| SQLModel | **5** | 318.3M | 4.15 MiB | 16.49 ms | 259.7 KiB / 112.3 KiB | 55.17 ms |
| Peewee | **6** | 649.2M | 3.33 MiB | 14.95 ms | 207.9 KiB / 82.0 KiB | 71.24 ms |
| Piccolo ORM | **6** | 760.2M | 2.64 MiB | 27.02 ms | 240.6 KiB / 141.8 KiB | 90.40 ms |
| Tortoise ORM | **7** | 800.5M | 3.87 MiB | 16.24 ms | 476.8 KiB / 147.6 KiB | 96.73 ms |
| Django ORM | **6** | 2.61B | 7.99 MiB | 25.16 ms | 297.3 KiB / 82.0 KiB | 241.2 ms |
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
