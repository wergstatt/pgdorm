# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18+ + Python 3.15+ + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, or Django — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, and SQL plan hygiene — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and technical deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 5 ORMs runs in a clean isolated process (Python subprocess or native `--release` Rust binary for SeaORM) so physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->4.6%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own idiomatic ORM query builder (using minimal `set_config` calls only where an ORM lacks a typed RLS helper, and library-safe batch chunking where required) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `19.0` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 20,000 COPY · 2,000 JSON · 200×10 split/nested · 1,000u+1,000i merge · 500 DO SELECT · 1,000 DISTINCT ON sites · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.130.0` (pgdorm-wire (Rust)) · **SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **SQLAlchemy 2** `2.1.10` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.4` (psycopg3)
- **Snapshot:** `2026-12-23T13:31:55+00:00` · rev `oxkrysmznovu/c231144c24c9`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pgd.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **3.3M** (1.2M + 2.1M) | 4.7M (SeaORM (Rust)) | 1.4× |
| [2. Bulk Insert (5k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **248.7M** (126.4M + 122.3M) | 262.8M (SeaORM (Rust)) | 1.1× |
| [3. OLTP Read (5k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **86.1M** (57.7M + 28.3M) | 60.6M (SeaORM (Rust)) | 0.7× |
| [4. Point Lookup (`pgd.prepare()`)](../docs/benchmarks/point-lookup.md) | **1** vs 1 | **1.0M** (441k + 608k) | 1.6M (SeaORM (Rust)) | 1.6× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **1** vs 2 | **70.4M** (27.8M + 42.6M) | 32.6M (SeaORM (Rust)) | 0.5× |
| [6. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **53.1M** (34.7M + 18.4M) | 47.7M (SeaORM (Rust)) | 0.9× |
| [7. M:N Pydantic DTO (6 tables)](../docs/benchmarks/nested-m2m-api.md) | **1** vs 3 | **138.6M** (27.8M + 110.9M) | 49.4M (SeaORM (Rust)) | 0.4× |
| [8. Latest per Group (DISTINCT ON)](../docs/benchmarks/distinct-on-latest.md) | **1** vs 1 | **53.4M** (10.7M + 42.7M) | 62.0M (SeaORM (Rust)) | 1.2× |
| [9. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **18.4M** (6.2M + 12.1M) | 34.8M (SeaORM (Rust)) | 1.9× |
| [10. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **80.9M** (2.5M + 78.3M) | 36.7M (SeaORM (Rust)) | 0.5× |
| [11. Binary COPY Ingest (20k)](../docs/benchmarks/copy-ingest.md) | **2** vs 3 | **746.2M** (457.1M + 289.2M) | 972.6M (SeaORM (Rust)) | 1.3× |
| [12. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 5 | **219.9M** (54.7M + 165.2M) | 291.6M (SeaORM (Rust)) | 1.3× |
| [13. PG 19 ON CONFLICT DO SELECT](../docs/benchmarks/get-or-create-batch.md) | **1** vs 4 | **45.2M** (10.4M + 34.8M) | 59.6M (SeaORM (Rust)) | 1.3× |
| [14. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **3.8M** (1.8M + 2.0M) | 5.8M (SeaORM (Rust)) | 1.5× |
| [15. SKIP LOCKED Job Queue](../docs/benchmarks/work-queue-claim.md) | **1** vs 4 | **4.4M** (2.0M + 2.4M) | 4.9M (SeaORM (Rust)) | 1.1× |
| [16. Check-In Workflow (`pgd.prepare()`)](../docs/benchmarks/workflow-checkin.md) | **2** vs 9 | **5.1M** (1.9M + 3.3M) | 9.3M (SeaORM (Rust)) | 1.8× |
| [17. Sequential Escalation](../docs/benchmarks/workflow-escalation.md) | **6** vs 8 | **10.1M** (5.1M + 5.0M) | 8.8M (SeaORM (Rust)) | 0.9× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.3M** (1.2M + 2.1M) | 0.32 ms | 502 B / 495 B | 2.76 ms (IQR 1.22) |
| Django ORM | **4** | **5.9M** (2.4M + 3.5M) | 0.08 ms | 589 B / 220 B | 4.88 ms (IQR 1.95) |
| SQLAlchemy 2 | **4** | **7.4M** (3.8M + 3.6M) | 0.13 ms | 395 B / 201 B | 5.61 ms (IQR 0.73) |
| SQLModel | **4** | **8.1M** (4.4M + 3.7M) | 0.13 ms | 395 B / 201 B | 5.73 ms (IQR 0.72) |
| SeaORM (Rust) | **6** | **4.7M** (686k + 4.0M) | 0.11 ms | 358 B / 236 B | 2.60 ms (IQR 0.69) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->3.0M<!-- /dorm:benchval -->` instr) retires more client instructions than Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->1.2M<!-- /dorm:benchval -->` instr** — beating every peer on total CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **248.7M** (126.4M + 122.3M) | 1 | 8.87 ms | 264.3 KiB | 1 / 1 | 22.43 ms |
| SeaORM (Rust) | **262.8M** (65.9M + 196.9M) | 5 | 11.40 ms | 264.3 KiB | 5 / 5 | 26.17 ms |
| SQLModel | **666.3M** (390.2M + 276.1M) | 3 | 14.96 ms | 528.0 KiB | 1 / 5 | 62.78 ms |
| SQLAlchemy 2 | **672.7M** (393.1M + 279.6M) | 3 | 14.55 ms | 528.0 KiB | 1 / 5 | 61.87 ms |
| Django ORM | **1.21B** (1.05B + 156.8M) | 3 | 9.32 ms | 253.2 KiB | 5 / 5 | 100.3 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **60.6M** (30.4M + 30.2M) | 0 B | 0 B | 3 | 3.81 ms | 6.71 ms |
| **pgdorm** | **86.1M** (57.7M + 28.3M) | 394 B | 1.89 MiB | 1 | 4.46 ms | 11.69 ms |
| Django ORM | **229.1M** (194.8M + 34.3M) | 549 B | 2.94 MiB | 1 | 2.97 ms | 19.28 ms |
| SQLAlchemy 2 | **290.5M** (231.2M + 59.3M) | 1912 B | 9.84 MiB | 3 | 2.44 ms | 25.76 ms |
| SQLModel | **307.6M** (276.8M + 30.8M) | 2115 B | 10.95 MiB | 3 | 3.85 ms | 29.38 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **18.4M** (6.2M + 12.1M) | 258.6 KiB | 1 | 2.42 ms | 4.82 ms |
| SeaORM (Rust) | **34.8M** (20.5M + 14.2M) | 0 B | 3 | 1.28 ms | 3.87 ms |
| Django ORM | **96.7M** (81.4M + 15.3M) | 1.77 MiB | 1 | 1.51 ms | 8.82 ms |
| SQLAlchemy 2 | **134.5M** (121.5M + 13.0M) | 3.97 MiB | 3 | 0.90 ms | 14.19 ms |
| SQLModel | **160.9M** (146.6M + 14.3M) | 4.43 MiB | 3 | 1.77 ms | 16.99 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **32.6M** (18.0M + 14.6M) | 6 | 0 B | 0.93 ms | 4.16 ms |
| **pgdorm** | **70.4M** (27.8M + 42.6M) | 1 | 688.7 KiB | 3.96 ms | 7.44 ms |
| SQLAlchemy 2 | **135.9M** (121.5M + 14.4M) | 4 | 4.42 MiB | 1.05 ms | 16.51 ms |
| SQLModel | **156.6M** (142.2M + 14.4M) | 4 | 4.92 MiB | 0.91 ms | 19.32 ms |
| Django ORM | **180.9M** (165.9M + 15.0M) | 2 | 2.21 MiB | 1.30 ms | 17.39 ms |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **219.9M** (54.7M + 165.2M) | 892.3 KiB | 15.57 ms | 127.9 KiB / 107.8 KiB | 26.18 ms |
| SeaORM (Rust) | **8** | **291.6M** (43.7M + 247.9M) | 0 B | 31.86 ms | 263.9 KiB / 149.6 KiB | 43.81 ms |
| SQLAlchemy 2 | **5** | **532.9M** (303.4M + 229.5M) | 3.94 MiB | 20.19 ms | 259.7 KiB / 112.3 KiB | 68.38 ms |
| SQLModel | **5** | **547.3M** (317.1M + 230.2M) | 4.15 MiB | 20.41 ms | 259.7 KiB / 112.3 KiB | 71.95 ms |
| Django ORM | **6** | **2.89B** (2.60B + 285.2M) | 7.91 MiB | 23.60 ms | 262.0 KiB / 82.0 KiB | 286.6 ms |
<!-- /dorm:bench -->

### 8. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.8M** (1.8M + 2.0M) | 0.16 ms | 361 B / 1.7 KiB | 2.61 ms |
| SQLModel | **5** | **10.0M** (6.2M + 3.8M) | 0.17 ms | 287 B / 1.7 KiB | 6.78 ms |
| SQLAlchemy 2 | **5** | **10.1M** (6.0M + 4.1M) | 0.13 ms | 287 B / 1.7 KiB | 6.90 ms |
| Django ORM | **6** | **9.7M** (4.0M + 5.7M) | 0.19 ms | 686 B / 1.8 KiB | 12.16 ms |
| SeaORM (Rust) | **7** | **5.8M** (894k + 4.9M) | 0.15 ms | 269 B / 1.8 KiB | 3.36 ms |
<!-- /dorm:bench -->

### 9. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **36.7M** (21.8M + 14.9M) | 0 B | **6** | 1.04 ms | 4.71 ms |
| **pgdorm** | **80.9M** (2.5M + 78.3M) | 253.5 KiB | **1** | 7.53 ms | 8.47 ms |
| SQLAlchemy 2 | **149.5M** (135.7M + 13.8M) | 4.45 MiB | **4** | 1.00 ms | 18.96 ms |
| SQLModel | **171.6M** (156.3M + 15.2M) | 4.95 MiB | **4** | 0.99 ms | 20.27 ms |
| Django ORM | **210.7M** (193.1M + 17.6M) | 3.12 MiB | **2** | 0.83 ms | 19.30 ms |
<!-- /dorm:bench -->

### 11. Deep 7-Table Stay Graph (`deep_join_graph`)

![Deep 7-table stay graph CPU instructions and RTTs](../docs/assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **47.7M** (18.2M + 29.4M) | 0 B | 24 | 8 | 1.56 ms | 11.12 ms |
| **pgdorm** | **53.1M** (34.7M + 18.4M) | 2.7 KiB | 2 | 3 | 1.50 ms | 7.56 ms |
| SQLAlchemy 2 | **140.3M** (109.9M + 30.4M) | 17.2 KiB | 5 | 6 | 2.25 ms | 20.12 ms |
| Django ORM | **145.0M** (120.3M + 24.7M) | 6.8 KiB | 3 | 6 | 1.26 ms | 16.58 ms |
| SQLModel | **158.6M** (128.0M + 30.5M) | 19.3 KiB | 5 | 6 | 1.99 ms | 23.00 ms |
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
