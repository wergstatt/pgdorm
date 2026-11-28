# `bench/` — Opinionated PostgreSQL 18 ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18 + Python 3.15 + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, Django, Tortoise, Piccolo, or Peewee — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, SQL plan hygiene, and zero-copy analytics — and to be equally honest wherever `pgdorm` does *not* come out ahead.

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
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`)
- **Scale (`full`):** 10,000 OLTP/bulk · 2,000 JSON · 200×10 split-load · 50,000 Polars · 1,000u+1,000i merge · warmup=3, repeats=11 (medians)
- **Libraries:** **pgdorm** `0.1.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.3` (psycopg3) · **Tortoise ORM** `1.1.9` (asyncpg) · **Piccolo ORM** `1.39.0` (asyncpg) · **Peewee** `4.5.3` (psycopg3)
- **Snapshot:** `2026-11-28T14:02:29+00:00` · rev `roklorusqzlo/2aff6b6f0831`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | Metric | `pgdorm` | Best Peer ORM | Median Peer | Ratio vs Best Peer |
| :--- | :--- | ---: | ---: | ---: | ---: |
| 1. Multi-Stmt Transaction | Wire RTTs | **1 RTT** | 4 RTTs (SQLAlchemy 2) | 4 RTTs | 4.0× |
| 2. Bulk Insert (10k) | Client CPU instr | **623.6M** | 775.5M (SQLModel) | 2.11B | 1.2× |
| 3. OLTP Read (10k) | Retained heap | **383 B/row** | 530 B/row (Piccolo ORM) | 923 B/row | 1.4× |
| 4. API JSON (2k) | Client CPU instr | **13.7M** | 81.6M (Django ORM) | 111.1M | 6.0× |
| 5. Split Load (200+2k) | Client CPU instr | **50.0M** | 121.6M (SQLAlchemy 2) | 142.4M | 2.4× |
| 6a. PG → Polars (50k) | Client CPU instr | **245.1M** | 1.53B (Django ORM) | 2.34B | 6.2× |
| 6b. Polars → PG (50k) | Client CPU instr | **253.8M** | 4.90B (SQLModel) | 11.36B | 19.3× |
| 7. Nightly Merge (2k) | Wire RTTs | **1 RTT** | 5 RTTs (SQLAlchemy 2) | 6 RTTs | 5.0× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM | Wire RTTs | Client CPU Instr | CPU Cycles | Wire Sent / Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 2.4M | 2.0M | 502 B / 495 B | 3.30 ms (±1.47) |
| Peewee | **4** | 1.9M | 2.0M | 745 B / 234 B | 2.79 ms (±1.07) |
| Django ORM | **4** | 2.4M | 2.6M | 568 B / 214 B | 5.34 ms (±4.92) |
| SQLAlchemy 2 | **4** | 3.8M | 4.3M | 395 B / 201 B | 6.47 ms (±1.09) |
| SQLModel | **4** | 4.4M | 4.7M | 395 B / 201 B | 6.59 ms (±1.59) |
| Tortoise ORM | **5** | 1.7M | 2.0M | 551 B / 322 B | 2.83 ms (±1.95) |
| Piccolo ORM | **5** | 2.5M | 2.1M | 465 B / 291 B | 2.88 ms (±1.05) |
<!-- /dorm:bench -->

*Honest note:* On 0 ms localhost, Tortoise (`1.62M` instr), Peewee (`1.77M`), and Django (`2.10M`) retire slightly fewer client CPU instructions than `pgdorm` (`2.24M`) on this tiny 4-row checkout because `pgdorm` compiles four un-prepared ASTs per call across PyO3/Tokio. `pgdorm`'s advantage here is **1 RTT vs 4–5 RTTs**, which dominates over any real network link.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | CPU Instr | RTTs | Wire Sent | Insert Shapes | IN/ANY Shapes | Localhost ms |
| :--- | ---: | ---: | ---: | :---: | :---: | ---: |
| **pgdorm** | 623.6M | 1 | 528.5 KiB | 1 | 1 | 58.65 ms |
| SQLModel | 775.5M | 3 | 1.03 MiB | 1 | 5 | 91.97 ms |
| SQLAlchemy 2 | 781.7M | 3 | 1.03 MiB | 1 | 5 | 90.83 ms |
| Tortoise ORM | 1.37B | 13 | 1.02 MiB | 1 | 5 | 170.8 ms |
| Django ORM | 2.11B | 12 | 509.8 KiB | 5 | 5 | 176.9 ms |
| Peewee | 2.28B | 12 | 547.5 KiB | 5 | 5 | 217.7 ms |
| Piccolo ORM | 3.68B | 13 | 1007.9 KiB | 5 | 5 | 312.4 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | CPU Instr | Retained (B/row) | Peak Py Heap | RTTs | Wire Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 139.7M | 383 B | 3.66 MiB | 1 | 713.9 KiB | 12.88 ms |
| Django ORM | 433.2M | 532 B | 5.89 MiB | 1 | 770.8 KiB | 35.66 ms |
| SQLAlchemy 2 | 522.2M | 1839 B | 19.59 MiB | 3 | 714.0 KiB | 43.15 ms |
| Peewee | 544.8M | 923 B | 8.89 MiB | 1 | 741.5 KiB | 44.23 ms |
| SQLModel | 616.2M | 2082 B | 21.90 MiB | 3 | 714.0 KiB | 53.11 ms |
| Tortoise ORM | 753.4M | 550 B | 6.39 MiB | 2 | 714.1 KiB | 53.63 ms |
| Piccolo ORM | 790.5M | 530 B | 8.41 MiB | 2 | 714.1 KiB | 53.59 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | CPU Instr | Peak Py Heap | RTTs | Wire Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pool.json()`)** | 13.7M | 261.5 KiB | 1 | 142.8 KiB | 3.21 ms |
| **pgdorm (`pool.all()` + Pydantic)** | 67.3M | 980.8 KiB | 1 | 142.8 KiB | 9.11 ms |
| Django ORM | 81.6M | 1.78 MiB | 1 | 153.4 KiB | 11.62 ms |
| Peewee | 90.4M | 1.56 MiB | 1 | 147.6 KiB | 10.91 ms |
| Piccolo ORM | 94.2M | 1.71 MiB | 2 | 142.9 KiB | 10.75 ms |
| Tortoise ORM | 111.1M | 1.68 MiB | 2 | 142.9 KiB | 12.19 ms |
| SQLAlchemy 2 | 120.3M | 3.97 MiB | 3 | 142.8 KiB | 13.97 ms |
| SQLModel | 146.7M | 4.42 MiB | 3 | 142.8 KiB | 18.19 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | CPU Instr | Wire RTTs | Peak Py Heap | Wire Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 50.0M | 2 | 1005.0 KiB | 183.7 KiB | 5.53 ms |
| SQLAlchemy 2 | 121.6M | 4 | 4.42 MiB | 183.7 KiB | 14.77 ms |
| Peewee | 126.3M | 2 | 1.93 MiB | 142.7 KiB | 12.83 ms |
| Tortoise ORM | 126.8M | 4 | 1.15 MiB | 183.9 KiB | 12.07 ms |
| SQLModel | 142.4M | 4 | 4.92 MiB | 183.7 KiB | 20.50 ms |
| Django ORM | 165.9M | 2 | 2.21 MiB | 142.7 KiB | 17.28 ms |
| Piccolo ORM | 172.1M | 4 | 1.35 MiB | 183.9 KiB | 16.29 ms |
<!-- /dorm:bench -->

### 6. PostgreSQL ↔ Polars Bridge (`arrow_polars`)

![PostgreSQL to Polars export and ingest CPU instructions](../docs/assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Export Instr | Export Peak Py | Export ms | Ingest Instr | Wire Sent | Ingest ms |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 245.1M | 9.3 KiB | 39.19 ms | 253.8M | 2.68 MiB | 74.69 ms |
| Django ORM | 1.53B | 31.44 MiB | 127.7 ms | 11.36B | 2.53 MiB | 909.4 ms |
| Piccolo ORM | 1.84B | 32.03 MiB | 135.3 ms | 19.45B | 4.92 MiB | 1699.0 ms |
| Peewee | 2.03B | 26.63 MiB | 162.1 ms | 12.44B | 2.76 MiB | 1240.3 ms |
| SQLAlchemy 2 | 2.34B | 31.20 MiB | 179.3 ms | 4.94B | 5.16 MiB | 534.7 ms |
| Tortoise ORM | 2.42B | 32.71 MiB | 169.6 ms | 7.79B | 5.16 MiB | 900.1 ms |
| SQLModel | 5.66B | 110.63 MiB | 500.2 ms | 4.90B | 5.16 MiB | 533.4 ms |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | Wire RTTs | CPU Instr | Peak Py Heap | Wire Sent / Recv | Localhost ms |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | 116.2M | 1.04 MiB | 127.9 KiB / 107.8 KiB | 24.88 ms |
| SQLAlchemy 2 | **5** | 304.5M | 3.94 MiB | 259.7 KiB / 112.3 KiB | 53.79 ms |
| SQLModel | **5** | 316.8M | 4.15 MiB | 259.7 KiB / 112.3 KiB | 53.78 ms |
| Peewee | **6** | 649.8M | 3.33 MiB | 207.9 KiB / 82.0 KiB | 71.27 ms |
| Piccolo ORM | **6** | 759.6M | 2.64 MiB | 240.6 KiB / 141.8 KiB | 92.13 ms |
| Tortoise ORM | **7** | 799.4M | 3.89 MiB | 476.8 KiB / 147.6 KiB | 96.72 ms |
| Django ORM | **6** | 2.60B | 7.99 MiB | 297.3 KiB / 82.0 KiB | 234.3 ms |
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

## Profiling with Python 3.15 Tachyon (`bench/profile.py`)

For interactive flamegraphs, line-level heatmaps, GIL-contention analysis, or differential before/after profiles powered by Python 3.15's built-in **Tachyon** sampling profiler (`profiling.sampling`, PEP 799):

```bash
# Inspect the generated Tachyon command without executing
uv run --no-sync python -m bench.profile --orm pgdorm --scenario bulk_read_oltp --dry-run

# Profile a built-in workload (native Rust/C frames + CPU mode -> HTML flamegraph)
uv run --no-sync python -m bench.profile --orm pgdorm --scenario bulk_read_oltp \
  --format flamegraph -o /tmp/pgdorm-read.html

# Profile any custom script with GIL contention & bytecode specialization opcodes
uv run --no-sync python -m bench.profile --mode gil --opcodes --format heatmap \
  -o /tmp/app-heatmap -- path/to/your_script.py
```

> **macOS note:** Out-of-process sampling requires elevated privileges (`sudo -E`) unless your Python binary carries the `com.apple.security.cs.debugger` entitlement. `bench/profile.py` automatically prints the ready-to-run `sudo -E` command if macOS denies process-memory access.
