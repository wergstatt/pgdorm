# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18+ + pure Python 3.14+/3.15+** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, or Django — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, and SQL plan hygiene — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and technical deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 7 Python ORMs runs in a clean isolated Python subprocess so physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes ([`proxy.py`](./proxy.py), [`proxy_proc.py`](./proxy_proc.py), [`load.py`](./load.py)):** Measured objectively on the PostgreSQL v3 TCP stream via a local proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). Single-client workloads (1–20) never inject sleep delays during timing — `RTTs × your DB ping` gives the analytical network floor delta. Concurrent load workloads (21–22) run through a separate-process delayed TCP proxy injecting real `0 ms` and `1 ms` packet delay (verified with a live `SELECT 1` ping) to measure lock-hold throughput and pool contention directly.
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->9.5%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own typed ORM or SQL Core query builder (with library-safe batch chunking where required) and passes identical correctness assertions on every iteration. The only raw-SQL exceptions in measured workloads are minimal `SELECT set_config(...)` calls on `rls_tenant_query` (`Django ORM`, `Iceaxe`, `Oxyde`) and three pre-existing `execute_raw` fallbacks retained in `Oxyde` `0.9.0` (`get_or_create_batch`, `work_queue_claim`, `distinct_on_latest`) where its Python ORM lacks `ON CONFLICT`, `SKIP LOCKED`, and `DISTINCT ON` APIs.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `19.0` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 2,000 bulk update · 20,000 COPY · 200×10 nested JSON · 10×50 keyset · 1,000u+1,000i merge · 500 DO SELECT · 1,000 rich types · 1,000 DISTINCT ON sites · 100,000 stream export · 50×200 top-N · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.136.0` (psycopg[binary] (libpq)) · **SQLDataclass** `0.4.3` (asyncpg) · **Oxyde** `0.9.0` (oxyde-core (sqlx)) · **Iceaxe** `0.18.0` (asyncpg + Cython) · **SQLAlchemy 2** `2.1.10` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.4` (psycopg3)
- **Snapshot:** `2026-12-29T23:57:01+00:00` · rev `tuoskrowvzoq/0c35780a3fce`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pgd.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 1 | **22.8M** (2.9M + 19.8M) | 3.7M (SQLModel) | 0.2× |
| [2. Bulk Insert (5k)](../docs/benchmarks/bulk-insert.md) | **1** vs 1 | **348.0M** (154.9M + 193.1M) | 367.6M (SQLModel) | 1.1× |
| [3. Bulk Update (2k)](../docs/benchmarks/bulk-update.md) | **1** vs 1 | **193.0M** (60.7M + 132.3M) | 190.1M (SQLModel) | 1.0× |
| [4. OLTP Read (5k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **104.9M** (75.6M + 29.3M) | 231.9M (Django ORM) | 2.2× |
| [5. Point Lookup (`pgd.prepare()`)](../docs/benchmarks/point-lookup.md) | **1** vs 1 | **1.4M** (701k + 653k) | 1.8M (Django ORM) | 1.4× |
| [6. Keyset Pagination (`pgd.prepare()`)](../docs/benchmarks/keyset-pagination.md) | **10** vs 10 | **25.3M** (14.8M + 10.6M) | 44.5M (SQLModel) | 1.8× |
| [7. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **46.6M** (27.8M + 18.8M) | 135.8M (Iceaxe) | 2.9× |
| [8. M:N Pydantic DTO (6 tables)](../docs/benchmarks/nested-m2m-api.md) | **1** vs 1 | **55.3M** (22.9M + 32.3M) | 86.0M (SQLModel) | 1.6× |
| [9. Latest per Group (DISTINCT ON)](../docs/benchmarks/distinct-on-latest.md) | **1** vs 1 | **57.9M** (14.9M + 43.0M) | 69.5M (Iceaxe) | 1.2× |
| [10. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 1 | **49.7M** (2.0M + 47.7M) | 44.4M (SQLModel) | 0.9× |
| [11. Binary COPY Ingest (20k)](../docs/benchmarks/copy-ingest.md) | **2** vs 1 | **1.03B** (433.0M + 598.9M) | 1.49B (SQLModel) | 1.4× |
| [12. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 1 | **247.7M** (80.7M + 167.1M) | 230.4M (SQLModel) | 0.9× |
| [13. PG 19 ON CONFLICT DO SELECT](../docs/benchmarks/get-or-create-batch.md) | **1** vs 1 | **69.9M** (16.0M + 54.0M) | 56.9M (SQLModel) | 0.8× |
| [14. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **4.5M** (2.3M + 2.1M) | 9.1M (Django ORM) | 2.0× |
| [15. Rich PG Types (1k)](../docs/benchmarks/rich-types-codec.md) | **3** vs 2 | **144.5M** (78.9M + 65.5M) | 249.2M (SQLModel) | 1.7× |
| [16. SKIP LOCKED Job Queue](../docs/benchmarks/work-queue-claim.md) | **1** vs 1 | **3.8M** (769k + 3.0M) | 5.3M (SQLModel) | 1.4× |
| [17. Check-In Workflow (`pgd.prepare()`)](../docs/benchmarks/workflow-checkin.md) | **2** vs 4 | **9.2M** (4.9M + 4.4M) | 6.6M (SQLModel) | 0.7× |
| [18. Sequential Escalation](../docs/benchmarks/workflow-escalation.md) | **6** vs 8 | **11.1M** (5.3M + 5.7M) | 11.5M (SQLAlchemy 2) | 1.0× |
| [19. Streaming Export (100k)](../docs/benchmarks/stream-export.md) | **1** vs 16 | **2.82B** (2.29B + 531.1M) | 4.81B (SQLDataclass) | 1.7× |
| [20. Nested Top-N (50x3x5)](../docs/benchmarks/nested-top-n.md) | **1** vs 1 | **48.5M** (27.8M + 20.7M) | 45.6M (SQLModel) | 0.9× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SQLModel | **1** | **3.7M** (1.4M + 2.3M) | 0.14 ms | 339 B / 56 B | 3.18 ms (IQR 2.02) |
| SQLDataclass | **1** | **18.6M** (1.0M + 17.5M) | 0.10 ms | 339 B / 56 B | 3.57 ms (IQR 3.22) |
| **pgdorm** | **1** | **22.8M** (2.9M + 19.8M) | 0.16 ms | 442 B / 1.1 KiB | 6.20 ms (IQR 7.34) |
| SQLAlchemy 2 | **1** | **45.4M** (1.4M + 43.9M) | 0.14 ms | 339 B / 56 B | 3.99 ms (IQR 2.91) |
| Django ORM | **4** | **19.6M** (2.4M + 17.2M) | 0.06 ms | 729 B / 240 B | 3.71 ms (IQR 0.79) |
| Iceaxe | **4** | **35.0M** (2.1M + 32.9M) | 0.11 ms | 479 B / 207 B | 2.61 ms (IQR 1.50) |
| Oxyde | **6** | **23.4M** (2.3M + 21.1M) | 0.09 ms | 545 B / 429 B | 2.77 ms (IQR 0.45) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->5.5M<!-- /dorm:benchval -->` client instr) retires more client instructions than sync Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`) or hand-assembled `AUTOCOMMIT` writable CTEs in `SQLDataclass`/`SQLAlchemy 2`/`SQLModel` (`1` RTT, `1.0M–1.4M` client instr). Using compile-once `pgd.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->2.9M<!-- /dorm:benchval -->` client instr** while keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->1–6<!-- /dorm:benchval --> RTTs** (saving 3–5 round trips against `Iceaxe`, `Django ORM`, and `Oxyde`).

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **348.0M** (154.9M + 193.1M) | 1 | 14.10 ms | 264.4 KiB | 1 / 1 | 27.47 ms |
| SQLModel | **367.6M** (189.3M + 178.3M) | 1 | 18.41 ms | 264.5 KiB | 1 / 1 | 40.28 ms |
| SQLAlchemy 2 | **490.0M** (188.6M + 301.4M) | 1 | 12.64 ms | 264.5 KiB | 1 / 1 | 29.70 ms |
| SQLDataclass | **558.5M** (189.8M + 368.7M) | 1 | 15.63 ms | 264.5 KiB | 1 / 1 | 40.66 ms |
| Oxyde | **1.48B** (793.3M + 689.6M) | 4 | 13.90 ms | 283.8 KiB | 5 / 5 | 73.80 ms |
| Django ORM | **1.58B** (1.05B + 536.2M) | 1 | 14.11 ms | 253.2 KiB | 1 / 5 | 85.52 ms |
| Iceaxe | **3.54B** (1.75B + 1.78B) | 3 | 26.42 ms | 523.1 KiB | 1 / 1 | 170.2 ms |
<!-- /dorm:bench -->

### 3. Bulk Update (`bulk_update`)

![Bulk update CPU instructions and RTTs](../docs/assets/art/diagrams/bench-bulk-update.svg)

<!-- dorm:bench bulk_update -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLModel | **1** | **190.1M** (55.4M + 134.7M) | 513.1 KiB | 16.60 ms | 106.5 KiB / 28 B | 25.20 ms |
| **pgdorm** | **1** | **193.0M** (60.7M + 132.3M) | 718.2 KiB | 10.80 ms | 106.5 KiB / 33 B | 18.59 ms |
| SQLAlchemy 2 | **1** | **302.2M** (55.3M + 246.9M) | 512.0 KiB | 10.93 ms | 106.5 KiB / 28 B | 18.25 ms |
| SQLDataclass | **1** | **317.5M** (55.4M + 262.1M) | 507.9 KiB | 12.40 ms | 106.5 KiB / 28 B | 19.92 ms |
| Iceaxe | **3** | **2.25B** (614.8M + 1.63B) | 2.82 MiB | 28.88 ms | 207.9 KiB / 37.1 KiB | 85.96 ms |
| Oxyde | **4** | **1.55B** (251.4M + 1.30B) | 4.58 MiB | 60.59 ms | 176.7 KiB / 74 B | 97.37 ms |
| Django ORM | **6** | **5.97B** (4.74B + 1.24B) | 10.83 MiB | 33.63 ms | 520.6 KiB / 183 B | 430.0 ms |
<!-- /dorm:bench -->

### 4. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **104.9M** (75.6M + 29.3M) | 388 B | 1.86 MiB | 1 | 2.03 ms | 6.70 ms |
| Django ORM | **231.9M** (195.8M + 36.1M) | 549 B | 2.94 MiB | 1 | 4.04 ms | 17.30 ms |
| Oxyde | **273.2M** (183.9M + 89.3M) | 1435 B | 8.71 MiB | 2 | 1.98 ms | 13.61 ms |
| SQLModel | **297.9M** (269.9M + 28.0M) | 1695 B | 8.70 MiB | 1 | 4.16 ms | 27.04 ms |
| Iceaxe | **318.8M** (135.1M + 183.7M) | 1283 B | 6.12 MiB | 1 | 1.80 ms | 10.28 ms |
| SQLAlchemy 2 | **391.0M** (232.1M + 158.9M) | 1934 B | 9.84 MiB | 1 | 2.84 ms | 18.47 ms |
| SQLDataclass | **391.7M** (194.7M + 197.1M) | 476 B | 2.42 MiB | 1 | 1.85 ms | 18.07 ms |
<!-- /dorm:bench -->

### 6. Keyset Pagination (`keyset_pagination`)

![Keyset pagination CPU instructions and RTTs](../docs/assets/art/diagrams/bench-keyset-pagination.svg)

<!-- dorm:bench keyset_pagination -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **10** | **25.3M** (14.8M + 10.6M) | 68.7 KiB | 0.41 ms | 822 B / 37.6 KiB | 7.64 ms |
| SQLModel | **10** | **44.5M** (33.7M + 10.8M) | 421.3 KiB | 0.53 ms | 842 B / 36.0 KiB | 11.63 ms |
| Django ORM | **10** | **51.9M** (39.0M + 12.9M) | 109.9 KiB | 0.43 ms | 4.4 KiB / 40.1 KiB | 10.40 ms |
| SQLAlchemy 2 | **10** | **103.6M** (31.0M + 72.6M) | 434.8 KiB | 0.39 ms | 842 B / 36.0 KiB | 7.78 ms |
| SQLDataclass | **10** | **110.1M** (25.3M + 84.7M) | 340.7 KiB | 0.50 ms | 842 B / 36.0 KiB | 10.85 ms |
| Iceaxe | **10** | **144.2M** (23.3M + 121.0M) | 347.8 KiB | 0.53 ms | 870 B / 36.0 KiB | 6.84 ms |
| Oxyde | **20** | **102.8M** (27.6M + 75.3M) | 363.8 KiB | 0.68 ms | 964 B / 38.0 KiB | 8.30 ms |
<!-- /dorm:bench -->

### 12. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLModel | **1** | **230.4M** (86.3M + 144.1M) | 1.17 MiB | 12.21 ms | 129.0 KiB / 107.4 KiB | 22.60 ms |
| **pgdorm** | **1** | **247.7M** (80.7M + 167.1M) | 916.8 KiB | 13.37 ms | 127.5 KiB / 107.7 KiB | 21.57 ms |
| SQLAlchemy 2 | **1** | **271.0M** (86.1M + 184.9M) | 1.17 MiB | 10.03 ms | 129.0 KiB / 107.4 KiB | 18.83 ms |
| SQLDataclass | **1** | **373.4M** (86.7M + 286.7M) | 1.16 MiB | 10.30 ms | 129.0 KiB / 107.4 KiB | 20.87 ms |
| Oxyde | **6** | **886.7M** (299.7M + 587.0M) | 3.07 MiB | 20.03 ms | 187.6 KiB / 91.8 KiB | 50.58 ms |
| Iceaxe | **5** | **1.78B** (615.4M + 1.16B) | 2.56 MiB | 19.35 ms | 255.9 KiB / 130.8 KiB | 78.46 ms |
| Django ORM | **6** | **2.91B** (2.60B + 308.9M) | 8.13 MiB | 20.98 ms | 378.1 KiB / 54.7 KiB | 230.3 ms |
<!-- /dorm:bench -->

### 14. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **4.5M** (2.3M + 2.1M) | 0.13 ms | 335 B / 1.8 KiB | 1.56 ms |
| SQLModel | **5** | **10.4M** (6.1M + 4.3M) | 0.12 ms | 287 B / 1.7 KiB | 5.04 ms |
| Iceaxe | **5** | **28.0M** (1.9M + 26.1M) | 0.10 ms | 239 B / 1.7 KiB | 3.24 ms |
| SQLAlchemy 2 | **5** | **37.5M** (6.0M + 31.5M) | 0.11 ms | 287 B / 1.7 KiB | 4.36 ms |
| SQLDataclass | **5** | **38.6M** (3.9M + 34.7M) | 0.11 ms | 287 B / 1.7 KiB | 3.91 ms |
| Django ORM | **6** | **9.1M** (4.0M + 5.1M) | 0.12 ms | 858 B / 1.8 KiB | 3.94 ms |
| Oxyde | **6** | **28.8M** (3.0M + 25.8M) | 0.12 ms | 229 B / 1.8 KiB | 4.18 ms |
<!-- /dorm:bench -->

### 15. Rich PostgreSQL Types Codec (`rich_types_codec`)

![Rich PostgreSQL types codec CPU instructions](../docs/assets/art/diagrams/bench-rich-types.svg)

<!-- dorm:bench rich_types_codec -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLModel | **2** | **249.2M** (149.5M + 99.8M) | 1.86 MiB | 5.86 ms | 244.5 KiB / 61.8 KiB | 22.78 ms |
| SQLDataclass | **2** | **397.6M** (124.0M + 273.6M) | 1.20 MiB | 4.42 ms | 244.5 KiB / 61.8 KiB | 18.67 ms |
| SQLAlchemy 2 | **2** | **443.8M** (148.7M + 295.1M) | 1.86 MiB | 4.70 ms | 244.5 KiB / 61.8 KiB | 22.11 ms |
| Django ORM | **2** | **545.7M** (438.8M + 106.9M) | 3.13 MiB | 3.70 ms | 246.2 KiB / 56.9 KiB | 44.42 ms |
| **pgdorm** | **3** | **144.5M** (78.9M + 65.5M) | 453.7 KiB | 6.76 ms | 183.2 KiB / 41.5 KiB | 12.23 ms |
| Iceaxe | **4** | **1.32B** (479.2M + 843.9M) | 1.85 MiB | 5.22 ms | 243.6 KiB / 80.2 KiB | 43.41 ms |
| Oxyde | **6** | **617.5M** (291.8M + 325.7M) | 4.04 MiB | 3.90 ms | 185.0 KiB / 60.7 KiB | 34.10 ms |
<!-- /dorm:bench -->

### 10. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SQLModel | **44.4M** (1.6M + 42.8M) | 789.2 KiB | **1** | 2.94 ms | 4.20 ms |
| **pgdorm** | **49.7M** (2.0M + 47.7M) | 269.1 KiB | **1** | 3.44 ms | 4.64 ms |
| SQLDataclass | **72.8M** (1.4M + 71.5M) | 784.0 KiB | **1** | 3.19 ms | 4.32 ms |
| SQLAlchemy 2 | **78.1M** (1.6M + 76.5M) | 789.6 KiB | **1** | 3.08 ms | 4.41 ms |
| Django ORM | **95.8M** (9.2M + 86.6M) | 543.6 KiB | **1** | 6.22 ms | 8.56 ms |
| Oxyde | **159.9M** (92.0M + 67.9M) | 3.32 MiB | **4** | 0.77 ms | 8.69 ms |
| Iceaxe | **187.8M** (65.6M + 122.3M) | 2.58 MiB | **2** | 1.19 ms | 7.50 ms |
<!-- /dorm:bench -->

### 7. Deep 7-Table Stay Graph (`deep_join_graph`)

![Deep 7-table stay graph CPU instructions and RTTs](../docs/assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **46.6M** (27.8M + 18.8M) | 2.8 KiB | 2 | 3 | 1.22 ms | 4.74 ms |
| Iceaxe | **135.8M** (51.2M + 84.6M) | 6.2 KiB | 3 | 3 | 1.38 ms | 7.38 ms |
| Oxyde | **144.7M** (65.4M + 79.2M) | 7.7 KiB | 10 | 6 | 0.90 ms | 8.74 ms |
| Django ORM | **146.5M** (120.3M + 26.3M) | 6.8 KiB | 3 | 6 | 1.04 ms | 12.58 ms |
| SQLDataclass | **147.6M** (58.5M + 89.1M) | 2.9 KiB | 3 | 3 | 1.40 ms | 8.66 ms |
| SQLModel | **151.3M** (121.5M + 29.8M) | 15.2 KiB | 3 | 5 | 1.60 ms | 14.21 ms |
| SQLAlchemy 2 | **249.5M** (110.0M + 139.5M) | 17.4 KiB | 3 | 5 | 1.80 ms | 16.47 ms |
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
