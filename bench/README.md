# `bench/` — Opinionated PostgreSQL 18 ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18 + Python 3.14 + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, Django, Tortoise, Piccolo, or Peewee — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, SQL plan hygiene, and zero-copy analytics — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and **🦀 Ferris' basement** deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 7 ORMs runs in a clean Python process so native physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`, `Tortoise.init`, Peewee `DatabaseProxy`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 wire via a local thread-hosted TCP proxy counting frontend `Sync` (`S`) and `SimpleQuery` (`Q`) frames. No artificial sleep delays — multiply `RTTs × your DB ping` for your own network topology.
  - **Hardware CPU instructions & cycles:** Read unprivileged via macOS `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions, with `<1%` IQR jitter). Falls back to `time.process_time_ns()` on Linux.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`B/row`) and peak Python heap are always measured in a dedicated pass outside timing/CPU runs.
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peers, zero raw SQL:** Every peer ORM uses its own fastest idiomatic ORM path (zero raw SQL strings) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.14.5` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`)
- **Scale (`full`):** 10,000 OLTP/bulk · 2,000 JSON · 200×10 split-load · 50,000 Polars · 1,000u+1,000i merge · warmup=3, repeats=11 (medians)
- **Libraries:** **pgdorm** `0.1.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-11-28T12:46:13+00:00` · rev `yzlxksqnnslr/127a1933a4bf`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | Metric | `pgdorm` | Best Peer ORM | Median Peer | Ratio vs Best Peer |
| :--- | :--- | ---: | ---: | ---: | ---: |
| 1. Multi-Stmt Transaction | Wire RTTs | **1 RTT** | 4 RTTs (SQLAlchemy 2) | 4 RTTs | 4.0× |
| 2. Bulk Insert (10k) | Client CPU instr | **554.5M** | 714.8M (SQLModel) | 1.85B | 1.3× |
| 3. OLTP Read (10k) | Retained heap | **385 B/row** | 532 B/row (Piccolo ORM) | 926 B/row | 1.4× |
| 4. API JSON (2k) | Client CPU instr | **14.0M** | 81.7M (Django ORM) | 109.9M | 5.8× |
| 5. Split Load (200+2k) | Client CPU instr | **48.4M** | 112.0M (SQLAlchemy 2) | 129.8M | 2.3× |
| 6a. PG → Polars (50k) | Client CPU instr | **248.2M** | 1.45B (Django ORM) | 2.26B | 5.9× |
| 6b. Polars → PG (50k) | Client CPU instr | **257.4M** | 4.60B (SQLModel) | 10.11B | 17.9× |
| 7. Nightly Merge (2k) | Wire RTTs | **1 RTT** | 5 RTTs (SQLAlchemy 2) | 6 RTTs | 5.0× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM | Wire RTTs | Client CPU Instr | CPU Cycles | Wire Sent / Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 2.2M | 2.3M | 502 B / 495 B | 2.74 ms (±4.43) |
| Peewee | **4** | 1.8M | 2.0M | 745 B / 234 B | 2.70 ms (±0.88) |
| Django ORM | **4** | 2.1M | 2.4M | 568 B / 214 B | 4.85 ms (±3.01) |
| SQLAlchemy 2 | **4** | 3.4M | 4.3M | 395 B / 201 B | 6.36 ms (±2.38) |
| SQLModel | **4** | 3.9M | 5.0M | 395 B / 201 B | 3.88 ms (±4.05) |
| Tortoise ORM | **5** | 1.6M | 2.8M | 551 B / 322 B | 5.78 ms (±6.46) |
| Piccolo ORM | **5** | 2.3M | 2.1M | 465 B / 291 B | 2.79 ms (±0.70) |
<!-- /dorm:bench -->

*Honest note:* On 0 ms localhost, Tortoise (`1.62M` instr), Peewee (`1.77M`), and Django (`2.10M`) retire slightly fewer client CPU instructions than `pgdorm` (`2.24M`) on this tiny 4-row checkout because `pgdorm` compiles four un-prepared ASTs per call across PyO3/Tokio. `pgdorm`'s advantage here is **1 RTT vs 4–5 RTTs**, which dominates over any real network link.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | CPU Instr | RTTs | Wire Sent | Insert Shapes | IN/ANY Shapes | Localhost ms |
| :--- | ---: | ---: | ---: | :---: | :---: | ---: |
| **pgdorm** | 554.5M | 1 | 528.5 KiB | 1 | 1 | 54.02 ms |
| SQLModel | 714.8M | 3 | 1.03 MiB | 1 | 5 | 89.05 ms |
| SQLAlchemy 2 | 719.4M | 3 | 1.03 MiB | 1 | 5 | 86.37 ms |
| Tortoise ORM | 1.23B | 13 | 1.02 MiB | 1 | 5 | 164.8 ms |
| Django ORM | 1.85B | 12 | 509.8 KiB | 5 | 5 | 168.9 ms |
| Peewee | 2.09B | 12 | 547.5 KiB | 5 | 5 | 200.9 ms |
| Piccolo ORM | 3.18B | 13 | 1007.9 KiB | 5 | 5 | 288.3 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | CPU Instr | Retained (B/row) | Peak Py Heap | RTTs | Wire Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 150.1M | 385 B | 3.68 MiB | 1 | 713.9 KiB | 15.58 ms |
| Django ORM | 406.1M | 535 B | 5.92 MiB | 1 | 770.8 KiB | 34.38 ms |
| Peewee | 481.9M | 926 B | 8.91 MiB | 1 | 741.5 KiB | 39.70 ms |
| SQLAlchemy 2 | 482.8M | 1831 B | 19.51 MiB | 3 | 714.0 KiB | 42.73 ms |
| SQLModel | 563.0M | 2076 B | 21.84 MiB | 3 | 714.0 KiB | 49.06 ms |
| Tortoise ORM | 669.4M | 553 B | 6.41 MiB | 2 | 714.1 KiB | 50.50 ms |
| Piccolo ORM | 708.6M | 532 B | 8.43 MiB | 2 | 714.1 KiB | 49.77 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | CPU Instr | Peak Py Heap | RTTs | Wire Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pool.json()`)** | 14.0M | 261.3 KiB | 1 | 142.8 KiB | 2.97 ms |
| **pgdorm (`pool.all()` + Pydantic)** | 65.8M | 1004.6 KiB | 1 | 142.8 KiB | 9.97 ms |
| Django ORM | 81.7M | 1.80 MiB | 1 | 153.4 KiB | 11.12 ms |
| Peewee | 89.5M | 1.58 MiB | 1 | 147.6 KiB | 9.97 ms |
| Piccolo ORM | 94.3M | 1.68 MiB | 2 | 142.9 KiB | 11.01 ms |
| Tortoise ORM | 109.9M | 1.74 MiB | 2 | 142.9 KiB | 12.44 ms |
| SQLAlchemy 2 | 111.8M | 3.99 MiB | 3 | 142.8 KiB | 13.90 ms |
| SQLModel | 134.8M | 4.45 MiB | 3 | 142.8 KiB | 17.49 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | CPU Instr | Wire RTTs | Peak Py Heap | Wire Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 48.4M | 2 | 1.00 MiB | 183.7 KiB | 5.70 ms |
| SQLAlchemy 2 | 112.0M | 4 | 4.43 MiB | 183.7 KiB | 14.67 ms |
| Peewee | 113.0M | 2 | 1.95 MiB | 142.7 KiB | 12.52 ms |
| Tortoise ORM | 114.5M | 4 | 1.09 MiB | 183.9 KiB | 13.34 ms |
| SQLModel | 129.8M | 4 | 4.91 MiB | 183.7 KiB | 17.28 ms |
| Django ORM | 145.2M | 2 | 2.23 MiB | 142.7 KiB | 15.06 ms |
| Piccolo ORM | 151.5M | 4 | 1.33 MiB | 183.9 KiB | 14.17 ms |
<!-- /dorm:bench -->

### 6. PostgreSQL ↔ Polars Bridge (`arrow_polars`)

![PostgreSQL to Polars export and ingest CPU instructions](../docs/assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Export Instr | Export Peak Py | Export ms | Ingest Instr | Wire Sent | Ingest ms |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 248.2M | 9.0 KiB | 40.23 ms | 257.4M | 2.68 MiB | 76.13 ms |
| Django ORM | 1.45B | 31.46 MiB | 131.6 ms | 10.11B | 2.53 MiB | 855.4 ms |
| Piccolo ORM | 1.76B | 32.25 MiB | 126.8 ms | 16.98B | 4.92 MiB | 1533.3 ms |
| Peewee | 1.90B | 26.66 MiB | 159.2 ms | 11.45B | 2.76 MiB | 1102.0 ms |
| SQLAlchemy 2 | 2.26B | 31.16 MiB | 166.6 ms | 4.61B | 5.16 MiB | 511.6 ms |
| Tortoise ORM | 2.29B | 32.73 MiB | 160.9 ms | 7.05B | 5.16 MiB | 858.9 ms |
| SQLModel | 5.13B | 110.61 MiB | 473.2 ms | 4.60B | 5.16 MiB | 527.8 ms |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | Wire RTTs | CPU Instr | Peak Py Heap | Wire Sent / Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 108.8M | 1.04 MiB | 127.9 KiB / 107.8 KiB | 24.75 ms |
| SQLAlchemy 2 | **5** | 280.1M | 3.94 MiB | 259.7 KiB / 112.3 KiB | 51.73 ms |
| SQLModel | **5** | 289.2M | 4.15 MiB | 259.7 KiB / 112.3 KiB | 53.77 ms |
| Peewee | **6** | 591.5M | 3.36 MiB | 207.9 KiB / 82.0 KiB | 64.93 ms |
| Piccolo ORM | **6** | 654.7M | 2.66 MiB | 240.6 KiB / 141.8 KiB | 82.00 ms |
| Tortoise ORM | **7** | 719.1M | 3.86 MiB | 476.8 KiB / 147.6 KiB | 93.86 ms |
| Django ORM | **6** | 2.34B | 7.99 MiB | 297.3 KiB / 82.0 KiB | 226.1 ms |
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
