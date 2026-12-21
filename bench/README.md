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
- **Scale (`full`):** 5,000 OLTP/bulk · 20,000 COPY · 2,000 JSON · 200×10 split/nested · 1,000u+1,000i merge · 500 DO SELECT · 1,000 DISTINCT ON sites · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.127.0` (pgdorm-wire (Rust)) · **SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.3` (psycopg3)
- **Snapshot:** `2026-12-21T08:03:00+00:00` · rev `nupwotovlvpn/80a4536eabc9`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pg.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **2.9M** (997k + 1.9M) | 4.3M (SeaORM (Rust)) | 1.5× |
| [2. Bulk Insert (5k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **247.4M** (125.9M + 121.5M) | 261.2M (SeaORM (Rust)) | 1.1× |
| [3. OLTP Read (5k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **74.5M** (45.1M + 29.4M) | 59.0M (SeaORM (Rust)) | 0.8× |
| [4. Point Lookup (`pg.prepare()`)](../docs/benchmarks/point-lookup.md) | **1** vs 1 | **985k** (376k + 609k) | 1.8M (SeaORM (Rust)) | 1.8× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **1** vs 2 | **70.1M** (26.8M + 43.3M) | 33.7M (SeaORM (Rust)) | 0.5× |
| [6. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **51.4M** (32.7M + 18.8M) | 48.9M (SeaORM (Rust)) | 1.0× |
| [7. M:N Pydantic DTO (6 tables)](../docs/benchmarks/nested-m2m-api.md) | **1** vs 3 | **137.6M** (26.9M + 110.7M) | 49.6M (SeaORM (Rust)) | 0.4× |
| [8. Latest per Group (DISTINCT ON)](../docs/benchmarks/distinct-on-latest.md) | **1** vs 1 | **51.1M** (8.2M + 42.9M) | 61.6M (SeaORM (Rust)) | 1.2× |
| [9. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **18.8M** (6.4M + 12.4M) | 34.7M (SeaORM (Rust)) | 1.8× |
| [10. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **80.4M** (2.5M + 77.9M) | 37.0M (SeaORM (Rust)) | 0.5× |
| [11. Binary COPY Ingest (20k)](../docs/benchmarks/copy-ingest.md) | **2** vs 3 | **749.8M** (461.9M + 287.9M) | 973.3M (SeaORM (Rust)) | 1.3× |
| [12. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 5 | **219.1M** (54.7M + 164.4M) | 290.5M (SeaORM (Rust)) | 1.3× |
| [13. PG 19 ON CONFLICT DO SELECT](../docs/benchmarks/get-or-create-batch.md) | **1** vs 4 | **45.2M** (10.3M + 34.9M) | 58.7M (SeaORM (Rust)) | 1.3× |
| [14. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **3.5M** (1.7M + 1.8M) | 5.6M (SeaORM (Rust)) | 1.6× |
| [15. SKIP LOCKED Job Queue](../docs/benchmarks/work-queue-claim.md) | **1** vs 4 | **4.4M** (2.0M + 2.4M) | 5.4M (SeaORM (Rust)) | 1.2× |
| [16. Check-In Workflow (`pg.prepare()`)](../docs/benchmarks/workflow-checkin.md) | **2** vs 9 | **4.9M** (1.5M + 3.4M) | 8.8M (SeaORM (Rust)) | 1.8× |
| [17. Sequential Escalation](../docs/benchmarks/workflow-escalation.md) | **6** vs 8 | **9.0M** (4.8M + 4.3M) | 8.2M (SeaORM (Rust)) | 0.9× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **2.9M** (997k + 1.9M) | 0.14 ms | 502 B / 495 B | 1.33 ms (IQR 0.28) |
| Django ORM | **4** | **6.0M** (2.4M + 3.6M) | 0.06 ms | 589 B / 220 B | 2.98 ms (IQR 0.33) |
| SQLAlchemy 2 | **4** | **7.2M** (3.8M + 3.4M) | 0.10 ms | 395 B / 201 B | 3.31 ms (IQR 0.56) |
| SQLModel | **4** | **8.4M** (4.6M + 3.8M) | 0.16 ms | 395 B / 201 B | 5.92 ms (IQR 2.41) |
| SeaORM (Rust) | **6** | **4.3M** (687k + 3.6M) | 0.08 ms | 358 B / 236 B | 1.48 ms (IQR 0.59) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->2.9M<!-- /dorm:benchval -->` instr) retires more client instructions than Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->997k<!-- /dorm:benchval -->` instr** — beating every peer on total CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **247.4M** (125.9M + 121.5M) | 1 | 6.56 ms | 264.3 KiB | 1 / 1 | 17.19 ms |
| SeaORM (Rust) | **261.2M** (66.2M + 195.0M) | 5 | 9.16 ms | 264.3 KiB | 5 / 5 | 22.18 ms |
| SQLAlchemy 2 | **667.5M** (389.7M + 277.8M) | 3 | 11.22 ms | 528.0 KiB | 1 / 5 | 48.09 ms |
| SQLModel | **676.5M** (396.4M + 280.2M) | 3 | 13.77 ms | 528.0 KiB | 1 / 5 | 57.07 ms |
| Django ORM | **1.21B** (1.05B + 156.7M) | 3 | 8.04 ms | 253.2 KiB | 5 / 5 | 79.00 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **59.0M** (29.7M + 29.3M) | 0 B | 0 B | 3 | 2.53 ms | 5.32 ms |
| **pgdorm** | **74.5M** (45.1M + 29.4M) | 380 B | 1.82 MiB | 1 | 3.15 ms | 6.30 ms |
| Django ORM | **231.5M** (195.9M + 35.5M) | 549 B | 2.94 MiB | 1 | 3.87 ms | 16.63 ms |
| SQLAlchemy 2 | **260.9M** (230.9M + 30.0M) | 1880 B | 9.83 MiB | 3 | 1.94 ms | 19.31 ms |
| SQLModel | **309.7M** (277.9M + 31.7M) | 2136 B | 10.98 MiB | 3 | 3.23 ms | 25.85 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **18.8M** (6.4M + 12.4M) | 258.6 KiB | 1 | 0.95 ms | 2.00 ms |
| SeaORM (Rust) | **34.7M** (20.5M + 14.1M) | 0 B | 3 | 0.97 ms | 2.82 ms |
| Django ORM | **97.1M** (81.6M + 15.4M) | 1.77 MiB | 1 | 1.26 ms | 7.13 ms |
| SQLAlchemy 2 | **135.1M** (120.6M + 14.5M) | 3.97 MiB | 3 | 1.46 ms | 10.51 ms |
| SQLModel | **162.7M** (147.9M + 14.9M) | 4.43 MiB | 3 | 1.67 ms | 18.80 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **33.7M** (18.4M + 15.3M) | 6 | 0 B | 1.19 ms | 3.47 ms |
| **pgdorm** | **70.1M** (26.8M + 43.3M) | 1 | 672.1 KiB | 3.12 ms | 5.57 ms |
| SQLAlchemy 2 | **135.4M** (121.4M + 14.0M) | 4 | 4.42 MiB | 0.74 ms | 12.65 ms |
| SQLModel | **157.7M** (142.8M + 14.9M) | 4 | 4.92 MiB | 1.13 ms | 16.23 ms |
| Django ORM | **180.7M** (165.1M + 15.6M) | 2 | 2.21 MiB | 0.80 ms | 13.29 ms |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **219.1M** (54.7M + 164.4M) | 892.3 KiB | 13.12 ms | 127.9 KiB / 107.8 KiB | 21.37 ms |
| SeaORM (Rust) | **6** | **290.5M** (43.9M + 246.6M) | 0 B | 24.47 ms | 154.3 KiB / 110.4 KiB | 33.45 ms |
| SQLAlchemy 2 | **5** | **530.2M** (302.9M + 227.3M) | 3.94 MiB | 15.39 ms | 259.7 KiB / 112.3 KiB | 52.39 ms |
| SQLModel | **5** | **545.8M** (317.0M + 228.8M) | 4.15 MiB | 18.17 ms | 259.7 KiB / 112.3 KiB | 62.77 ms |
| Django ORM | **6** | **2.90B** (2.61B + 282.1M) | 7.92 MiB | 16.71 ms | 262.0 KiB / 82.0 KiB | 222.1 ms |
<!-- /dorm:bench -->

### 8. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.5M** (1.7M + 1.8M) | 0.11 ms | 361 B / 1.7 KiB | 1.71 ms |
| SQLAlchemy 2 | **5** | **9.5M** (6.0M + 3.5M) | 0.11 ms | 287 B / 1.7 KiB | 4.02 ms |
| SQLModel | **5** | **10.8M** (6.3M + 4.5M) | 0.12 ms | 287 B / 1.7 KiB | 5.22 ms |
| Django ORM | **6** | **8.5M** (4.0M + 4.5M) | 0.12 ms | 686 B / 1.8 KiB | 4.00 ms |
| SeaORM (Rust) | **7** | **5.6M** (907k + 4.7M) | 0.12 ms | 269 B / 1.8 KiB | 2.37 ms |
<!-- /dorm:bench -->

### 9. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **37.0M** (21.7M + 15.3M) | 0 B | **6** | 0.78 ms | 4.06 ms |
| **pgdorm** | **80.4M** (2.5M + 77.9M) | 253.5 KiB | **1** | 5.75 ms | 6.68 ms |
| SQLAlchemy 2 | **149.9M** (135.7M + 14.3M) | 4.45 MiB | **4** | 1.24 ms | 14.07 ms |
| SQLModel | **171.5M** (156.8M + 14.7M) | 4.95 MiB | **4** | 0.91 ms | 17.85 ms |
| Django ORM | **207.3M** (192.1M + 15.2M) | 3.12 MiB | **2** | 0.75 ms | 14.49 ms |
<!-- /dorm:bench -->

### 11. Deep 7-Table Stay Graph (`deep_join_graph`)

![Deep 7-table stay graph CPU instructions and RTTs](../docs/assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **48.9M** (18.2M + 30.7M) | 0 B | 24 | 8 | 1.02 ms | 7.74 ms |
| **pgdorm** | **51.4M** (32.7M + 18.8M) | 2.6 KiB | 2 | 3 | 1.20 ms | 5.48 ms |
| SQLAlchemy 2 | **139.4M** (109.2M + 30.2M) | 17.1 KiB | 5 | 6 | 1.60 ms | 14.80 ms |
| Django ORM | **145.0M** (120.6M + 24.4M) | 6.8 KiB | 3 | 6 | 1.00 ms | 12.41 ms |
| SQLModel | **159.0M** (128.1M + 30.9M) | 19.5 KiB | 5 | 6 | 2.58 ms | 20.29 ms |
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
