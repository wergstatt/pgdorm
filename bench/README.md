# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18+ + Python 3.15+ + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, or Django — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, and SQL plan hygiene — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and **🦀 Ferris' basement** deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 4 ORMs runs in a clean Python process so native physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->2.2%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own idiomatic ORM query builder (using minimal `set_config` calls only where an ORM lacks a typed RLS helper, and library-safe batch chunking where required) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `18.7` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 2,000 JSON · 200×10 split/nested · 1,000u+1,000i merge · 20×25 RLS · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.96.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.3` (psycopg3)
- **Snapshot:** `2026-12-06T15:49:31+00:00` · rev `pylynzoozsvs/b90d919601ad`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pg.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **4.3M** (2.7M + 1.6M) | 6.1M (Django ORM) | 1.4× |
| [2. Bulk Insert (10k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **236.9M** (111.6M + 125.4M) | 676.0M (SQLAlchemy 2) | 2.9× |
| [3. OLTP Read (10k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **69.9M** (41.5M + 28.4M) | 249.8M (Django ORM) | 3.6× |
| [4. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **20.3M** (7.4M + 13.0M) | 97.3M (Django ORM) | 4.8× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **2** vs 2 | **37.5M** (24.6M + 13.0M) | 136.2M (SQLAlchemy 2) | 3.6× |
| [7. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 5 | **217.2M** (49.9M + 167.3M) | 532.6M (SQLAlchemy 2) | 2.5× |
| [8. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **5.7M** (3.8M + 1.9M) | 9.1M (Django ORM) | 1.6× |
| [9. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **19.9M** (8.2M + 11.6M) | 150.1M (SQLAlchemy 2) | 7.6× |
| [11. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **50.7M** (31.1M + 19.6M) | 146.1M (Django ORM) | 2.9× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **4.3M** (2.7M + 1.6M) | 0.17 ms | 502 B / 495 B | 1.67 ms (IQR 0.49) |
| Django ORM | **4** | **6.1M** (2.4M + 3.7M) | 0.09 ms | 589 B / 220 B | 2.66 ms (IQR 0.31) |
| SQLAlchemy 2 | **4** | **7.3M** (3.9M + 3.5M) | 0.14 ms | 395 B / 201 B | 3.46 ms (IQR 1.11) |
| SQLModel | **4** | **10.7M** (4.4M + 6.3M) | 0.13 ms | 395 B / 201 B | 3.40 ms (IQR 0.32) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->4.3M<!-- /dorm:benchval -->` instr) retires more client instructions than Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->2.7M<!-- /dorm:benchval -->` instr** — beating every peer on total CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **236.9M** (111.6M + 125.4M) | 1 | 7.70 ms | 264.3 KiB | 1 / 1 | 18.49 ms |
| SQLAlchemy 2 | **676.0M** (393.8M + 282.2M) | 3 | 11.27 ms | 528.0 KiB | 1 / 5 | 48.04 ms |
| SQLModel | **702.0M** (389.9M + 312.1M) | 3 | 11.06 ms | 528.0 KiB | 1 / 5 | 47.47 ms |
| Django ORM | **1.21B** (1.05B + 158.4M) | 3 | 10.97 ms | 253.2 KiB | 5 / 5 | 82.92 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **69.9M** (41.5M + 28.4M) | 441 B | 2.63 MiB | 1 | 1.94 ms | 5.72 ms |
| Django ORM | **249.8M** (214.4M + 35.4M) | 549 B | 2.94 MiB | 1 | 3.74 ms | 17.51 ms |
| SQLAlchemy 2 | **291.0M** (260.9M + 30.1M) | 1914 B | 9.84 MiB | 3 | 3.28 ms | 22.73 ms |
| SQLModel | **337.9M** (307.4M + 30.5M) | 2113 B | 10.94 MiB | 3 | 1.93 ms | 25.88 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **20.3M** (7.4M + 13.0M) | 787.5 KiB | 1 | 1.05 ms | 2.49 ms |
| Django ORM | **97.3M** (81.7M + 15.7M) | 1.77 MiB | 1 | 1.80 ms | 7.48 ms |
| SQLAlchemy 2 | **135.6M** (121.3M + 14.3M) | 3.96 MiB | 3 | 2.37 ms | 12.66 ms |
| SQLModel | **160.3M** (146.0M + 14.3M) | 4.42 MiB | 3 | 0.99 ms | 13.85 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **37.5M** (24.6M + 13.0M) | 2 | 1.22 MiB | 0.81 ms | 4.50 ms |
| SQLAlchemy 2 | **136.2M** (121.7M + 14.5M) | 4 | 4.37 MiB | 0.83 ms | 13.26 ms |
| SQLModel | **157.2M** (142.2M + 15.0M) | 4 | 4.87 MiB | 1.26 ms | 14.33 ms |
| Django ORM | **181.2M** (165.6M + 15.5M) | 2 | 2.21 MiB | 0.82 ms | 12.78 ms |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **217.2M** (49.9M + 167.3M) | 1.29 MiB | 13.67 ms | 127.9 KiB / 107.8 KiB | 21.77 ms |
| SQLAlchemy 2 | **5** | **532.6M** (303.3M + 229.4M) | 3.94 MiB | 16.13 ms | 259.7 KiB / 112.3 KiB | 54.85 ms |
| SQLModel | **5** | **544.5M** (317.0M + 227.5M) | 4.15 MiB | 16.23 ms | 259.7 KiB / 112.3 KiB | 55.14 ms |
| Django ORM | **6** | **2.90B** (2.60B + 297.7M) | 7.92 MiB | 20.72 ms | 262.0 KiB / 82.0 KiB | 222.9 ms |
<!-- /dorm:bench -->

### 8. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **5.7M** (3.8M + 1.9M) | 0.09 ms | 351 B / 1.7 KiB | 1.95 ms |
| SQLAlchemy 2 | **5** | **9.9M** (6.0M + 3.9M) | 0.11 ms | 287 B / 1.7 KiB | 3.83 ms |
| SQLModel | **5** | **10.2M** (6.1M + 4.1M) | 0.10 ms | 287 B / 1.7 KiB | 3.97 ms |
| Django ORM | **6** | **9.1M** (4.0M + 5.1M) | 0.12 ms | 686 B / 1.8 KiB | 3.85 ms |
<!-- /dorm:bench -->

### 9. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **19.9M** (8.2M + 11.6M) | 768.8 KiB | **1** | 0.73 ms | 2.13 ms |
| SQLAlchemy 2 | **150.1M** (135.6M + 14.4M) | 4.42 MiB | **4** | 1.67 ms | 15.51 ms |
| SQLModel | **170.7M** (156.5M + 14.2M) | 4.95 MiB | **4** | 0.77 ms | 15.05 ms |
| Django ORM | **211.9M** (193.0M + 18.9M) | 3.12 MiB | **2** | 0.83 ms | 14.87 ms |
<!-- /dorm:bench -->

### 11. Deep 7-Table Stay Graph (`deep_join_graph`)

![Deep 7-table stay graph CPU instructions and RTTs](../docs/assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **50.7M** (31.1M + 19.6M) | 2.9 KiB | 2 | 0 | 1.58 ms | 5.88 ms |
| Django ORM | **146.1M** (121.2M + 24.9M) | 6.8 KiB | 3 | 6 | 1.12 ms | 12.88 ms |
| SQLAlchemy 2 | **151.6M** (119.7M + 31.9M) | 17.1 KiB | 5 | 0 | 2.09 ms | 16.89 ms |
| SQLModel | **170.3M** (137.9M + 32.4M) | 19.2 KiB | 5 | 0 | 1.87 ms | 18.37 ms |
<!-- /dorm:bench -->

## Adapters

Every adapter lives in [`bench/adapters/`](./adapters/__init__.py) and implements the shared [`OrmAdapter`](./base.py) contract (4 ORMs total):

- [`pgdorm_adapter.py`](./adapters/pgdorm_adapter.py) — `pgdorm` (`pgdorm-wire` Rust binary client)
- [`sqlalchemy_adapter.py`](./adapters/sqlalchemy_adapter.py) — SQLAlchemy 2 (`asyncio` + `asyncpg`)
- [`sqlmodel_adapter.py`](./adapters/sqlmodel_adapter.py) — SQLModel (`asyncio` + `asyncpg`)
- [`django_adapter.py`](./adapters/django_adapter.py) — Django ORM (`psycopg` v3, persistent connection)

## Reproducing Locally

Requires **Python 3.15+** and **PostgreSQL 18+** (tested on PostgreSQL 18 and 19).

```bash
# 1. Install the optional `bench` dependency group and build `pgdorm` in --release mode
uv sync --group dev --group docs --group bench
uv run --no-sync maturin develop --release

# 2. Quick smoke test (~15s across all 4 ORMs using testcontainers postgres:18-alpine)
uv run --no-sync python -m bench.run --scale quick

# 3. Full benchmark run (writes bench/results.json)
uv run --no-sync python -m bench.run --scale full --output bench/results.json

# 4. Run the deterministic regression gate (0-flakiness __slots__, 1-RTT, O(1) SQL shapes)
uv run --no-sync python -m bench.check

# 5. Regenerate SVG charts, tables in bench/README.md & docs/benchmarks/index.md, and verify
uv run --no-sync python tools/docsgen sync
uv run --no-sync python tools/docsgen check
```

Pass `--dsn postgresql://...` to target an existing PostgreSQL instance, or `--adapters pgdorm,sqlalchemy --scenarios pipeline_tx,bulk_read_oltp` to run a subset.
