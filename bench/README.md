# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18+ + Python 3.15+ + Rust** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, or Django — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, and SQL plan hygiene — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and technical deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 4 ORMs runs in a clean Python process so native physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->3.8%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own idiomatic ORM query builder (using minimal `set_config` calls only where an ORM lacks a typed RLS helper, and library-safe batch chunking where required) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `19.0` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 2,000 JSON · 200×10 split/nested · 1,000u+1,000i merge · 20×25 RLS · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.116.0` (pgdorm-wire (Rust)) · **SQLAlchemy 2** `2.1.9` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.3` (psycopg3)
- **Snapshot:** `2026-12-15T19:35:30+00:00` · rev `mxlxpykoytsw/99ac6fa7b017`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pg.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **3.2M** (993k + 2.2M) | 7.1M (Django ORM) | 2.2× |
| [2. Bulk Insert (10k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **252.9M** (128.9M + 123.9M) | 666.9M (SQLModel) | 2.6× |
| [3. OLTP Read (10k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **72.1M** (43.7M + 28.3M) | 226.9M (Django ORM) | 3.1× |
| [4. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **18.2M** (6.0M + 12.2M) | 95.6M (Django ORM) | 5.2× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **1** vs 2 | **68.8M** (26.5M + 42.3M) | 135.7M (SQLAlchemy 2) | 2.0× |
| [6. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 5 | **221.3M** (55.9M + 165.4M) | 530.8M (SQLAlchemy 2) | 2.4× |
| [7. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **3.3M** (1.5M + 1.8M) | 9.0M (Django ORM) | 2.7× |
| [8. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **80.5M** (2.5M + 78.0M) | 149.2M (SQLAlchemy 2) | 1.9× |
| [9. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **50.1M** (31.5M + 18.6M) | 139.6M (SQLAlchemy 2) | 2.8× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.2M** (993k + 2.2M) | 0.34 ms | 502 B / 495 B | 2.94 ms (IQR 1.17) |
| Django ORM | **4** | **7.1M** (2.5M + 4.5M) | 0.09 ms | 589 B / 220 B | 7.48 ms (IQR 8.51) |
| SQLAlchemy 2 | **4** | **7.4M** (3.8M + 3.5M) | 0.12 ms | 395 B / 201 B | 3.46 ms (IQR 0.32) |
| SQLModel | **4** | **7.9M** (4.4M + 3.5M) | 0.13 ms | 395 B / 201 B | 3.58 ms (IQR 0.53) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->2.7M<!-- /dorm:benchval -->` instr) retires more client instructions than Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.5M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->993k<!-- /dorm:benchval -->` instr** — beating every peer on total CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **252.9M** (128.9M + 123.9M) | 1 | 7.77 ms | 264.3 KiB | 1 / 1 | 19.11 ms |
| SQLModel | **666.9M** (389.9M + 277.0M) | 3 | 12.08 ms | 528.0 KiB | 1 / 5 | 50.24 ms |
| SQLAlchemy 2 | **671.0M** (391.7M + 279.3M) | 3 | 11.52 ms | 528.0 KiB | 1 / 5 | 48.37 ms |
| Django ORM | **1.21B** (1.05B + 158.7M) | 3 | 9.44 ms | 253.2 KiB | 5 / 5 | 121.7 ms |
<!-- /dorm:bench -->

### 3. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **72.1M** (43.7M + 28.3M) | 380 B | 1.82 MiB | 1 | 2.11 ms | 5.21 ms |
| Django ORM | **226.9M** (195.4M + 31.4M) | 549 B | 2.94 MiB | 1 | 2.79 ms | 17.58 ms |
| SQLAlchemy 2 | **261.5M** (231.6M + 29.9M) | 1868 B | 9.77 MiB | 3 | 2.08 ms | 20.26 ms |
| SQLModel | **306.1M** (276.7M + 29.5M) | 2115 B | 10.95 MiB | 3 | 1.93 ms | 23.80 ms |
<!-- /dorm:bench -->

### 4. API JSON Endpoint (`api_json`)

![API JSON endpoint CPU instructions](../docs/assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **18.2M** (6.0M + 12.2M) | 259.2 KiB | 1 | 1.01 ms | 2.10 ms |
| Django ORM | **95.6M** (81.2M + 14.4M) | 1.77 MiB | 1 | 1.17 ms | 7.26 ms |
| SQLAlchemy 2 | **134.5M** (120.6M + 13.9M) | 3.96 MiB | 3 | 1.54 ms | 11.85 ms |
| SQLModel | **160.1M** (145.9M + 14.2M) | 4.42 MiB | 3 | 0.96 ms | 14.33 ms |
<!-- /dorm:bench -->

### 5. Parent + Children Graph Load (`split_load`)

![Parent and children graph load CPU instructions and RTTs](../docs/assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **68.8M** (26.5M + 42.3M) | 1 | 672.2 KiB | 3.21 ms | 5.80 ms |
| SQLAlchemy 2 | **135.7M** (121.7M + 14.0M) | 4 | 4.39 MiB | 0.68 ms | 12.37 ms |
| SQLModel | **155.4M** (141.9M + 13.6M) | 4 | 4.91 MiB | 0.74 ms | 16.36 ms |
| Django ORM | **180.5M** (165.9M + 14.6M) | 2 | 2.21 MiB | 0.73 ms | 12.61 ms |
<!-- /dorm:bench -->

### 7. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **221.3M** (55.9M + 165.4M) | 891.7 KiB | 13.50 ms | 127.9 KiB / 107.8 KiB | 21.39 ms |
| SQLAlchemy 2 | **5** | **530.8M** (303.7M + 227.1M) | 3.94 MiB | 17.19 ms | 259.7 KiB / 112.3 KiB | 54.19 ms |
| SQLModel | **5** | **542.6M** (316.0M + 226.6M) | 4.15 MiB | 16.61 ms | 259.7 KiB / 112.3 KiB | 54.26 ms |
| Django ORM | **6** | **2.88B** (2.60B + 274.1M) | 7.91 MiB | 18.25 ms | 262.0 KiB / 82.0 KiB | 231.4 ms |
<!-- /dorm:bench -->

### 8. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **3.3M** (1.5M + 1.8M) | 0.11 ms | 351 B / 1.7 KiB | 1.72 ms |
| SQLAlchemy 2 | **5** | **9.3M** (6.0M + 3.3M) | 0.11 ms | 287 B / 1.7 KiB | 3.51 ms |
| SQLModel | **5** | **10.2M** (6.2M + 4.1M) | 0.11 ms | 287 B / 1.7 KiB | 3.80 ms |
| Django ORM | **6** | **9.0M** (4.0M + 5.0M) | 0.13 ms | 686 B / 1.8 KiB | 3.55 ms |
<!-- /dorm:bench -->

### 9. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **80.5M** (2.5M + 78.0M) | 254.0 KiB | **1** | 6.07 ms | 6.97 ms |
| SQLAlchemy 2 | **149.2M** (135.6M + 13.6M) | 4.44 MiB | **4** | 0.81 ms | 14.68 ms |
| SQLModel | **173.6M** (156.6M + 17.0M) | 4.93 MiB | **4** | 1.88 ms | 17.65 ms |
| Django ORM | **208.9M** (193.6M + 15.3M) | 3.12 MiB | **2** | 1.32 ms | 15.48 ms |
<!-- /dorm:bench -->

### 11. Deep 7-Table Stay Graph (`deep_join_graph`)

![Deep 7-table stay graph CPU instructions and RTTs](../docs/assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **50.1M** (31.5M + 18.6M) | 2.6 KiB | 2 | 0 | 1.14 ms | 5.13 ms |
| SQLAlchemy 2 | **139.6M** (109.3M + 30.2M) | 17.1 KiB | 5 | 0 | 1.59 ms | 14.30 ms |
| Django ORM | **145.5M** (120.9M + 24.6M) | 6.8 KiB | 3 | 6 | 1.06 ms | 12.77 ms |
| SQLModel | **157.9M** (127.4M + 30.5M) | 19.3 KiB | 5 | 0 | 1.51 ms | 16.67 ms |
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
