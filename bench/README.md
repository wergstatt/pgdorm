# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18+ + Python 3.15+ + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, or Django — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, and SQL plan hygiene — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and technical deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 7 ORMs runs in a clean isolated process (Python subprocess or native `--release` Rust binary for SeaORM) so physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->6.3%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own idiomatic ORM query builder (using minimal `set_config` calls only where an ORM lacks a typed RLS helper, and library-safe batch chunking where required) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `19.0` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 20,000 COPY · 2,000 JSON · 200×10 split/nested · 1,000u+1,000i merge · 500 DO SELECT · 1,000 DISTINCT ON sites · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.131.0` (pgdorm-wire (Rust)) · **SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **Oxyde** `0.9.0` (oxyde-core (sqlx)) · **Iceaxe** `0.18.0` (asyncpg + Cython) · **SQLAlchemy 2** `2.1.10` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.4` (psycopg3)
- **Snapshot:** `2026-12-25T09:30:43+00:00` · rev `oulslksllxmx/e72192a3c5a6`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pgd.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **3.2M** (1.2M + 2.0M) | 4.6M (SeaORM (Rust)) | 1.5× |
| [2. Bulk Insert (5k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **249.8M** (128.1M + 121.7M) | 263.6M (SeaORM (Rust)) | 1.1× |
| [3. OLTP Read (5k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **86.9M** (57.9M + 29.0M) | 60.9M (SeaORM (Rust)) | 0.7× |
| [4. Point Lookup (`pgd.prepare()`)](../docs/benchmarks/point-lookup.md) | **1** vs 1 | **1.0M** (428k + 609k) | 1.3M (Iceaxe) | 1.2× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **1** vs 2 | **41.9M** (19.5M + 22.4M) | 33.2M (SeaORM (Rust)) | 0.8× |
| [6. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **53.4M** (34.7M + 18.8M) | 47.1M (SeaORM (Rust)) | 0.9× |
| [7. M:N Pydantic DTO (6 tables)](../docs/benchmarks/nested-m2m-api.md) | **1** vs 3 | **51.4M** (20.5M + 30.9M) | 49.6M (SeaORM (Rust)) | 1.0× |
| [8. Latest per Group (DISTINCT ON)](../docs/benchmarks/distinct-on-latest.md) | **1** vs 1 | **53.5M** (10.8M + 42.7M) | 62.0M (SeaORM (Rust)) | 1.2× |
| [9. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **18.5M** (6.3M + 12.2M) | 35.2M (SeaORM (Rust)) | 1.9× |
| [10. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **80.5M** (2.5M + 78.0M) | 37.3M (SeaORM (Rust)) | 0.5× |
| [11. Binary COPY Ingest (20k)](../docs/benchmarks/copy-ingest.md) | **2** vs 3 | **745.1M** (457.4M + 287.7M) | 973.5M (SeaORM (Rust)) | 1.3× |
| [12. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 5 | **219.8M** (55.2M + 164.6M) | 291.3M (SeaORM (Rust)) | 1.3× |
| [13. PG 19 ON CONFLICT DO SELECT](../docs/benchmarks/get-or-create-batch.md) | **1** vs 4 | **45.0M** (10.3M + 34.7M) | 59.4M (SeaORM (Rust)) | 1.3× |
| [14. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **3.6M** (1.8M + 1.7M) | 5.4M (SeaORM (Rust)) | 1.5× |
| [15. SKIP LOCKED Job Queue](../docs/benchmarks/work-queue-claim.md) | **1** vs 4 | **4.4M** (2.0M + 2.4M) | 5.3M (SeaORM (Rust)) | 1.2× |
| [16. Check-In Workflow (`pgd.prepare()`)](../docs/benchmarks/workflow-checkin.md) | **2** vs 9 | **5.2M** (1.8M + 3.3M) | 7.9M (SeaORM (Rust)) | 1.5× |
| [17. Sequential Escalation](../docs/benchmarks/workflow-escalation.md) | **6** vs 8 | **8.9M** (5.1M + 3.9M) | 8.5M (SeaORM (Rust)) | 1.0× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.2M** (1.2M + 2.0M) | 0.32 ms | 502 B / 495 B | 2.35 ms (IQR 0.33) |
| Iceaxe | **4** | **5.5M** (2.1M + 3.4M) | 0.11 ms | 479 B / 207 B | 2.77 ms (IQR 0.80) |
| Django ORM | **4** | **5.7M** (2.4M + 3.3M) | 0.06 ms | 589 B / 220 B | 2.78 ms (IQR 0.56) |
| SQLAlchemy 2 | **4** | **7.1M** (3.8M + 3.3M) | 0.10 ms | 395 B / 201 B | 3.35 ms (IQR 0.19) |
| SQLModel | **4** | **7.8M** (4.4M + 3.4M) | 0.11 ms | 395 B / 201 B | 3.55 ms (IQR 0.46) |
| Oxyde | **5** | **6.2M** (2.3M + 4.0M) | 0.09 ms | 370 B / 235 B | 3.14 ms (IQR 0.16) |
| SeaORM (Rust) | **6** | **4.6M** (664k + 3.9M) | 0.05 ms | 358 B / 236 B | 1.30 ms (IQR 0.14) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->3.0M<!-- /dorm:benchval -->` instr) retires more client instructions than Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->1.2M<!-- /dorm:benchval -->` instr** — beating every peer on total CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **249.8M** (128.1M + 121.7M) | 1 | 6.74 ms | 264.3 KiB | 1 / 1 | 17.07 ms |
| SeaORM (Rust) | **263.6M** (65.9M + 197.6M) | 5 | 8.66 ms | 264.3 KiB | 5 / 5 | 20.43 ms |
| SQLModel | **668.0M** (390.0M + 278.0M) | 3 | 11.00 ms | 528.0 KiB | 1 / 5 | 49.66 ms |
| SQLAlchemy 2 | **671.0M** (391.7M + 279.3M) | 3 | 11.35 ms | 528.0 KiB | 1 / 5 | 49.72 ms |
| Oxyde | **983.6M** (795.9M + 187.7M) | 4 | 9.09 ms | 283.8 KiB | 5 / 5 | 67.58 ms |
| Django ORM | **1.21B** (1.05B + 156.3M) | 3 | 7.95 ms | 253.2 KiB | 5 / 5 | 79.94 ms |
| Iceaxe | **2.12B** (1.78B + 342.4M) | 3 | 12.52 ms | 523.1 KiB | 1 / 1 | 145.2 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **60.9M** (30.3M + 30.6M) | 0 B | 0 B | 3 | 1.97 ms | 4.16 ms |
| **pgdorm** | **86.9M** (57.9M + 29.0M) | 394 B | 1.89 MiB | 1 | 1.85 ms | 5.71 ms |
| Iceaxe | **164.3M** (134.6M + 29.6M) | 1280 B | 6.11 MiB | 1 | 2.96 ms | 9.85 ms |
| Oxyde | **214.8M** (184.5M + 30.2M) | 1435 B | 8.71 MiB | 2 | 2.06 ms | 14.10 ms |
| Django ORM | **230.5M** (195.6M + 34.9M) | 549 B | 2.94 MiB | 1 | 2.51 ms | 15.56 ms |
| SQLAlchemy 2 | **261.7M** (231.3M + 30.4M) | 1880 B | 9.83 MiB | 3 | 1.97 ms | 19.46 ms |
| SQLModel | **312.8M** (282.0M + 30.8M) | 2131 B | 10.98 MiB | 3 | 2.04 ms | 24.34 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **18.5M** (6.3M + 12.2M) | 258.6 KiB | 1 | 2.41 ms | 3.85 ms |
| SeaORM (Rust) | **35.2M** (20.6M + 14.6M) | 0 B | 3 | 0.95 ms | 2.77 ms |
| Iceaxe | **91.1M** (77.7M + 13.4M) | 2.55 MiB | 1 | 1.40 ms | 5.89 ms |
| Django ORM | **97.1M** (81.7M + 15.4M) | 1.77 MiB | 1 | 1.24 ms | 6.88 ms |
| Oxyde | **109.3M** (95.3M + 14.0M) | 3.47 MiB | 2 | 0.94 ms | 7.43 ms |
| SQLAlchemy 2 | **136.4M** (121.7M + 14.7M) | 3.97 MiB | 3 | 0.99 ms | 10.59 ms |
| SQLModel | **163.2M** (148.5M + 14.7M) | 4.43 MiB | 3 | 0.99 ms | 12.74 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **33.2M** (18.2M + 15.0M) | 6 | 0 B | 0.73 ms | 3.07 ms |
| **pgdorm** | **41.9M** (19.5M + 22.4M) | 1 | 693.4 KiB | 1.56 ms | 3.88 ms |
| Iceaxe | **62.0M** (48.5M + 13.5M) | 2 | 2.27 MiB | 0.82 ms | 4.86 ms |
| Oxyde | **94.2M** (80.0M + 14.2M) | 4 | 3.32 MiB | 0.72 ms | 6.86 ms |
| SQLAlchemy 2 | **136.5M** (122.0M + 14.5M) | 4 | 4.40 MiB | 1.28 ms | 11.83 ms |
| SQLModel | **156.2M** (142.0M + 14.2M) | 4 | 4.91 MiB | 0.79 ms | 13.94 ms |
| Django ORM | **181.6M** (166.4M + 15.2M) | 2 | 2.21 MiB | 0.76 ms | 13.29 ms |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **219.8M** (55.2M + 164.6M) | 892.4 KiB | 12.69 ms | 127.9 KiB / 107.8 KiB | 20.08 ms |
| SeaORM (Rust) | **6** | **291.3M** (43.8M + 247.4M) | 0 B | 23.63 ms | 154.3 KiB / 110.4 KiB | 38.92 ms |
| SQLAlchemy 2 | **5** | **531.8M** (304.1M + 227.7M) | 3.94 MiB | 16.02 ms | 259.7 KiB / 112.3 KiB | 52.93 ms |
| SQLModel | **5** | **541.8M** (315.6M + 226.2M) | 4.15 MiB | 15.78 ms | 259.7 KiB / 112.3 KiB | 53.00 ms |
| Oxyde | **6** | **545.0M** (298.5M + 246.5M) | 3.07 MiB | 19.06 ms | 187.6 KiB / 91.8 KiB | 50.14 ms |
| Iceaxe | **5** | **845.4M** (613.9M + 231.4M) | 2.56 MiB | 16.59 ms | 255.9 KiB / 130.8 KiB | 71.47 ms |
| Django ORM | **6** | **2.88B** (2.60B + 275.7M) | 7.91 MiB | 19.59 ms | 262.0 KiB / 82.0 KiB | 219.4 ms |
<!-- /dorm:bench -->

### 8. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.6M** (1.8M + 1.7M) | 0.10 ms | 361 B / 1.7 KiB | 1.40 ms |
| Iceaxe | **5** | **5.5M** (1.8M + 3.7M) | 0.10 ms | 239 B / 1.7 KiB | 2.91 ms |
| SQLAlchemy 2 | **5** | **10.1M** (6.0M + 4.1M) | 0.10 ms | 287 B / 1.7 KiB | 4.10 ms |
| SQLModel | **5** | **10.2M** (6.1M + 4.0M) | 0.12 ms | 287 B / 1.7 KiB | 4.28 ms |
| Oxyde | **6** | **6.7M** (2.8M + 3.8M) | 0.10 ms | 229 B / 1.8 KiB | 3.15 ms |
| Django ORM | **6** | **9.0M** (4.0M + 5.1M) | 0.12 ms | 686 B / 1.8 KiB | 4.05 ms |
| SeaORM (Rust) | **7** | **5.4M** (885k + 4.5M) | 0.09 ms | 269 B / 1.8 KiB | 1.97 ms |
<!-- /dorm:bench -->

### 9. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **37.3M** (21.8M + 15.4M) | 0 B | **6** | 0.81 ms | 3.50 ms |
| Iceaxe | **80.0M** (66.7M + 13.3M) | 2.83 MiB | **2** | 0.78 ms | 5.79 ms |
| **pgdorm** | **80.5M** (2.5M + 78.0M) | 253.5 KiB | **1** | 5.87 ms | 6.61 ms |
| Oxyde | **110.3M** (96.1M + 14.1M) | 3.35 MiB | **4** | 0.75 ms | 7.93 ms |
| SQLAlchemy 2 | **150.3M** (135.9M + 14.4M) | 4.42 MiB | **4** | 0.76 ms | 13.33 ms |
| SQLModel | **170.5M** (156.1M + 14.4M) | 4.95 MiB | **4** | 0.74 ms | 14.92 ms |
| Django ORM | **208.3M** (193.4M + 15.0M) | 3.12 MiB | **2** | 0.76 ms | 15.21 ms |
<!-- /dorm:bench -->

### 11. Deep 7-Table Stay Graph (`deep_join_graph`)

![Deep 7-table stay graph CPU instructions and RTTs](../docs/assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **47.1M** (18.1M + 29.0M) | 0 B | 24 | 8 | 0.99 ms | 7.38 ms |
| **pgdorm** | **53.4M** (34.7M + 18.8M) | 2.7 KiB | 2 | 3 | 1.18 ms | 5.26 ms |
| Iceaxe | **70.6M** (51.2M + 19.4M) | 6.4 KiB | 3 | 3 | 1.23 ms | 6.63 ms |
| Oxyde | **86.8M** (66.0M + 20.8M) | 7.7 KiB | 14 | 6 | 0.74 ms | 9.32 ms |
| SQLAlchemy 2 | **140.5M** (110.1M + 30.5M) | 17.2 KiB | 5 | 6 | 1.52 ms | 14.69 ms |
| Django ORM | **145.3M** (120.8M + 24.5M) | 6.8 KiB | 3 | 6 | 1.01 ms | 12.37 ms |
| SQLModel | **156.5M** (126.9M + 29.7M) | 19.3 KiB | 5 | 6 | 1.88 ms | 16.10 ms |
<!-- /dorm:bench -->

## Adapters

Every adapter lives in [`bench/adapters/`](./adapters/__init__.py) and implements the shared [`OrmAdapter`](./base.py) contract (7 ORMs total):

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

# 2. Quick smoke test (~15s across all 7 ORMs using testcontainers postgres:18-alpine)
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
