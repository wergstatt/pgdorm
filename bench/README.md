# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18+ + pure Python 3.14+/3.15+** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, or Django — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, and SQL plan hygiene — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and technical deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 7 Python ORMs runs in a clean isolated Python subprocess so physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->3.0%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own typed ORM or SQL Core query builder (with library-safe batch chunking where required) and passes identical correctness assertions on every iteration. The only raw-SQL exceptions in measured workloads are minimal `SELECT set_config(...)` calls on `rls_tenant_query` (`Django ORM`, `Iceaxe`, `Oxyde`) and three pre-existing `execute_raw` fallbacks retained in `Oxyde` `0.9.0` (`get_or_create_batch`, `work_queue_claim`, `distinct_on_latest`) where its Python ORM lacks `ON CONFLICT`, `SKIP LOCKED`, and `DISTINCT ON` APIs.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `19.0` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 2,000 bulk update · 20,000 COPY · 200×10 nested JSON · 10×50 keyset · 1,000u+1,000i merge · 500 DO SELECT · 1,000 rich types · 1,000 DISTINCT ON sites · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.135.0` (psycopg[binary] (libpq)) · **SQLDataclass** `0.4.3` (asyncpg) · **Oxyde** `0.9.0` (oxyde-core (sqlx)) · **Iceaxe** `0.18.0` (asyncpg + Cython) · **SQLAlchemy 2** `2.1.10` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.4` (psycopg3)
- **Snapshot:** `2026-12-29T07:46:25+00:00` · rev `mqurzpmpqnmq/c2d341bad825`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pgd.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 1 | **7.2M** (4.7M + 2.4M) | 2.9M (SQLDataclass) | 0.4× |
| [2. Bulk Insert (5k)](../docs/benchmarks/bulk-insert.md) | **1** vs 1 | **324.7M** (155.4M + 169.3M) | 363.3M (SQLAlchemy 2) | 1.1× |
| [3. Bulk Update (2k)](../docs/benchmarks/bulk-update.md) | **1** vs 1 | **192.5M** (61.3M + 131.2M) | 187.6M (SQLAlchemy 2) | 1.0× |
| [4. OLTP Read (5k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **163.8M** (134.0M + 29.8M) | 164.4M (Iceaxe) | 1.0× |
| [5. Point Lookup (`pgd.prepare()`)](../docs/benchmarks/point-lookup.md) | **1** vs 1 | **1.9M** (1.3M + 635k) | 1.3M (Iceaxe) | 0.7× |
| [6. Keyset Pagination (`pgd.prepare()`)](../docs/benchmarks/keyset-pagination.md) | **10** vs 10 | **36.2M** (25.4M + 10.8M) | 33.7M (SQLDataclass) | 0.9× |
| [7. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **79.3M** (60.3M + 19.0M) | 70.9M (Iceaxe) | 0.9× |
| [8. M:N Pydantic DTO (6 tables)](../docs/benchmarks/nested-m2m-api.md) | **1** vs 1 | **77.9M** (47.4M + 30.6M) | 63.3M (Iceaxe) | 0.8× |
| [9. Latest per Group (DISTINCT ON)](../docs/benchmarks/distinct-on-latest.md) | **1** vs 1 | **68.5M** (25.8M + 42.7M) | 66.4M (Iceaxe) | 1.0× |
| [10. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 1 | **49.6M** (3.5M + 46.1M) | 44.2M (SQLDataclass) | 0.9× |
| [11. Binary COPY Ingest (20k)](../docs/benchmarks/copy-ingest.md) | **2** vs 1 | **994.0M** (434.9M + 559.2M) | 1.47B (SQLDataclass) | 1.5× |
| [12. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 1 | **248.0M** (81.7M + 166.3M) | 223.3M (SQLDataclass) | 0.9× |
| [13. PG 19 ON CONFLICT DO SELECT](../docs/benchmarks/get-or-create-batch.md) | **1** vs 1 | **51.0M** (16.3M + 34.7M) | 55.4M (SQLDataclass) | 1.1× |
| [14. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **6.1M** (4.0M + 2.1M) | 5.1M (Iceaxe) | 0.8× |
| [15. Rich PG Types (1k)](../docs/benchmarks/rich-types-codec.md) | **3** vs 2 | **148.6M** (83.0M + 65.6M) | 221.3M (SQLDataclass) | 1.5× |
| [16. SKIP LOCKED Job Queue](../docs/benchmarks/work-queue-claim.md) | **1** vs 1 | **5.3M** (3.0M + 2.3M) | 3.1M (SQLDataclass) | 0.6× |
| [17. Check-In Workflow (`pgd.prepare()`)](../docs/benchmarks/workflow-checkin.md) | **2** vs 4 | **10.9M** (7.0M + 3.9M) | 6.0M (SQLDataclass) | 0.6× |
| [18. Sequential Escalation](../docs/benchmarks/workflow-escalation.md) | **6** vs 8 | **15.7M** (10.3M + 5.4M) | 9.5M (SQLDataclass) | 0.6× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **1** | **2.9M** (998k + 1.9M) | 0.11 ms | 339 B / 56 B | 1.71 ms (IQR 0.40) |
| SQLModel | **1** | **3.4M** (1.3M + 2.1M) | 0.10 ms | 339 B / 56 B | 2.08 ms (IQR 0.22) |
| SQLAlchemy 2 | **1** | **3.7M** (1.4M + 2.2M) | 0.10 ms | 339 B / 56 B | 1.99 ms (IQR 0.46) |
| **pgdorm** | **1** | **7.2M** (4.7M + 2.4M) | 0.40 ms | 442 B / 1.1 KiB | 2.91 ms (IQR 1.14) |
| Iceaxe | **4** | **5.3M** (2.1M + 3.3M) | 0.10 ms | 479 B / 207 B | 2.70 ms (IQR 0.37) |
| Django ORM | **4** | **6.3M** (2.4M + 4.0M) | 0.06 ms | 729 B / 240 B | 2.85 ms (IQR 0.44) |
| Oxyde | **6** | **6.4M** (2.3M + 4.1M) | 0.10 ms | 545 B / 429 B | 3.01 ms (IQR 0.71) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->6.3M<!-- /dorm:benchval -->` client instr) retires more client instructions than sync Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`) or hand-assembled `AUTOCOMMIT` writable CTEs in `SQLDataclass`/`SQLAlchemy 2`/`SQLModel` (`1` RTT, `2.9M–3.7M` total instr). Using compile-once `pgd.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->4.7M<!-- /dorm:benchval -->` client instr** (`7.2M` total) while keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->1–6<!-- /dorm:benchval --> RTTs** (saving 3–5 round trips against `Iceaxe`, `Django ORM`, and `Oxyde`).

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **324.7M** (155.4M + 169.3M) | 1 | 12.23 ms | 264.4 KiB | 1 / 1 | 24.73 ms |
| SQLAlchemy 2 | **363.3M** (189.4M + 173.9M) | 1 | 11.53 ms | 264.5 KiB | 1 / 1 | 27.48 ms |
| SQLDataclass | **378.2M** (188.9M + 189.3M) | 1 | 11.88 ms | 264.5 KiB | 1 / 1 | 28.20 ms |
| SQLModel | **379.0M** (189.4M + 189.6M) | 1 | 11.03 ms | 264.5 KiB | 1 / 1 | 28.10 ms |
| Oxyde | **1.03B** (792.9M + 239.8M) | 4 | 14.62 ms | 283.8 KiB | 5 / 5 | 74.55 ms |
| Django ORM | **1.25B** (1.05B + 201.4M) | 1 | 13.08 ms | 253.2 KiB | 1 / 5 | 84.49 ms |
| Iceaxe | **2.17B** (1.75B + 411.8M) | 3 | 18.64 ms | 523.1 KiB | 1 / 1 | 146.8 ms |
<!-- /dorm:bench -->

### 3. Bulk Update (`bulk_update`)

![Bulk update CPU instructions and RTTs](../docs/assets/art/diagrams/bench-bulk-update.svg)

<!-- dorm:bench bulk_update -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLAlchemy 2 | **1** | **187.6M** (55.5M + 132.2M) | 512.0 KiB | 9.81 ms | 106.5 KiB / 28 B | 15.87 ms |
| SQLModel | **1** | **188.0M** (55.4M + 132.7M) | 513.1 KiB | 9.67 ms | 106.5 KiB / 28 B | 15.61 ms |
| SQLDataclass | **1** | **188.1M** (55.1M + 133.0M) | 508.1 KiB | 10.09 ms | 106.5 KiB / 28 B | 15.98 ms |
| **pgdorm** | **1** | **192.5M** (61.3M + 131.2M) | 720.3 KiB | 10.74 ms | 106.5 KiB / 33 B | 16.49 ms |
| Iceaxe | **3** | **899.2M** (612.1M + 287.1M) | 2.82 MiB | 25.58 ms | 207.9 KiB / 37.1 KiB | 81.36 ms |
| Oxyde | **4** | **732.1M** (246.8M + 485.3M) | 4.58 MiB | 59.26 ms | 176.7 KiB / 74 B | 87.95 ms |
| Django ORM | **6** | **5.23B** (4.74B + 493.2M) | 10.83 MiB | 39.21 ms | 520.6 KiB / 183 B | 420.6 ms |
<!-- /dorm:bench -->

### 4. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **163.8M** (134.0M + 29.8M) | 389 B | 1.86 MiB | 1 | 2.10 ms | 10.15 ms |
| Iceaxe | **164.4M** (134.9M + 29.6M) | 1275 B | 6.08 MiB | 1 | 3.24 ms | 10.30 ms |
| Oxyde | **212.9M** (183.2M + 29.7M) | 1435 B | 8.71 MiB | 2 | 2.13 ms | 13.94 ms |
| SQLDataclass | **222.3M** (193.5M + 28.7M) | 474 B | 2.42 MiB | 1 | 1.98 ms | 14.53 ms |
| Django ORM | **235.0M** (199.9M + 35.1M) | 549 B | 2.94 MiB | 1 | 2.76 ms | 16.20 ms |
| SQLAlchemy 2 | **253.7M** (223.8M + 29.9M) | 1458 B | 7.57 MiB | 1 | 2.21 ms | 17.78 ms |
| SQLModel | **299.0M** (269.4M + 29.6M) | 1700 B | 8.72 MiB | 1 | 2.12 ms | 21.83 ms |
<!-- /dorm:bench -->

### 6. Keyset Pagination (`keyset_pagination`)

![Keyset pagination CPU instructions and RTTs](../docs/assets/art/diagrams/bench-keyset-pagination.svg)

<!-- dorm:bench keyset_pagination -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **10** | **33.7M** (25.0M + 8.7M) | 341.0 KiB | 0.35 ms | 842 B / 36.0 KiB | 6.97 ms |
| Iceaxe | **10** | **35.9M** (23.3M + 12.6M) | 348.4 KiB | 0.77 ms | 870 B / 36.0 KiB | 7.48 ms |
| **pgdorm** | **10** | **36.2M** (25.4M + 10.8M) | 73.4 KiB | 0.64 ms | 872 B / 37.6 KiB | 10.92 ms |
| SQLAlchemy 2 | **10** | **39.8M** (30.1M + 9.7M) | 411.8 KiB | 0.36 ms | 842 B / 36.0 KiB | 7.46 ms |
| SQLModel | **10** | **43.4M** (33.6M + 9.9M) | 421.2 KiB | 0.34 ms | 842 B / 36.0 KiB | 7.49 ms |
| Django ORM | **10** | **52.1M** (39.5M + 12.6M) | 108.8 KiB | 0.42 ms | 4.4 KiB / 40.1 KiB | 9.26 ms |
| Oxyde | **20** | **46.4M** (27.6M + 18.8M) | 363.8 KiB | 0.63 ms | 964 B / 38.0 KiB | 8.51 ms |
<!-- /dorm:bench -->

### 12. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **1** | **223.3M** (85.9M + 137.3M) | 1.16 MiB | 9.73 ms | 129.0 KiB / 107.4 KiB | 17.62 ms |
| SQLModel | **1** | **223.5M** (86.1M + 137.4M) | 1.17 MiB | 9.68 ms | 129.0 KiB / 107.4 KiB | 17.71 ms |
| SQLAlchemy 2 | **1** | **225.6M** (86.1M + 139.5M) | 1.17 MiB | 9.69 ms | 129.0 KiB / 107.4 KiB | 17.43 ms |
| **pgdorm** | **1** | **248.0M** (81.7M + 166.3M) | 916.7 KiB | 13.25 ms | 127.5 KiB / 107.7 KiB | 21.25 ms |
| Oxyde | **6** | **567.8M** (297.7M + 270.1M) | 3.07 MiB | 20.74 ms | 187.6 KiB / 91.8 KiB | 51.36 ms |
| Iceaxe | **5** | **846.0M** (613.7M + 232.4M) | 2.56 MiB | 16.88 ms | 255.9 KiB / 130.8 KiB | 71.88 ms |
| Django ORM | **6** | **2.92B** (2.61B + 315.8M) | 8.14 MiB | 22.91 ms | 378.1 KiB / 54.7 KiB | 231.5 ms |
<!-- /dorm:bench -->

### 14. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **6.1M** (4.0M + 2.1M) | 0.12 ms | 335 B / 1.8 KiB | 1.88 ms |
| Iceaxe | **5** | **5.1M** (1.8M + 3.2M) | 0.10 ms | 239 B / 1.7 KiB | 2.90 ms |
| SQLDataclass | **5** | **7.8M** (3.8M + 4.0M) | 0.12 ms | 287 B / 1.7 KiB | 3.40 ms |
| SQLModel | **5** | **10.1M** (6.2M + 4.0M) | 0.13 ms | 287 B / 1.7 KiB | 4.26 ms |
| SQLAlchemy 2 | **5** | **10.1M** (6.0M + 4.1M) | 0.12 ms | 287 B / 1.7 KiB | 4.11 ms |
| Django ORM | **6** | **9.0M** (3.9M + 5.1M) | 0.12 ms | 858 B / 1.8 KiB | 3.94 ms |
| Oxyde | **6** | **10.6M** (2.9M + 7.7M) | 0.12 ms | 229 B / 1.8 KiB | 3.31 ms |
<!-- /dorm:bench -->

### 15. Rich PostgreSQL Types Codec (`rich_types_codec`)

![Rich PostgreSQL types codec CPU instructions](../docs/assets/art/diagrams/bench-rich-types.svg)

<!-- dorm:bench rich_types_codec -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **2** | **221.3M** (123.9M + 97.4M) | 1.20 MiB | 4.34 ms | 244.5 KiB / 61.8 KiB | 18.60 ms |
| SQLAlchemy 2 | **2** | **246.5M** (148.7M + 97.9M) | 1.86 MiB | 4.21 ms | 244.5 KiB / 61.8 KiB | 20.45 ms |
| SQLModel | **2** | **248.1M** (150.2M + 97.9M) | 1.86 MiB | 4.24 ms | 244.5 KiB / 61.8 KiB | 20.57 ms |
| Django ORM | **2** | **543.5M** (436.2M + 107.3M) | 3.14 MiB | 3.62 ms | 246.2 KiB / 56.9 KiB | 42.41 ms |
| **pgdorm** | **3** | **148.6M** (83.0M + 65.6M) | 453.8 KiB | 6.48 ms | 183.2 KiB / 41.5 KiB | 12.25 ms |
| Iceaxe | **4** | **587.6M** (479.1M + 108.5M) | 1.85 MiB | 5.08 ms | 243.6 KiB / 80.2 KiB | 44.40 ms |
| Oxyde | **6** | **384.7M** (291.9M + 92.8M) | 4.03 MiB | 3.62 ms | 185.0 KiB / 60.7 KiB | 32.51 ms |
<!-- /dorm:bench -->

### 10. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **44.2M** (1.3M + 42.9M) | 624.0 KiB | **1** | 2.89 ms | 4.27 ms |
| SQLModel | **44.5M** (1.6M + 42.9M) | 597.2 KiB | **1** | 2.86 ms | 4.14 ms |
| SQLAlchemy 2 | **44.5M** (1.7M + 42.9M) | 661.4 KiB | **1** | 2.88 ms | 4.09 ms |
| **pgdorm** | **49.6M** (3.5M + 46.1M) | 270.5 KiB | **1** | 3.29 ms | 4.58 ms |
| Iceaxe | **78.6M** (65.3M + 13.3M) | 2.56 MiB | **2** | 1.31 ms | 6.13 ms |
| Django ORM | **95.7M** (9.1M + 86.6M) | 543.3 KiB | **1** | 6.16 ms | 8.48 ms |
| Oxyde | **107.6M** (93.1M + 14.5M) | 3.32 MiB | **4** | 0.76 ms | 7.90 ms |
<!-- /dorm:bench -->

### 7. Deep 7-Table Stay Graph (`deep_join_graph`)

![Deep 7-table stay graph CPU instructions and RTTs](../docs/assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Iceaxe | **70.9M** (51.3M + 19.5M) | 6.3 KiB | 3 | 3 | 1.24 ms | 7.23 ms |
| SQLDataclass | **78.0M** (58.6M + 19.4M) | 2.8 KiB | 3 | 3 | 1.24 ms | 7.83 ms |
| **pgdorm** | **79.3M** (60.3M + 19.0M) | 2.9 KiB | 2 | 3 | 1.23 ms | 6.95 ms |
| Oxyde | **86.5M** (65.7M + 20.8M) | 7.7 KiB | 10 | 6 | 1.01 ms | 8.84 ms |
| SQLAlchemy 2 | **129.1M** (99.9M + 29.2M) | 13.2 KiB | 3 | 5 | 1.90 ms | 12.21 ms |
| Django ORM | **146.8M** (120.6M + 26.3M) | 6.8 KiB | 3 | 6 | 1.20 ms | 12.90 ms |
| SQLModel | **151.5M** (122.1M + 29.4M) | 15.2 KiB | 3 | 5 | 1.59 ms | 14.14 ms |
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
