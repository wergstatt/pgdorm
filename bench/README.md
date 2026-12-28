# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18+ + pure Python 3.14+/3.15+** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, or Django — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, and SQL plan hygiene — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and technical deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 7 Python ORMs runs in a clean isolated Python subprocess so physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->3.4%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own idiomatic ORM query builder (using minimal `set_config` calls only where an ORM lacks a typed RLS helper, and library-safe batch chunking where required) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `19.0` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 20,000 COPY · 2,000 JSON · 200×10 split/nested · 1,000u+1,000i merge · 500 DO SELECT · 1,000 DISTINCT ON sites · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.132.0` (psycopg[binary] (libpq)) · **SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **Oxyde** `0.9.0` (oxyde-core (sqlx)) · **Iceaxe** `0.18.0` (asyncpg + Cython) · **SQLAlchemy 2** `2.1.10` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.4` (psycopg3)
- **Snapshot:** `2026-12-27T13:34:39+00:00` · rev `kromomvsszkk/51ff0f0d206a`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pgd.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **9.0M** (6.6M + 2.4M) | 4.5M (SeaORM (Rust)) | 0.5× |
| [2. Bulk Insert (5k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **602.7M** (462.0M + 140.7M) | 260.7M (SeaORM (Rust)) | 0.4× |
| [3. OLTP Read (5k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **183.7M** (156.9M + 26.7M) | 61.6M (SeaORM (Rust)) | 0.3× |
| [4. Point Lookup (`pgd.prepare()`)](../docs/benchmarks/point-lookup.md) | **1** vs 1 | **2.3M** (1.6M + 759k) | 1.3M (Iceaxe) | 0.6× |
| [5. Split Load (200+2k)](../docs/benchmarks/split-load.md) | **1** vs 2 | **104.8M** (81.8M + 23.0M) | 33.4M (SeaORM (Rust)) | 0.3× |
| [6. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **213.2M** (193.8M + 19.5M) | 48.5M (SeaORM (Rust)) | 0.2× |
| [7. M:N Pydantic DTO (6 tables)](../docs/benchmarks/nested-m2m-api.md) | **1** vs 3 | **84.5M** (53.7M + 30.9M) | 49.4M (SeaORM (Rust)) | 0.6× |
| [8. Latest per Group (DISTINCT ON)](../docs/benchmarks/distinct-on-latest.md) | **1** vs 1 | **73.2M** (30.2M + 43.0M) | 61.7M (SeaORM (Rust)) | 0.8× |
| [9. API JSON (2k)](../docs/benchmarks/api-json.md) | **1** vs 1 | **32.9M** (1.7M + 31.1M) | 35.0M (SeaORM (Rust)) | 1.1× |
| [10. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **49.7M** (3.4M + 46.3M) | 37.0M (SeaORM (Rust)) | 0.7× |
| [11. Binary COPY Ingest (20k)](../docs/benchmarks/copy-ingest.md) | **2** vs 3 | **1.05B** (746.7M + 303.2M) | 968.1M (SeaORM (Rust)) | 0.9× |
| [12. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 5 | **322.8M** (155.9M + 166.9M) | 290.9M (SeaORM (Rust)) | 0.9× |
| [13. PG 19 ON CONFLICT DO SELECT](../docs/benchmarks/get-or-create-batch.md) | **1** vs 4 | **69.6M** (34.7M + 34.9M) | 59.4M (SeaORM (Rust)) | 0.9× |
| [14. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **6.3M** (4.2M + 2.1M) | 5.4M (SeaORM (Rust)) | 0.9× |
| [15. SKIP LOCKED Job Queue](../docs/benchmarks/work-queue-claim.md) | **1** vs 4 | **5.5M** (3.0M + 2.5M) | 5.5M (SeaORM (Rust)) | 1.0× |
| [16. Check-In Workflow (`pgd.prepare()`)](../docs/benchmarks/workflow-checkin.md) | **2** vs 9 | **13.9M** (10.0M + 3.9M) | 8.9M (SeaORM (Rust)) | 0.6× |
| [17. Sequential Escalation](../docs/benchmarks/workflow-escalation.md) | **6** vs 8 | **15.6M** (10.3M + 5.3M) | 8.3M (SeaORM (Rust)) | 0.5× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **9.0M** (6.6M + 2.4M) | 0.31 ms | 442 B / 1.1 KiB | 3.06 ms (IQR 0.68) |
| Iceaxe | **4** | **5.4M** (2.1M + 3.4M) | 0.11 ms | 479 B / 207 B | 2.64 ms (IQR 1.04) |
| Django ORM | **4** | **6.1M** (2.4M + 3.7M) | 0.06 ms | 589 B / 220 B | 3.13 ms (IQR 1.06) |
| SQLAlchemy 2 | **4** | **6.8M** (3.8M + 3.0M) | 0.11 ms | 395 B / 201 B | 3.34 ms (IQR 0.58) |
| SQLModel | **4** | **7.4M** (4.4M + 3.0M) | 0.12 ms | 395 B / 201 B | 3.50 ms (IQR 0.31) |
| SeaORM (Rust) | **6** | **4.5M** (689k + 3.8M) | 0.06 ms | 358 B / 236 B | 1.25 ms (IQR 0.18) |
| Oxyde | **6** | **6.1M** (2.3M + 3.8M) | 0.10 ms | 545 B / 429 B | 3.01 ms (IQR 0.25) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->6.3M<!-- /dorm:benchval -->` instr) retires more client instructions than Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->6.6M<!-- /dorm:benchval -->` instr** — beating every peer on total CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| SeaORM (Rust) | **260.7M** (66.0M + 194.7M) | 5 | 8.96 ms | 264.3 KiB | 5 / 5 | 20.16 ms |
| **pgdorm** | **602.7M** (462.0M + 140.7M) | 1 | 6.99 ms | 253.0 KiB | 1 / 1 | 41.74 ms |
| SQLAlchemy 2 | **673.3M** (394.6M + 278.7M) | 3 | 11.45 ms | 528.0 KiB | 1 / 5 | 49.39 ms |
| SQLModel | **675.2M** (396.7M + 278.5M) | 3 | 11.18 ms | 528.0 KiB | 1 / 5 | 48.80 ms |
| Oxyde | **980.7M** (793.7M + 186.9M) | 4 | 9.08 ms | 283.8 KiB | 5 / 5 | 69.11 ms |
| Django ORM | **1.21B** (1.05B + 156.9M) | 3 | 8.51 ms | 253.2 KiB | 5 / 5 | 80.04 ms |
| Iceaxe | **2.12B** (1.78B + 337.5M) | 3 | 12.66 ms | 523.1 KiB | 1 / 1 | 143.6 ms |
<!-- /dorm:bench -->

### 3. Bulk Update (`bulk_update`)

![Bulk update CPU instructions and RTTs](../docs/assets/art/diagrams/bench-bulk-update.svg)

<!-- dorm:bench bulk_update -->
<!-- /dorm:bench -->

### 4. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
<!-- /dorm:bench -->

### 6. Keyset Pagination (`keyset_pagination`)

![Keyset pagination CPU instructions and RTTs](../docs/assets/art/diagrams/bench-keyset-pagination.svg)

<!-- dorm:bench keyset_pagination -->
<!-- /dorm:bench -->

### 12. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **6** | **290.9M** (43.8M + 247.1M) | 0 B | 24.57 ms | 154.3 KiB / 110.4 KiB | 35.39 ms |
| **pgdorm** | **1** | **322.8M** (155.9M + 166.9M) | 1.02 MiB | 12.84 ms | 97.8 KiB / 107.7 KiB | 26.62 ms |
| SQLAlchemy 2 | **5** | **531.8M** (303.8M + 228.0M) | 3.94 MiB | 15.98 ms | 259.7 KiB / 112.3 KiB | 53.23 ms |
| Oxyde | **6** | **544.5M** (297.5M + 247.0M) | 3.07 MiB | 19.84 ms | 187.6 KiB / 91.8 KiB | 50.32 ms |
| SQLModel | **5** | **549.1M** (321.8M + 227.4M) | 4.15 MiB | 16.25 ms | 259.7 KiB / 112.3 KiB | 55.39 ms |
| Iceaxe | **5** | **844.7M** (614.5M + 230.2M) | 2.56 MiB | 16.77 ms | 255.9 KiB / 130.8 KiB | 72.64 ms |
| Django ORM | **6** | **2.88B** (2.61B + 272.3M) | 7.91 MiB | 19.02 ms | 262.0 KiB / 82.0 KiB | 222.2 ms |
<!-- /dorm:bench -->

### 14. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
<!-- /dorm:bench -->

### 15. Rich PostgreSQL Types Codec (`rich_types_codec`)

![Rich PostgreSQL types codec CPU instructions](../docs/assets/art/diagrams/bench-rich-types.svg)

<!-- dorm:bench rich_types_codec -->
<!-- /dorm:bench -->

### 10. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
<!-- /dorm:bench -->

### 7. Deep 7-Table Stay Graph (`deep_join_graph`)

![Deep 7-table stay graph CPU instructions and RTTs](../docs/assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
<!-- /dorm:bench -->

## Adapters

Every adapter lives in [`bench/adapters/`](./adapters/__init__.py) and implements the shared [`OrmAdapter`](./base.py) contract (7 Python ORMs total):

- [`pgdorm_adapter.py`](./adapters/pgdorm_adapter.py) — `pgdorm` (pure Python + `psycopg[binary]`)
- [`sqldataclass_adapter.py`](./adapters/sqldataclass_adapter.py) — SQLDataclass (`dataclass` + SQLAlchemy Core + `asyncpg`)
- [`oxyde_adapter.py`](./adapters/oxyde_adapter.py) — Oxyde (PyO3 + `oxyde-core` `sqlx` + Pydantic)
- [`iceaxe_adapter.py`](./adapters/iceaxe_adapter.py) — Iceaxe (`asyncpg` + Cython + Pydantic)
- [`sqlalchemy_adapter.py`](./adapters/sqlalchemy_adapter.py) — SQLAlchemy 2 (`asyncio` + `asyncpg`)
- [`sqlmodel_adapter.py`](./adapters/sqlmodel_adapter.py) — SQLModel (`asyncio` + `asyncpg`)
- [`django_adapter.py`](./adapters/django_adapter.py) — Django ORM (`psycopg` v3, persistent connection)

## Reproducing Locally

Requires **Python 3.14+/3.15+** and **PostgreSQL 18+** (tested on PostgreSQL 18 and 19).

```bash
# 1. Install the optional `bench` dependency group (zero custom native builds)
uv sync --group dev --group docs --group bench

# 2. Quick smoke test (~20s across all 7 Python ORMs using testcontainers postgres:19)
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
