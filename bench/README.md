# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18+ + pure Python 3.14+/3.15+** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, or Django — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, and SQL plan hygiene — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and technical deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 7 Python ORMs runs in a clean isolated Python subprocess so physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes ([`proxy.py`](./proxy.py), [`proxy_proc.py`](./proxy_proc.py), [`load.py`](./load.py)):** Measured objectively on the PostgreSQL v3 TCP stream via a local proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). Single-client workloads (1–20) never inject sleep delays during timing — `RTTs × your DB ping` gives the analytical network floor delta. Concurrent load workloads (21–22) run through a separate-process delayed TCP proxy injecting real `0 ms` and `1 ms` packet delay (verified with a live `SELECT 1` ping) to measure lock-hold throughput and pool contention directly.
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->2.9%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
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
- **Snapshot:** `2026-12-30T03:13:11+00:00` · rev `vmvlnssrmkvn/d92aaff08b0a`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pgd.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 1 | **5.2M** (2.8M + 2.4M) | 3.0M (SQLDataclass) | 0.6× |
| [2. Bulk Insert (5k)](../docs/benchmarks/bulk-insert.md) | **1** vs 1 | **324.2M** (154.8M + 169.4M) | 361.5M (SQLAlchemy 2) | 1.1× |
| [3. Bulk Update (2k)](../docs/benchmarks/bulk-update.md) | **1** vs 1 | **192.0M** (60.8M + 131.2M) | 187.5M (SQLModel) | 1.0× |
| [4. OLTP Read (5k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **103.9M** (75.6M + 28.4M) | 164.6M (Iceaxe) | 1.6× |
| [5. Point Lookup (`pgd.prepare()`)](../docs/benchmarks/point-lookup.md) | **1** vs 1 | **1.5M** (710k + 796k) | 1.2M (Iceaxe) | 0.8× |
| [6. Keyset Pagination (`pgd.prepare()`)](../docs/benchmarks/keyset-pagination.md) | **10** vs 10 | **25.1M** (14.8M + 10.3M) | 34.4M (SQLDataclass) | 1.4× |
| [7. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **46.8M** (27.8M + 19.0M) | 71.2M (Iceaxe) | 1.5× |
| [8. M:N Pydantic DTO (6 tables)](../docs/benchmarks/nested-m2m-api.md) | **1** vs 1 | **55.2M** (23.0M + 32.2M) | 63.6M (Iceaxe) | 1.2× |
| [9. Latest per Group (DISTINCT ON)](../docs/benchmarks/distinct-on-latest.md) | **1** vs 1 | **57.3M** (14.8M + 42.5M) | 66.3M (Iceaxe) | 1.2× |
| [10. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 1 | **50.1M** (2.1M + 47.9M) | 44.3M (SQLDataclass) | 0.9× |
| [11. Binary COPY Ingest (20k)](../docs/benchmarks/copy-ingest.md) | **2** vs 1 | **993.4M** (432.7M + 560.7M) | 1.47B (SQLModel) | 1.5× |
| [12. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 1 | **247.8M** (80.8M + 167.0M) | 223.1M (SQLAlchemy 2) | 0.9× |
| [13. PG 19 ON CONFLICT DO SELECT](../docs/benchmarks/get-or-create-batch.md) | **1** vs 1 | **50.8M** (16.1M + 34.7M) | 54.6M (SQLDataclass) | 1.1× |
| [14. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **4.7M** (2.4M + 2.3M) | 5.8M (Iceaxe) | 1.2× |
| [15. Rich PG Types (1k)](../docs/benchmarks/rich-types-codec.md) | **3** vs 2 | **144.3M** (78.8M + 65.5M) | 221.2M (SQLDataclass) | 1.5× |
| [16. SKIP LOCKED Job Queue](../docs/benchmarks/work-queue-claim.md) | **1** vs 1 | **3.1M** (785k + 2.3M) | 3.4M (SQLDataclass) | 1.1× |
| [17. Check-In Workflow (`pgd.prepare()`)](../docs/benchmarks/workflow-checkin.md) | **2** vs 4 | **8.4M** (4.9M + 3.5M) | 6.6M (SQLDataclass) | 0.8× |
| [18. Sequential Escalation](../docs/benchmarks/workflow-escalation.md) | **6** vs 8 | **10.4M** (5.3M + 5.1M) | 9.6M (Iceaxe) | 0.9× |
| [19. Streaming Export (100k)](../docs/benchmarks/stream-export.md) | **1** vs 16 | **2.79B** (2.28B + 512.1M) | 4.79B (SQLDataclass) | 1.7× |
| [20. Nested Top-N (50x3x5)](../docs/benchmarks/nested-top-n.md) | **1** vs 1 | **48.3M** (27.7M + 20.6M) | 39.8M (SQLDataclass) | 0.8× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **1** | **3.0M** (989k + 2.0M) | 0.11 ms | 339 B / 56 B | 1.52 ms (IQR 0.23) |
| SQLModel | **1** | **3.5M** (1.3M + 2.2M) | 0.10 ms | 339 B / 56 B | 2.01 ms (IQR 0.20) |
| SQLAlchemy 2 | **1** | **3.6M** (1.4M + 2.2M) | 0.10 ms | 339 B / 56 B | 2.04 ms (IQR 0.11) |
| **pgdorm** | **1** | **5.2M** (2.8M + 2.4M) | 0.37 ms | 442 B / 1.1 KiB | 2.60 ms (IQR 0.54) |
| Iceaxe | **4** | **5.2M** (2.1M + 3.1M) | 0.10 ms | 479 B / 207 B | 2.75 ms (IQR 0.78) |
| Django ORM | **4** | **5.7M** (2.4M + 3.3M) | 0.06 ms | 729 B / 240 B | 2.85 ms (IQR 0.39) |
| Oxyde | **6** | **6.2M** (2.3M + 3.9M) | 0.08 ms | 545 B / 429 B | 2.50 ms (IQR 0.34) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->5.5M<!-- /dorm:benchval -->` client instr) retires more client instructions than sync Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`) or hand-assembled `AUTOCOMMIT` writable CTEs in `SQLDataclass`/`SQLAlchemy 2`/`SQLModel` (`1` RTT, `1.0M–1.4M` client instr). Using compile-once `pgd.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->2.8M<!-- /dorm:benchval -->` client instr** while keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->1–6<!-- /dorm:benchval --> RTTs** (saving 3–5 round trips against `Iceaxe`, `Django ORM`, and `Oxyde`).

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **324.2M** (154.8M + 169.4M) | 1 | 12.51 ms | 264.4 KiB | 1 / 1 | 24.84 ms |
| SQLAlchemy 2 | **361.5M** (188.7M + 172.8M) | 1 | 11.10 ms | 264.5 KiB | 1 / 1 | 27.61 ms |
| SQLModel | **362.5M** (189.4M + 173.1M) | 1 | 11.13 ms | 264.5 KiB | 1 / 1 | 27.93 ms |
| SQLDataclass | **377.7M** (188.4M + 189.3M) | 1 | 11.87 ms | 264.5 KiB | 1 / 1 | 28.06 ms |
| Oxyde | **1.04B** (794.3M + 244.1M) | 4 | 14.65 ms | 283.8 KiB | 5 / 5 | 72.91 ms |
| Django ORM | **1.24B** (1.04B + 199.8M) | 1 | 12.59 ms | 253.2 KiB | 1 / 5 | 82.17 ms |
| Iceaxe | **2.15B** (1.75B + 398.4M) | 3 | 17.34 ms | 523.1 KiB | 1 / 1 | 147.8 ms |
<!-- /dorm:bench -->

### 3. Bulk Update (`bulk_update`)

![Bulk update CPU instructions and RTTs](../docs/assets/art/diagrams/bench-bulk-update.svg)

<!-- dorm:bench bulk_update -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLModel | **1** | **187.5M** (55.5M + 132.1M) | 513.1 KiB | 9.60 ms | 106.5 KiB / 28 B | 15.56 ms |
| SQLAlchemy 2 | **1** | **187.6M** (55.2M + 132.4M) | 512.0 KiB | 9.77 ms | 106.5 KiB / 28 B | 16.14 ms |
| **pgdorm** | **1** | **192.0M** (60.8M + 131.2M) | 718.5 KiB | 10.73 ms | 106.5 KiB / 33 B | 16.72 ms |
| SQLDataclass | **1** | **194.5M** (55.0M + 139.4M) | 507.9 KiB | 10.26 ms | 106.5 KiB / 28 B | 15.75 ms |
| Iceaxe | **3** | **902.6M** (618.5M + 284.0M) | 2.82 MiB | 25.39 ms | 207.9 KiB / 37.1 KiB | 83.10 ms |
| Oxyde | **4** | **728.8M** (248.8M + 480.0M) | 4.58 MiB | 55.43 ms | 176.7 KiB / 74 B | 85.05 ms |
| Django ORM | **6** | **5.20B** (4.72B + 479.6M) | 10.83 MiB | 32.68 ms | 520.6 KiB / 183 B | 404.6 ms |
<!-- /dorm:bench -->

### 4. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **103.9M** (75.6M + 28.4M) | 388 B | 1.86 MiB | 1 | 1.93 ms | 6.45 ms |
| Iceaxe | **164.6M** (134.9M + 29.7M) | 1282 B | 6.12 MiB | 1 | 2.00 ms | 10.21 ms |
| Oxyde | **215.0M** (183.9M + 31.1M) | 1435 B | 8.71 MiB | 2 | 3.30 ms | 13.99 ms |
| SQLDataclass | **221.7M** (193.1M + 28.6M) | 471 B | 2.40 MiB | 1 | 1.91 ms | 14.35 ms |
| Django ORM | **229.3M** (194.6M + 34.7M) | 549 B | 2.94 MiB | 1 | 2.71 ms | 15.69 ms |
| SQLAlchemy 2 | **266.2M** (236.0M + 30.2M) | 1930 B | 9.82 MiB | 1 | 3.16 ms | 19.41 ms |
| SQLModel | **298.7M** (268.8M + 29.9M) | 1696 B | 8.71 MiB | 1 | 3.02 ms | 21.77 ms |
<!-- /dorm:bench -->

### 6. Keyset Pagination (`keyset_pagination`)

![Keyset pagination CPU instructions and RTTs](../docs/assets/art/diagrams/bench-keyset-pagination.svg)

<!-- dorm:bench keyset_pagination -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **10** | **25.1M** (14.8M + 10.3M) | 68.8 KiB | 0.49 ms | 822 B / 37.6 KiB | 6.79 ms |
| SQLDataclass | **10** | **34.4M** (24.9M + 9.5M) | 341.0 KiB | 0.35 ms | 842 B / 36.0 KiB | 6.62 ms |
| Iceaxe | **10** | **35.2M** (23.3M + 12.0M) | 348.1 KiB | 0.58 ms | 870 B / 36.0 KiB | 6.26 ms |
| SQLAlchemy 2 | **10** | **41.3M** (31.3M + 9.9M) | 434.7 KiB | 0.33 ms | 842 B / 36.0 KiB | 7.87 ms |
| SQLModel | **10** | **42.3M** (33.4M + 8.9M) | 421.4 KiB | 0.34 ms | 842 B / 36.0 KiB | 7.65 ms |
| Django ORM | **10** | **53.1M** (38.9M + 14.3M) | 109.4 KiB | 0.32 ms | 4.4 KiB / 40.1 KiB | 9.60 ms |
| Oxyde | **20** | **45.3M** (27.5M + 17.8M) | 363.8 KiB | 0.54 ms | 964 B / 38.0 KiB | 7.55 ms |
<!-- /dorm:bench -->

### 12. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLAlchemy 2 | **1** | **223.1M** (86.0M + 137.1M) | 1.17 MiB | 9.49 ms | 129.0 KiB / 107.4 KiB | 17.84 ms |
| SQLModel | **1** | **224.0M** (86.4M + 137.6M) | 1.17 MiB | 9.52 ms | 129.0 KiB / 107.4 KiB | 17.45 ms |
| SQLDataclass | **1** | **227.6M** (85.8M + 141.8M) | 1.16 MiB | 10.08 ms | 129.0 KiB / 107.4 KiB | 18.58 ms |
| **pgdorm** | **1** | **247.8M** (80.8M + 167.0M) | 917.1 KiB | 13.50 ms | 127.5 KiB / 107.7 KiB | 21.43 ms |
| Oxyde | **6** | **546.0M** (297.6M + 248.5M) | 3.07 MiB | 19.70 ms | 187.6 KiB / 91.8 KiB | 50.94 ms |
| Iceaxe | **5** | **849.6M** (616.5M + 233.1M) | 2.56 MiB | 16.54 ms | 255.9 KiB / 130.8 KiB | 72.69 ms |
| Django ORM | **6** | **2.90B** (2.60B + 306.6M) | 8.13 MiB | 21.33 ms | 378.1 KiB / 54.7 KiB | 226.0 ms |
<!-- /dorm:bench -->

### 14. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **4.7M** (2.4M + 2.3M) | 0.10 ms | 335 B / 1.8 KiB | 1.56 ms |
| Iceaxe | **5** | **5.8M** (1.8M + 4.0M) | 0.11 ms | 239 B / 1.7 KiB | 3.45 ms |
| SQLDataclass | **5** | **7.6M** (3.8M + 3.8M) | 0.11 ms | 287 B / 1.7 KiB | 3.41 ms |
| SQLAlchemy 2 | **5** | **10.0M** (6.0M + 4.1M) | 0.12 ms | 287 B / 1.7 KiB | 4.44 ms |
| SQLModel | **5** | **10.2M** (6.1M + 4.1M) | 0.11 ms | 287 B / 1.7 KiB | 4.33 ms |
| Oxyde | **6** | **6.9M** (2.9M + 4.1M) | 0.14 ms | 229 B / 1.8 KiB | 3.01 ms |
| Django ORM | **6** | **9.2M** (4.0M + 5.2M) | 0.12 ms | 858 B / 1.8 KiB | 3.94 ms |
<!-- /dorm:bench -->

### 15. Rich PostgreSQL Types Codec (`rich_types_codec`)

![Rich PostgreSQL types codec CPU instructions](../docs/assets/art/diagrams/bench-rich-types.svg)

<!-- dorm:bench rich_types_codec -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **2** | **221.2M** (124.0M + 97.2M) | 1.20 MiB | 4.54 ms | 244.5 KiB / 61.8 KiB | 18.42 ms |
| SQLAlchemy 2 | **2** | **245.8M** (148.0M + 97.7M) | 1.86 MiB | 4.36 ms | 244.5 KiB / 61.8 KiB | 20.92 ms |
| SQLModel | **2** | **246.1M** (149.4M + 96.7M) | 1.86 MiB | 4.27 ms | 244.5 KiB / 61.8 KiB | 20.65 ms |
| Django ORM | **2** | **543.6M** (437.3M + 106.2M) | 3.13 MiB | 3.32 ms | 246.2 KiB / 56.9 KiB | 43.77 ms |
| **pgdorm** | **3** | **144.3M** (78.8M + 65.5M) | 453.5 KiB | 6.40 ms | 183.2 KiB / 41.5 KiB | 11.91 ms |
| Iceaxe | **4** | **586.6M** (479.2M + 107.4M) | 1.85 MiB | 5.28 ms | 243.6 KiB / 80.2 KiB | 46.99 ms |
| Oxyde | **6** | **382.8M** (292.2M + 90.6M) | 4.04 MiB | 3.68 ms | 185.0 KiB / 60.7 KiB | 31.75 ms |
<!-- /dorm:bench -->

### 10. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **44.3M** (1.3M + 43.0M) | 774.5 KiB | **1** | 2.84 ms | 4.06 ms |
| SQLModel | **44.3M** (1.6M + 42.7M) | 661.4 KiB | **1** | 2.84 ms | 4.11 ms |
| SQLAlchemy 2 | **44.5M** (1.7M + 42.8M) | 621.8 KiB | **1** | 2.86 ms | 4.05 ms |
| **pgdorm** | **50.1M** (2.1M + 47.9M) | 273.5 KiB | **1** | 3.19 ms | 4.20 ms |
| Iceaxe | **78.9M** (65.4M + 13.5M) | 2.55 MiB | **2** | 0.86 ms | 5.87 ms |
| Django ORM | **94.9M** (9.2M + 85.7M) | 543.5 KiB | **1** | 5.86 ms | 8.11 ms |
| Oxyde | **107.2M** (92.7M + 14.4M) | 3.32 MiB | **4** | 0.80 ms | 7.66 ms |
<!-- /dorm:bench -->

### 7. Deep 7-Table Stay Graph (`deep_join_graph`)

![Deep 7-table stay graph CPU instructions and RTTs](../docs/assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **46.8M** (27.8M + 19.0M) | 2.8 KiB | 2 | 3 | 1.15 ms | 4.43 ms |
| Iceaxe | **71.2M** (51.3M + 19.9M) | 6.4 KiB | 3 | 3 | 1.37 ms | 6.68 ms |
| SQLDataclass | **77.0M** (57.9M + 19.1M) | 3.0 KiB | 3 | 3 | 1.35 ms | 7.27 ms |
| Oxyde | **86.7M** (65.4M + 21.3M) | 7.7 KiB | 10 | 6 | 0.86 ms | 8.28 ms |
| SQLAlchemy 2 | **140.1M** (110.1M + 30.1M) | 17.4 KiB | 3 | 5 | 1.64 ms | 13.55 ms |
| Django ORM | **146.3M** (119.9M + 26.4M) | 6.8 KiB | 3 | 6 | 1.06 ms | 12.69 ms |
| SQLModel | **150.8M** (121.5M + 29.3M) | 15.2 KiB | 3 | 5 | 1.90 ms | 13.91 ms |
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
