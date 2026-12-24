# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18+ + Python 3.15+ + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, or Django — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, and SQL plan hygiene — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and technical deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 7 ORMs runs in a clean isolated process (Python subprocess or native `--release` Rust binary for SeaORM) so physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->7.0%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own idiomatic ORM query builder (using minimal `set_config` calls only where an ORM lacks a typed RLS helper, and library-safe batch chunking where required) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `19.0` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 20,000 COPY · 2,000 JSON · 200×10 split/nested · 1,000u+1,000i merge · 500 DO SELECT · 1,000 DISTINCT ON sites · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.130.0` (pgdorm-wire (Rust)) · **SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **Oxyde** `0.9.0` (oxyde-core (sqlx)) · **Iceaxe** `0.18.0` (asyncpg + Cython) · **SQLAlchemy 2** `2.1.10` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.4` (psycopg3)
- **Snapshot:** `2026-12-24T08:06:03+00:00` · rev `ouymvkyvspxs/e4691e7b4777`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pgd.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **3.0M** (1.2M + 1.8M) | 4.4M (SeaORM (Rust)) | 1.5× |
| [2. Bulk Insert (5k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **250.3M** (128.0M + 122.4M) | 261.4M (SeaORM (Rust)) | 1.0× |
| [3. OLTP Read (5k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **87.9M** (58.0M + 29.9M) | 62.0M (SeaORM (Rust)) | 0.7× |
| [4. Point Lookup (`pgd.prepare()`)](../docs/benchmarks/point-lookup.md) | **1** vs 1 | **1.2M** (438k + 763k) | 1.3M (Iceaxe) | 1.0× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **1** vs 2 | **70.8M** (27.9M + 43.0M) | 34.4M (SeaORM (Rust)) | 0.5× |
| [6. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **53.6M** (34.6M + 19.0M) | 49.3M (SeaORM (Rust)) | 0.9× |
| [7. M:N Pydantic DTO (6 tables)](../docs/benchmarks/nested-m2m-api.md) | **1** vs 3 | **139.4M** (28.1M + 111.3M) | 50.1M (SeaORM (Rust)) | 0.4× |
| [8. Latest per Group (DISTINCT ON)](../docs/benchmarks/distinct-on-latest.md) | **1** vs 1 | **53.5M** (10.8M + 42.8M) | 61.9M (SeaORM (Rust)) | 1.2× |
| [9. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **19.5M** (6.4M + 13.1M) | 35.4M (SeaORM (Rust)) | 1.8× |
| [10. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **82.2M** (2.5M + 79.7M) | 37.8M (SeaORM (Rust)) | 0.5× |
| [11. Binary COPY Ingest (20k)](../docs/benchmarks/copy-ingest.md) | **2** vs 3 | **746.0M** (457.5M + 288.5M) | 970.7M (SeaORM (Rust)) | 1.3× |
| [12. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 5 | **219.7M** (55.3M + 164.4M) | 291.7M (SeaORM (Rust)) | 1.3× |
| [13. PG 19 ON CONFLICT DO SELECT](../docs/benchmarks/get-or-create-batch.md) | **1** vs 4 | **45.2M** (10.3M + 34.9M) | 59.4M (SeaORM (Rust)) | 1.3× |
| [14. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **3.6M** (1.8M + 1.8M) | 5.6M (SeaORM (Rust)) | 1.6× |
| [15. SKIP LOCKED Job Queue](../docs/benchmarks/work-queue-claim.md) | **1** vs 4 | **4.5M** (2.0M + 2.5M) | 5.2M (SeaORM (Rust)) | 1.2× |
| [16. Check-In Workflow (`pgd.prepare()`)](../docs/benchmarks/workflow-checkin.md) | **2** vs 9 | **5.5M** (1.9M + 3.6M) | 8.9M (SeaORM (Rust)) | 1.6× |
| [17. Sequential Escalation](../docs/benchmarks/workflow-escalation.md) | **6** vs 8 | **9.6M** (5.0M + 4.6M) | 8.4M (SeaORM (Rust)) | 0.9× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.0M** (1.2M + 1.8M) | 0.34 ms | 502 B / 495 B | 2.45 ms (IQR 0.69) |
| Iceaxe | **4** | **5.3M** (2.1M + 3.3M) | 0.11 ms | 479 B / 207 B | 3.19 ms (IQR 1.26) |
| Django ORM | **4** | **6.3M** (2.4M + 3.9M) | 0.07 ms | 589 B / 220 B | 3.19 ms (IQR 1.07) |
| SQLAlchemy 2 | **4** | **7.4M** (3.8M + 3.5M) | 0.12 ms | 395 B / 201 B | 3.85 ms (IQR 0.43) |
| SQLModel | **4** | **8.0M** (4.4M + 3.6M) | 0.13 ms | 395 B / 201 B | 4.04 ms (IQR 0.24) |
| SeaORM (Rust) | **6** | **4.4M** (679k + 3.7M) | 0.07 ms | 358 B / 236 B | 1.55 ms (IQR 0.08) |
| Oxyde | **6** | **6.3M** (2.3M + 4.0M) | 0.10 ms | 545 B / 429 B | 3.44 ms (IQR 0.28) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->3.0M<!-- /dorm:benchval -->` instr) retires more client instructions than Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->1.2M<!-- /dorm:benchval -->` instr** — beating every peer on total CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **250.3M** (128.0M + 122.4M) | 1 | 8.58 ms | 264.3 KiB | 1 / 1 | 21.82 ms |
| SeaORM (Rust) | **261.4M** (66.0M + 195.4M) | 5 | 11.26 ms | 264.3 KiB | 5 / 5 | 25.67 ms |
| SQLAlchemy 2 | **671.7M** (392.2M + 279.5M) | 3 | 14.32 ms | 528.0 KiB | 1 / 5 | 60.40 ms |
| SQLModel | **671.8M** (393.0M + 278.8M) | 3 | 14.08 ms | 528.0 KiB | 1 / 5 | 60.28 ms |
| Oxyde | **979.4M** (792.8M + 186.5M) | 4 | 11.38 ms | 283.8 KiB | 5 / 5 | 85.14 ms |
| Django ORM | **1.24B** (1.05B + 194.0M) | 3 | 9.35 ms | 253.2 KiB | 5 / 5 | 99.73 ms |
| Iceaxe | **2.13B** (1.78B + 342.0M) | 3 | 15.91 ms | 523.1 KiB | 1 / 1 | 180.2 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **62.0M** (30.6M + 31.4M) | 0 B | 0 B | 3 | 2.48 ms | 5.14 ms |
| **pgdorm** | **87.9M** (58.0M + 29.9M) | 394 B | 1.89 MiB | 1 | 2.44 ms | 7.61 ms |
| Iceaxe | **165.0M** (134.7M + 30.3M) | 1280 B | 6.11 MiB | 1 | 2.46 ms | 12.93 ms |
| Oxyde | **214.0M** (183.4M + 30.6M) | 1435 B | 8.71 MiB | 2 | 2.38 ms | 17.35 ms |
| Django ORM | **231.0M** (195.4M + 35.6M) | 549 B | 2.94 MiB | 1 | 2.86 ms | 18.85 ms |
| SQLAlchemy 2 | **263.0M** (231.4M + 31.6M) | 1883 B | 9.83 MiB | 3 | 3.95 ms | 23.64 ms |
| SQLModel | **308.5M** (276.8M + 31.7M) | 2136 B | 10.98 MiB | 3 | 2.55 ms | 28.30 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **19.5M** (6.4M + 13.1M) | 258.6 KiB | 1 | 1.84 ms | 3.39 ms |
| SeaORM (Rust) | **35.4M** (20.6M + 14.8M) | 0 B | 3 | 1.09 ms | 3.21 ms |
| Iceaxe | **91.6M** (77.9M + 13.7M) | 2.55 MiB | 1 | 1.23 ms | 7.70 ms |
| Django ORM | **96.8M** (81.5M + 15.2M) | 1.77 MiB | 1 | 1.30 ms | 8.36 ms |
| Oxyde | **109.4M** (94.7M + 14.7M) | 3.47 MiB | 2 | 1.76 ms | 9.21 ms |
| SQLAlchemy 2 | **134.6M** (121.4M + 13.2M) | 3.97 MiB | 3 | 0.86 ms | 12.76 ms |
| SQLModel | **162.1M** (146.4M + 15.7M) | 4.43 MiB | 3 | 1.80 ms | 15.79 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **34.4M** (18.9M + 15.5M) | 6 | 0 B | 1.50 ms | 4.28 ms |
| Iceaxe | **62.3M** (48.6M + 13.7M) | 2 | 2.27 MiB | 1.05 ms | 6.24 ms |
| **pgdorm** | **70.8M** (27.9M + 43.0M) | 1 | 688.7 KiB | 3.59 ms | 6.73 ms |
| Oxyde | **94.2M** (79.2M + 15.0M) | 4 | 3.32 MiB | 1.62 ms | 8.58 ms |
| SQLAlchemy 2 | **136.0M** (121.4M + 14.6M) | 4 | 4.40 MiB | 0.88 ms | 14.70 ms |
| SQLModel | **157.7M** (142.4M + 15.3M) | 4 | 4.90 MiB | 1.74 ms | 17.29 ms |
| Django ORM | **181.5M** (165.4M + 16.1M) | 2 | 2.21 MiB | 1.01 ms | 16.28 ms |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **219.7M** (55.3M + 164.4M) | 892.4 KiB | 15.50 ms | 127.9 KiB / 107.8 KiB | 24.27 ms |
| SeaORM (Rust) | **6** | **291.7M** (43.9M + 247.8M) | 0 B | 29.99 ms | 154.3 KiB / 110.4 KiB | 45.06 ms |
| SQLAlchemy 2 | **5** | **534.5M** (303.4M + 231.0M) | 3.94 MiB | 19.72 ms | 259.7 KiB / 112.3 KiB | 65.84 ms |
| SQLModel | **5** | **546.3M** (318.0M + 228.3M) | 4.15 MiB | 19.68 ms | 259.7 KiB / 112.3 KiB | 66.49 ms |
| Oxyde | **6** | **636.2M** (297.4M + 338.8M) | 3.07 MiB | 23.79 ms | 187.6 KiB / 91.8 KiB | 61.27 ms |
| Iceaxe | **5** | **847.8M** (613.3M + 234.6M) | 2.56 MiB | 20.95 ms | 255.9 KiB / 130.8 KiB | 90.41 ms |
| Django ORM | **6** | **2.89B** (2.62B + 274.4M) | 7.91 MiB | 22.86 ms | 262.0 KiB / 82.0 KiB | 282.2 ms |
<!-- /dorm:bench -->

### 8. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.6M** (1.8M + 1.8M) | 0.12 ms | 361 B / 1.7 KiB | 1.65 ms |
| Iceaxe | **5** | **5.7M** (1.8M + 3.9M) | 0.12 ms | 239 B / 1.7 KiB | 3.63 ms |
| SQLAlchemy 2 | **5** | **10.0M** (5.9M + 4.0M) | 0.13 ms | 287 B / 1.7 KiB | 4.50 ms |
| SQLModel | **5** | **10.3M** (6.1M + 4.2M) | 0.12 ms | 287 B / 1.7 KiB | 4.57 ms |
| Oxyde | **6** | **7.0M** (2.8M + 4.2M) | 0.13 ms | 229 B / 1.8 KiB | 3.64 ms |
| Django ORM | **6** | **9.0M** (4.0M + 5.1M) | 0.13 ms | 686 B / 1.8 KiB | 4.31 ms |
| SeaORM (Rust) | **7** | **5.6M** (889k + 4.7M) | 0.10 ms | 269 B / 1.8 KiB | 2.19 ms |
<!-- /dorm:bench -->

### 9. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **37.8M** (21.9M + 15.8M) | 0 B | **6** | 1.05 ms | 4.22 ms |
| Iceaxe | **80.3M** (66.7M + 13.7M) | 2.83 MiB | **2** | 0.99 ms | 7.57 ms |
| **pgdorm** | **82.2M** (2.5M + 79.7M) | 253.5 KiB | **1** | 6.76 ms | 7.73 ms |
| Oxyde | **113.3M** (95.6M + 17.7M) | 3.35 MiB | **4** | 1.50 ms | 10.20 ms |
| SQLAlchemy 2 | **150.3M** (135.3M + 15.0M) | 4.45 MiB | **4** | 0.93 ms | 16.26 ms |
| SQLModel | **172.0M** (156.7M + 15.3M) | 4.93 MiB | **4** | 1.64 ms | 18.12 ms |
| Django ORM | **210.6M** (194.8M + 15.8M) | 3.12 MiB | **2** | 0.94 ms | 18.06 ms |
<!-- /dorm:bench -->

### 11. Deep 7-Table Stay Graph (`deep_join_graph`)

![Deep 7-table stay graph CPU instructions and RTTs](../docs/assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **49.3M** (18.3M + 31.0M) | 0 B | 24 | 8 | 1.21 ms | 11.60 ms |
| **pgdorm** | **53.6M** (34.6M + 19.0M) | 2.7 KiB | 2 | 3 | 1.42 ms | 6.38 ms |
| Iceaxe | **64.0M** (44.2M + 19.8M) | 6.4 KiB | 3 | 3 | 1.44 ms | 7.95 ms |
| Oxyde | **85.9M** (64.4M + 21.4M) | 7.7 KiB | 14 | 6 | 0.91 ms | 10.62 ms |
| SQLAlchemy 2 | **140.6M** (109.8M + 30.8M) | 17.2 KiB | 5 | 6 | 1.90 ms | 17.57 ms |
| Django ORM | **145.3M** (120.5M + 24.8M) | 6.8 KiB | 3 | 6 | 1.68 ms | 15.56 ms |
| SQLModel | **158.6M** (127.4M + 31.2M) | 19.5 KiB | 5 | 6 | 1.96 ms | 18.90 ms |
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
