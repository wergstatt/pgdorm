# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18+ + Python 3.15+ + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, or Django — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, and SQL plan hygiene — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and technical deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 7 ORMs runs in a clean isolated process (Python subprocess or native `--release` Rust binary for SeaORM) so physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->3.2%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own idiomatic ORM query builder (using minimal `set_config` calls only where an ORM lacks a typed RLS helper, and library-safe batch chunking where required) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `19.0` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 20,000 COPY · 2,000 JSON · 200×10 split/nested · 1,000u+1,000i merge · 500 DO SELECT · 1,000 DISTINCT ON sites · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.131.1` (pgdorm-wire (Rust)) · **SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **Oxyde** `0.9.0` (oxyde-core (sqlx)) · **Iceaxe** `0.18.0` (asyncpg + Cython) · **SQLAlchemy 2** `2.1.10` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.4` (psycopg3)
- **Snapshot:** `2026-12-25T11:37:16+00:00` · rev `rzwtqkqvknms/495cb6d0c294`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pgd.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **3.1M** (1.1M + 1.9M) | 4.4M (SeaORM (Rust)) | 1.4× |
| [2. Bulk Insert (5k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **177.3M** (56.2M + 121.1M) | 261.2M (SeaORM (Rust)) | 1.5× |
| [3. OLTP Read (5k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **84.6M** (55.2M + 29.4M) | 60.7M (SeaORM (Rust)) | 0.7× |
| [4. Point Lookup (`pgd.prepare()`)](../docs/benchmarks/point-lookup.md) | **1** vs 1 | **1.1M** (427k + 644k) | 1.3M (Iceaxe) | 1.2× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **1** vs 2 | **41.6M** (19.7M + 21.9M) | 32.8M (SeaORM (Rust)) | 0.8× |
| [6. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **53.1M** (34.5M + 18.6M) | 47.3M (SeaORM (Rust)) | 0.9× |
| [7. M:N Pydantic DTO (6 tables)](../docs/benchmarks/nested-m2m-api.md) | **1** vs 3 | **51.2M** (20.4M + 30.8M) | 49.0M (SeaORM (Rust)) | 1.0× |
| [8. Latest per Group (DISTINCT ON)](../docs/benchmarks/distinct-on-latest.md) | **1** vs 1 | **53.1M** (10.2M + 42.9M) | 61.8M (SeaORM (Rust)) | 1.2× |
| [9. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **19.2M** (6.7M + 12.6M) | 35.1M (SeaORM (Rust)) | 1.8× |
| [10. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **27.5M** (7.1M + 20.4M) | 36.6M (SeaORM (Rust)) | 1.3× |
| [11. Binary COPY Ingest (20k)](../docs/benchmarks/copy-ingest.md) | **2** vs 3 | **461.3M** (176.5M + 284.9M) | 976.0M (SeaORM (Rust)) | 2.1× |
| [12. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 5 | **206.4M** (42.0M + 164.4M) | 290.9M (SeaORM (Rust)) | 1.4× |
| [13. PG 19 ON CONFLICT DO SELECT](../docs/benchmarks/get-or-create-batch.md) | **1** vs 4 | **41.6M** (7.0M + 34.6M) | 59.2M (SeaORM (Rust)) | 1.4× |
| [14. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **3.6M** (1.8M + 1.8M) | 5.5M (Iceaxe) | 1.5× |
| [15. SKIP LOCKED Job Queue](../docs/benchmarks/work-queue-claim.md) | **1** vs 4 | **4.5M** (2.0M + 2.5M) | 5.2M (SeaORM (Rust)) | 1.2× |
| [16. Check-In Workflow (`pgd.prepare()`)](../docs/benchmarks/workflow-checkin.md) | **2** vs 9 | **5.4M** (1.9M + 3.5M) | 8.9M (SeaORM (Rust)) | 1.7× |
| [17. Sequential Escalation](../docs/benchmarks/workflow-escalation.md) | **6** vs 8 | **8.9M** (5.0M + 3.9M) | 8.2M (SeaORM (Rust)) | 0.9× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.1M** (1.1M + 1.9M) | 0.29 ms | 502 B / 495 B | 2.06 ms (IQR 0.25) |
| Iceaxe | **4** | **5.3M** (2.1M + 3.2M) | 0.11 ms | 479 B / 207 B | 2.89 ms (IQR 1.03) |
| Django ORM | **4** | **6.1M** (2.4M + 3.7M) | 0.06 ms | 589 B / 220 B | 2.95 ms (IQR 0.20) |
| SQLModel | **4** | **7.4M** (4.4M + 3.0M) | 0.10 ms | 395 B / 201 B | 3.03 ms (IQR 0.43) |
| SQLAlchemy 2 | **4** | **7.4M** (3.8M + 3.6M) | 0.11 ms | 395 B / 201 B | 3.20 ms (IQR 0.25) |
| SeaORM (Rust) | **6** | **4.4M** (688k + 3.8M) | 0.05 ms | 358 B / 236 B | 1.24 ms (IQR 0.06) |
| Oxyde | **6** | **6.2M** (2.3M + 4.0M) | 0.09 ms | 545 B / 429 B | 3.05 ms (IQR 0.44) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->3.0M<!-- /dorm:benchval -->` instr) retires more client instructions than Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->1.1M<!-- /dorm:benchval -->` instr** — beating every peer on total CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **177.3M** (56.2M + 121.1M) | 1 | 7.43 ms | 264.3 KiB | 1 / 1 | 14.12 ms |
| SeaORM (Rust) | **261.2M** (65.7M + 195.5M) | 5 | 8.63 ms | 264.3 KiB | 5 / 5 | 20.42 ms |
| SQLAlchemy 2 | **670.6M** (390.3M + 280.3M) | 3 | 11.31 ms | 528.0 KiB | 1 / 5 | 48.53 ms |
| SQLModel | **673.6M** (394.6M + 279.0M) | 3 | 11.67 ms | 528.0 KiB | 1 / 5 | 49.74 ms |
| Oxyde | **981.2M** (794.0M + 187.2M) | 4 | 9.05 ms | 283.8 KiB | 5 / 5 | 68.92 ms |
| Django ORM | **1.20B** (1.05B + 156.7M) | 3 | 7.60 ms | 253.2 KiB | 5 / 5 | 79.17 ms |
| Iceaxe | **2.12B** (1.78B + 343.7M) | 3 | 12.54 ms | 523.1 KiB | 1 / 1 | 143.8 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **60.7M** (30.4M + 30.2M) | 0 B | 0 B | 3 | 1.88 ms | 4.07 ms |
| **pgdorm** | **84.6M** (55.2M + 29.4M) | 394 B | 1.88 MiB | 1 | 2.02 ms | 5.72 ms |
| Iceaxe | **163.6M** (134.5M + 29.1M) | 1278 B | 6.10 MiB | 1 | 1.93 ms | 9.91 ms |
| Oxyde | **215.2M** (185.3M + 29.9M) | 1435 B | 8.71 MiB | 2 | 2.00 ms | 14.07 ms |
| Django ORM | **231.1M** (196.1M + 35.0M) | 549 B | 2.94 MiB | 1 | 2.52 ms | 15.34 ms |
| SQLAlchemy 2 | **261.8M** (230.8M + 30.9M) | 1889 B | 9.84 MiB | 3 | 2.09 ms | 20.08 ms |
| SQLModel | **307.0M** (276.4M + 30.6M) | 2126 B | 10.98 MiB | 3 | 2.02 ms | 23.31 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **19.2M** (6.7M + 12.6M) | 258.7 KiB | 1 | 0.93 ms | 1.89 ms |
| SeaORM (Rust) | **35.1M** (20.7M + 14.5M) | 0 B | 3 | 0.91 ms | 2.72 ms |
| Iceaxe | **90.1M** (77.1M + 13.1M) | 2.55 MiB | 1 | 1.36 ms | 5.92 ms |
| Django ORM | **97.1M** (81.5M + 15.6M) | 1.77 MiB | 1 | 1.74 ms | 7.37 ms |
| Oxyde | **109.6M** (95.7M + 13.9M) | 3.47 MiB | 2 | 0.98 ms | 7.37 ms |
| SQLAlchemy 2 | **135.9M** (121.2M + 14.7M) | 3.97 MiB | 3 | 1.42 ms | 10.43 ms |
| SQLModel | **161.5M** (146.6M + 14.9M) | 4.43 MiB | 3 | 1.06 ms | 13.41 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **32.8M** (18.2M + 14.7M) | 6 | 0 B | 0.71 ms | 3.02 ms |
| **pgdorm** | **41.6M** (19.7M + 21.9M) | 1 | 693.7 KiB | 1.52 ms | 3.75 ms |
| Iceaxe | **61.6M** (48.4M + 13.2M) | 2 | 2.27 MiB | 0.79 ms | 4.81 ms |
| Oxyde | **91.8M** (78.2M + 13.6M) | 4 | 3.32 MiB | 0.71 ms | 6.80 ms |
| SQLAlchemy 2 | **136.5M** (121.7M + 14.7M) | 4 | 4.39 MiB | 1.25 ms | 12.56 ms |
| SQLModel | **156.3M** (141.9M + 14.4M) | 4 | 4.92 MiB | 0.71 ms | 13.91 ms |
| Django ORM | **181.3M** (166.0M + 15.3M) | 2 | 2.21 MiB | 0.75 ms | 12.90 ms |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **206.4M** (42.0M + 164.4M) | 892.4 KiB | 13.18 ms | 127.9 KiB / 107.8 KiB | 19.90 ms |
| SeaORM (Rust) | **6** | **290.9M** (43.9M + 246.9M) | 0 B | 23.90 ms | 154.3 KiB / 110.4 KiB | 37.71 ms |
| SQLAlchemy 2 | **5** | **532.4M** (304.0M + 228.4M) | 3.94 MiB | 15.87 ms | 259.7 KiB / 112.3 KiB | 53.18 ms |
| SQLModel | **5** | **544.1M** (315.8M + 228.3M) | 4.15 MiB | 16.18 ms | 259.7 KiB / 112.3 KiB | 54.70 ms |
| Oxyde | **6** | **546.9M** (299.8M + 247.1M) | 3.07 MiB | 20.14 ms | 187.6 KiB / 91.8 KiB | 68.20 ms |
| Iceaxe | **5** | **846.2M** (613.0M + 233.2M) | 2.56 MiB | 16.88 ms | 255.9 KiB / 130.8 KiB | 72.59 ms |
| Django ORM | **6** | **2.87B** (2.60B + 275.3M) | 7.92 MiB | 19.67 ms | 262.0 KiB / 82.0 KiB | 218.4 ms |
<!-- /dorm:bench -->

### 8. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.6M** (1.8M + 1.8M) | 0.13 ms | 361 B / 1.7 KiB | 1.81 ms |
| Iceaxe | **5** | **5.5M** (1.8M + 3.7M) | 0.10 ms | 239 B / 1.7 KiB | 2.60 ms |
| SQLAlchemy 2 | **5** | **10.2M** (6.0M + 4.2M) | 0.11 ms | 287 B / 1.7 KiB | 4.09 ms |
| SQLModel | **5** | **10.3M** (6.2M + 4.1M) | 0.12 ms | 287 B / 1.7 KiB | 4.35 ms |
| Oxyde | **6** | **7.5M** (3.0M + 4.5M) | 0.12 ms | 229 B / 1.8 KiB | 4.46 ms |
| Django ORM | **6** | **9.0M** (4.0M + 5.0M) | 0.12 ms | 686 B / 1.8 KiB | 3.94 ms |
| SeaORM (Rust) | **7** | **5.6M** (875k + 4.7M) | 0.08 ms | 269 B / 1.8 KiB | 2.16 ms |
<!-- /dorm:bench -->

### 9. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **27.5M** (7.1M + 20.4M) | 245.9 KiB | **1** | 1.93 ms | 3.31 ms |
| SeaORM (Rust) | **36.6M** (21.8M + 14.8M) | 0 B | **6** | 0.78 ms | 3.38 ms |
| Iceaxe | **80.2M** (66.6M + 13.6M) | 2.82 MiB | **2** | 0.85 ms | 5.98 ms |
| Oxyde | **107.2M** (94.3M + 12.8M) | 3.35 MiB | **4** | 0.63 ms | 8.57 ms |
| SQLAlchemy 2 | **150.1M** (135.7M + 14.4M) | 4.45 MiB | **4** | 0.76 ms | 13.53 ms |
| SQLModel | **170.1M** (155.9M + 14.2M) | 4.95 MiB | **4** | 0.71 ms | 14.90 ms |
| Django ORM | **208.1M** (193.4M + 14.7M) | 3.12 MiB | **2** | 0.69 ms | 15.10 ms |
<!-- /dorm:bench -->

### 11. Deep 7-Table Stay Graph (`deep_join_graph`)

![Deep 7-table stay graph CPU instructions and RTTs](../docs/assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **47.3M** (18.2M + 29.1M) | 0 B | 24 | 8 | 1.11 ms | 7.37 ms |
| **pgdorm** | **53.1M** (34.5M + 18.6M) | 2.7 KiB | 2 | 3 | 1.41 ms | 5.42 ms |
| Iceaxe | **70.9M** (51.3M + 19.6M) | 6.2 KiB | 3 | 3 | 1.16 ms | 6.51 ms |
| Oxyde | **87.2M** (66.3M + 20.9M) | 7.7 KiB | 14 | 6 | 0.72 ms | 10.39 ms |
| SQLAlchemy 2 | **140.2M** (109.9M + 30.3M) | 17.2 KiB | 5 | 6 | 1.60 ms | 14.56 ms |
| Django ORM | **145.3M** (120.8M + 24.5M) | 6.8 KiB | 3 | 6 | 1.01 ms | 12.06 ms |
| SQLModel | **156.8M** (126.7M + 30.1M) | 19.3 KiB | 5 | 6 | 1.51 ms | 15.74 ms |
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
