# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18+ + Python 3.15+ + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, or Django — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, and SQL plan hygiene — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and technical deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 5 ORMs runs in a clean isolated process (Python subprocess or native `--release` Rust binary for SeaORM) so physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->5.9%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own idiomatic ORM query builder (using minimal `set_config` calls only where an ORM lacks a typed RLS helper, and library-safe batch chunking where required) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `19.0` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 2,000 JSON · 200×10 split/nested · 1,000u+1,000i merge · 20×25 RLS · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.125.0` (pgdorm-wire (Rust)) · **SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.3` (psycopg3)
- **Snapshot:** `2026-12-20T19:29:47+00:00` · rev `szzyvszxuywz/d4422cad2540`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pg.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **2.9M** (994k + 1.9M) | 4.2M (SeaORM (Rust)) | 1.4× |
| [2. Bulk Insert (10k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **248.5M** (127.8M + 120.7M) | 257.8M (SeaORM (Rust)) | 1.0× |
| [3. OLTP Read (10k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **73.5M** (44.9M + 28.7M) | 62.3M (SeaORM (Rust)) | 0.8× |
| [4. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **19.2M** (6.5M + 12.7M) | 35.4M (SeaORM (Rust)) | 1.8× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **1** vs 2 | **69.0M** (26.8M + 42.2M) | 32.7M (SeaORM (Rust)) | 0.5× |
| [6. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 5 | **220.1M** (55.5M + 164.7M) | 290.8M (SeaORM (Rust)) | 1.3× |
| [7. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **3.2M** (1.6M + 1.6M) | 5.3M (SeaORM (Rust)) | 1.6× |
| [8. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **80.3M** (2.5M + 77.8M) | 36.7M (SeaORM (Rust)) | 0.5× |
| [9. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **51.4M** (32.6M + 18.7M) | 48.0M (SeaORM (Rust)) | 0.9× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **2.9M** (994k + 1.9M) | 0.12 ms | 502 B / 495 B | 1.30 ms (IQR 0.24) |
| Django ORM | **4** | **5.7M** (2.4M + 3.3M) | 0.05 ms | 589 B / 220 B | 2.34 ms (IQR 0.24) |
| SQLAlchemy 2 | **4** | **7.1M** (3.8M + 3.3M) | 0.11 ms | 395 B / 201 B | 3.12 ms (IQR 0.38) |
| SQLModel | **4** | **7.6M** (4.4M + 3.2M) | 0.09 ms | 395 B / 201 B | 2.94 ms (IQR 0.37) |
| SeaORM (Rust) | **6** | **4.2M** (682k + 3.5M) | 0.06 ms | 358 B / 236 B | 1.41 ms (IQR 0.28) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->2.8M<!-- /dorm:benchval -->` instr) retires more client instructions than Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->994k<!-- /dorm:benchval -->` instr** — beating every peer on total CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **248.5M** (127.8M + 120.7M) | 1 | 6.70 ms | 264.3 KiB | 1 / 1 | 16.93 ms |
| SeaORM (Rust) | **257.8M** (66.0M + 191.9M) | 5 | 9.16 ms | 264.3 KiB | 5 / 5 | 21.13 ms |
| SQLAlchemy 2 | **665.9M** (389.8M + 276.1M) | 3 | 11.16 ms | 528.0 KiB | 1 / 5 | 47.33 ms |
| SQLModel | **667.0M** (391.2M + 275.8M) | 3 | 10.91 ms | 528.0 KiB | 1 / 5 | 47.60 ms |
| Django ORM | **1.20B** (1.05B + 156.0M) | 3 | 9.01 ms | 253.2 KiB | 5 / 5 | 81.48 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **62.3M** (30.9M + 31.3M) | 0 B | 0 B | 3 | 2.92 ms | 5.20 ms |
| **pgdorm** | **73.5M** (44.9M + 28.7M) | 380 B | 1.82 MiB | 1 | 2.02 ms | 5.13 ms |
| Django ORM | **231.1M** (195.4M + 35.7M) | 549 B | 2.94 MiB | 1 | 2.44 ms | 14.97 ms |
| SQLAlchemy 2 | **261.5M** (230.2M + 31.4M) | 1880 B | 9.83 MiB | 3 | 3.12 ms | 18.45 ms |
| SQLModel | **309.3M** (277.7M + 31.6M) | 2118 B | 10.97 MiB | 3 | 3.34 ms | 22.27 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **19.2M** (6.5M + 12.7M) | 258.6 KiB | 1 | 0.97 ms | 1.94 ms |
| SeaORM (Rust) | **35.4M** (20.6M + 14.8M) | 0 B | 3 | 0.94 ms | 2.68 ms |
| Django ORM | **97.0M** (81.3M + 15.7M) | 1.77 MiB | 1 | 1.27 ms | 7.15 ms |
| SQLAlchemy 2 | **134.5M** (120.3M + 14.2M) | 3.97 MiB | 3 | 0.94 ms | 10.44 ms |
| SQLModel | **162.1M** (147.5M + 14.6M) | 4.43 MiB | 3 | 1.40 ms | 12.82 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **32.7M** (18.1M + 14.6M) | 6 | 0 B | 0.69 ms | 3.02 ms |
| **pgdorm** | **69.0M** (26.8M + 42.2M) | 1 | 672.2 KiB | 3.10 ms | 5.53 ms |
| SQLAlchemy 2 | **136.6M** (121.5M + 15.0M) | 4 | 4.40 MiB | 1.37 ms | 11.98 ms |
| SQLModel | **156.7M** (142.2M + 14.5M) | 4 | 4.92 MiB | 0.76 ms | 13.65 ms |
| Django ORM | **181.0M** (165.4M + 15.6M) | 2 | 2.21 MiB | 0.77 ms | 12.80 ms |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **220.1M** (55.5M + 164.7M) | 892.4 KiB | 12.62 ms | 127.9 KiB / 107.8 KiB | 20.40 ms |
| SeaORM (Rust) | **8** | **290.8M** (44.1M + 246.7M) | 0 B | 24.25 ms | 263.9 KiB / 149.6 KiB | 39.43 ms |
| SQLAlchemy 2 | **5** | **529.8M** (302.3M + 227.5M) | 3.94 MiB | 16.16 ms | 259.7 KiB / 112.3 KiB | 53.43 ms |
| SQLModel | **5** | **551.0M** (318.2M + 232.8M) | 4.15 MiB | 16.29 ms | 259.7 KiB / 112.3 KiB | 55.40 ms |
| Django ORM | **6** | **2.89B** (2.61B + 272.3M) | 7.91 MiB | 20.33 ms | 262.0 KiB / 82.0 KiB | 228.6 ms |
<!-- /dorm:bench -->

### 8. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.2M** (1.6M + 1.6M) | 0.12 ms | 361 B / 1.7 KiB | 1.33 ms |
| SQLAlchemy 2 | **5** | **9.4M** (5.9M + 3.5M) | 0.10 ms | 287 B / 1.7 KiB | 3.32 ms |
| SQLModel | **5** | **14.7M** (6.1M + 8.6M) | 0.10 ms | 287 B / 1.7 KiB | 3.88 ms |
| Django ORM | **6** | **8.7M** (4.0M + 4.7M) | 0.12 ms | 686 B / 1.8 KiB | 3.40 ms |
| SeaORM (Rust) | **7** | **5.3M** (890k + 4.4M) | 0.09 ms | 269 B / 1.8 KiB | 1.96 ms |
<!-- /dorm:bench -->

### 9. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **36.7M** (21.7M + 15.0M) | 0 B | **6** | 0.70 ms | 3.32 ms |
| **pgdorm** | **80.3M** (2.5M + 77.8M) | 253.5 KiB | **1** | 5.78 ms | 6.47 ms |
| SQLAlchemy 2 | **149.7M** (135.1M + 14.5M) | 4.44 MiB | **4** | 0.71 ms | 13.29 ms |
| SQLModel | **191.9M** (156.4M + 35.5M) | 4.95 MiB | **4** | 0.74 ms | 14.85 ms |
| Django ORM | **208.4M** (192.7M + 15.7M) | 3.12 MiB | **2** | 0.80 ms | 14.93 ms |
<!-- /dorm:bench -->

### 11. Deep 7-Table Stay Graph (`deep_join_graph`)

![Deep 7-table stay graph CPU instructions and RTTs](../docs/assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **48.0M** (18.4M + 29.6M) | 0 B | 24 | 8 | 1.13 ms | 7.22 ms |
| **pgdorm** | **51.4M** (32.6M + 18.7M) | 2.6 KiB | 2 | 3 | 1.13 ms | 4.99 ms |
| SQLAlchemy 2 | **140.3M** (109.5M + 30.8M) | 17.2 KiB | 5 | 6 | 1.53 ms | 14.56 ms |
| Django ORM | **145.2M** (120.4M + 24.8M) | 6.8 KiB | 3 | 6 | 1.11 ms | 12.48 ms |
| SQLModel | **159.1M** (127.9M + 31.2M) | 19.4 KiB | 5 | 6 | 1.82 ms | 15.91 ms |
<!-- /dorm:bench -->

## Adapters

Every adapter lives in [`bench/adapters/`](./adapters/__init__.py) and implements the shared [`OrmAdapter`](./base.py) contract (5 ORMs total):

- [`pgdorm_adapter.py`](./adapters/pgdorm_adapter.py) — `pgdorm` (`pgdorm-wire` Rust binary client)
- [`seaorm_adapter.py`](./adapters/seaorm_adapter.py) + [`bench/rust_seaorm/`](./rust_seaorm/Cargo.toml) — SeaORM (standalone `--release` Rust binary, `sqlx-postgres`)
- [`sqlalchemy_adapter.py`](./adapters/sqlalchemy_adapter.py) — SQLAlchemy 2 (`asyncio` + `asyncpg`)
- [`sqlmodel_adapter.py`](./adapters/sqlmodel_adapter.py) — SQLModel (`asyncio` + `asyncpg`)
- [`django_adapter.py`](./adapters/django_adapter.py) — Django ORM (`psycopg` v3, persistent connection)

## Reproducing Locally

Requires **Python 3.15+** and **PostgreSQL 18+** (tested on PostgreSQL 18 and 19).

```bash
# 1. Install the optional `bench` dependency group and build `pgdorm` in --release mode
uv sync --group dev --group docs --group bench
uv run --no-sync maturin develop --release

# 2. Quick smoke test (~15s across all 5 ORMs using testcontainers postgres:18-alpine)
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
