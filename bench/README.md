# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18+ + pure Python 3.14+/3.15+** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, or Django — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, and SQL plan hygiene — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and technical deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 7 Python ORMs runs in a clean isolated Python subprocess so physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->12.2%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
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
- **Snapshot:** `2026-12-29T08:48:08+00:00` · rev `lnxkpxxxrppt/aaa33630ffa8`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pgd.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 1 | **7.2M** (4.7M + 2.4M) | 3.0M (SQLDataclass) | 0.4× |
| [2. Bulk Insert (5k)](../docs/benchmarks/bulk-insert.md) | **1** vs 1 | **324.8M** (155.1M + 169.7M) | 362.9M (SQLAlchemy 2) | 1.1× |
| [3. Bulk Update (2k)](../docs/benchmarks/bulk-update.md) | **1** vs 1 | **192.3M** (61.2M + 131.1M) | 187.6M (SQLAlchemy 2) | 1.0× |
| [4. OLTP Read (5k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **163.0M** (133.9M + 29.1M) | 162.9M (Iceaxe) | 1.0× |
| [5. Point Lookup (`pgd.prepare()`)](../docs/benchmarks/point-lookup.md) | **1** vs 1 | **2.0M** (1.3M + 715k) | 1.2M (Iceaxe) | 0.6× |
| [6. Keyset Pagination (`pgd.prepare()`)](../docs/benchmarks/keyset-pagination.md) | **10** vs 10 | **36.1M** (25.4M + 10.7M) | 34.6M (Iceaxe) | 1.0× |
| [7. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **79.5M** (60.3M + 19.2M) | 71.3M (Iceaxe) | 0.9× |
| [8. M:N Pydantic DTO (6 tables)](../docs/benchmarks/nested-m2m-api.md) | **1** vs 1 | **78.1M** (47.3M + 30.7M) | 63.5M (Iceaxe) | 0.8× |
| [9. Latest per Group (DISTINCT ON)](../docs/benchmarks/distinct-on-latest.md) | **1** vs 1 | **68.8M** (25.8M + 43.0M) | 66.4M (Iceaxe) | 1.0× |
| [10. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 1 | **49.8M** (3.7M + 46.1M) | 44.1M (SQLDataclass) | 0.9× |
| [11. Binary COPY Ingest (20k)](../docs/benchmarks/copy-ingest.md) | **2** vs 1 | **996.9M** (432.9M + 563.9M) | 1.48B (SQLDataclass) | 1.5× |
| [12. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 1 | **248.8M** (81.6M + 167.1M) | 222.9M (SQLDataclass) | 0.9× |
| [13. PG 19 ON CONFLICT DO SELECT](../docs/benchmarks/get-or-create-batch.md) | **1** vs 1 | **51.1M** (16.3M + 34.8M) | 55.1M (SQLDataclass) | 1.1× |
| [14. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **6.3M** (4.0M + 2.4M) | 5.7M (Iceaxe) | 0.9× |
| [15. Rich PG Types (1k)](../docs/benchmarks/rich-types-codec.md) | **3** vs 2 | **148.5M** (83.0M + 65.4M) | 221.8M (SQLDataclass) | 1.5× |
| [16. SKIP LOCKED Job Queue](../docs/benchmarks/work-queue-claim.md) | **1** vs 1 | **5.5M** (3.0M + 2.4M) | 3.1M (SQLDataclass) | 0.6× |
| [17. Check-In Workflow (`pgd.prepare()`)](../docs/benchmarks/workflow-checkin.md) | **2** vs 4 | **11.1M** (7.0M + 4.1M) | 6.5M (SQLDataclass) | 0.6× |
| [18. Sequential Escalation](../docs/benchmarks/workflow-escalation.md) | **6** vs 8 | **15.3M** (10.2M + 5.0M) | 9.6M (Iceaxe) | 0.6× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **1** | **3.0M** (1.0M + 2.0M) | 0.12 ms | 339 B / 56 B | 1.53 ms (IQR 0.21) |
| SQLModel | **1** | **3.4M** (1.3M + 2.1M) | 0.10 ms | 339 B / 56 B | 2.00 ms (IQR 0.11) |
| SQLAlchemy 2 | **1** | **3.5M** (1.4M + 2.1M) | 0.12 ms | 339 B / 56 B | 2.18 ms (IQR 0.44) |
| **pgdorm** | **1** | **7.2M** (4.7M + 2.4M) | 0.34 ms | 442 B / 1.1 KiB | 2.77 ms (IQR 0.65) |
| Iceaxe | **4** | **5.3M** (2.1M + 3.3M) | 0.12 ms | 479 B / 207 B | 2.60 ms (IQR 14.03) |
| Django ORM | **4** | **6.2M** (2.4M + 3.9M) | 0.05 ms | 729 B / 240 B | 2.99 ms (IQR 1.08) |
| Oxyde | **6** | **6.3M** (2.3M + 4.0M) | 0.09 ms | 545 B / 429 B | 2.73 ms (IQR 0.16) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->6.3M<!-- /dorm:benchval -->` client instr) retires more client instructions than sync Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`) or hand-assembled `AUTOCOMMIT` writable CTEs in `SQLDataclass`/`SQLAlchemy 2`/`SQLModel` (`1` RTT, `2.9M–3.7M` total instr). Using compile-once `pgd.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->4.7M<!-- /dorm:benchval -->` client instr** (`7.2M` total) while keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->1–6<!-- /dorm:benchval --> RTTs** (saving 3–5 round trips against `Iceaxe`, `Django ORM`, and `Oxyde`).

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **324.8M** (155.1M + 169.7M) | 1 | 12.09 ms | 264.4 KiB | 1 / 1 | 25.04 ms |
| SQLAlchemy 2 | **362.9M** (189.7M + 173.2M) | 1 | 11.68 ms | 264.5 KiB | 1 / 1 | 26.96 ms |
| SQLModel | **378.0M** (189.1M + 189.0M) | 1 | 11.09 ms | 264.5 KiB | 1 / 1 | 27.91 ms |
| SQLDataclass | **379.4M** (190.0M + 189.4M) | 1 | 12.48 ms | 264.5 KiB | 1 / 1 | 27.99 ms |
| Oxyde | **1.03B** (790.0M + 238.5M) | 4 | 14.46 ms | 283.8 KiB | 5 / 5 | 73.49 ms |
| Django ORM | **1.26B** (1.04B + 216.7M) | 1 | 13.61 ms | 253.2 KiB | 1 / 5 | 83.91 ms |
| Iceaxe | **2.15B** (1.75B + 402.4M) | 3 | 20.21 ms | 523.1 KiB | 1 / 1 | 154.1 ms |
<!-- /dorm:bench -->

### 3. Bulk Update (`bulk_update`)

![Bulk update CPU instructions and RTTs](../docs/assets/art/diagrams/bench-bulk-update.svg)

<!-- dorm:bench bulk_update -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLAlchemy 2 | **1** | **187.6M** (55.3M + 132.3M) | 512.0 KiB | 10.36 ms | 106.5 KiB / 28 B | 17.25 ms |
| SQLDataclass | **1** | **187.7M** (55.4M + 132.3M) | 508.1 KiB | 10.58 ms | 106.5 KiB / 28 B | 16.32 ms |
| SQLModel | **1** | **187.8M** (55.4M + 132.5M) | 513.1 KiB | 9.78 ms | 106.5 KiB / 28 B | 15.78 ms |
| **pgdorm** | **1** | **192.3M** (61.2M + 131.1M) | 720.3 KiB | 10.62 ms | 106.5 KiB / 33 B | 16.69 ms |
| Iceaxe | **3** | **899.8M** (613.9M + 285.9M) | 2.82 MiB | 26.21 ms | 207.9 KiB / 37.1 KiB | 83.53 ms |
| Oxyde | **4** | **733.5M** (249.3M + 484.3M) | 4.58 MiB | 54.22 ms | 176.7 KiB / 74 B | 83.41 ms |
| Django ORM | **6** | **5.23B** (4.75B + 475.5M) | 10.82 MiB | 43.83 ms | 520.6 KiB / 183 B | 419.8 ms |
<!-- /dorm:bench -->

### 4. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Iceaxe | **162.9M** (134.3M + 28.6M) | 1274 B | 6.08 MiB | 1 | 2.00 ms | 9.97 ms |
| **pgdorm** | **163.0M** (133.9M + 29.1M) | 389 B | 1.86 MiB | 1 | 2.06 ms | 10.09 ms |
| Oxyde | **215.0M** (183.6M + 31.3M) | 1435 B | 8.71 MiB | 2 | 2.11 ms | 13.88 ms |
| SQLDataclass | **221.4M** (193.1M + 28.3M) | 468 B | 2.39 MiB | 1 | 2.08 ms | 14.16 ms |
| Django ORM | **231.0M** (195.7M + 35.3M) | 549 B | 2.94 MiB | 1 | 2.66 ms | 15.70 ms |
| SQLAlchemy 2 | **252.4M** (223.1M + 29.3M) | 1460 B | 7.58 MiB | 1 | 2.12 ms | 18.03 ms |
| SQLModel | **298.0M** (267.9M + 30.1M) | 1698 B | 8.71 MiB | 1 | 2.06 ms | 21.10 ms |
<!-- /dorm:bench -->

### 6. Keyset Pagination (`keyset_pagination`)

![Keyset pagination CPU instructions and RTTs](../docs/assets/art/diagrams/bench-keyset-pagination.svg)

<!-- dorm:bench keyset_pagination -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Iceaxe | **10** | **34.6M** (23.2M + 11.4M) | 347.9 KiB | 0.63 ms | 870 B / 36.0 KiB | 6.24 ms |
| SQLDataclass | **10** | **34.8M** (25.0M + 9.9M) | 341.1 KiB | 0.41 ms | 842 B / 36.0 KiB | 8.07 ms |
| **pgdorm** | **10** | **36.1M** (25.4M + 10.7M) | 73.4 KiB | 0.70 ms | 872 B / 37.6 KiB | 10.15 ms |
| SQLAlchemy 2 | **10** | **39.9M** (29.9M + 9.9M) | 411.7 KiB | 0.40 ms | 842 B / 36.0 KiB | 7.70 ms |
| SQLModel | **10** | **42.5M** (33.3M + 9.2M) | 421.1 KiB | 0.37 ms | 842 B / 36.0 KiB | 7.38 ms |
| Django ORM | **10** | **51.0M** (39.1M + 12.0M) | 109.5 KiB | 0.38 ms | 4.4 KiB / 40.1 KiB | 8.92 ms |
| Oxyde | **20** | **46.3M** (27.4M + 18.9M) | 363.7 KiB | 0.66 ms | 964 B / 38.0 KiB | 8.20 ms |
<!-- /dorm:bench -->

### 12. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **1** | **222.9M** (86.1M + 136.8M) | 1.16 MiB | 9.80 ms | 129.0 KiB / 107.4 KiB | 18.27 ms |
| SQLModel | **1** | **223.7M** (86.1M + 137.5M) | 1.16 MiB | 9.33 ms | 129.0 KiB / 107.4 KiB | 17.14 ms |
| SQLAlchemy 2 | **1** | **227.9M** (86.0M + 141.9M) | 1.17 MiB | 9.65 ms | 129.0 KiB / 107.4 KiB | 17.77 ms |
| **pgdorm** | **1** | **248.8M** (81.6M + 167.1M) | 916.7 KiB | 13.12 ms | 127.5 KiB / 107.7 KiB | 21.70 ms |
| Oxyde | **6** | **556.1M** (298.1M + 258.0M) | 3.07 MiB | 20.72 ms | 187.6 KiB / 91.8 KiB | 52.53 ms |
| Iceaxe | **5** | **846.1M** (614.5M + 231.6M) | 2.56 MiB | 17.06 ms | 255.9 KiB / 130.8 KiB | 72.90 ms |
| Django ORM | **6** | **2.92B** (2.61B + 308.3M) | 8.12 MiB | 23.18 ms | 378.1 KiB / 54.7 KiB | 230.9 ms |
<!-- /dorm:bench -->

### 14. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **6.3M** (4.0M + 2.4M) | 0.11 ms | 335 B / 1.8 KiB | 1.77 ms |
| Iceaxe | **5** | **5.7M** (1.8M + 3.8M) | 0.10 ms | 239 B / 1.7 KiB | 2.93 ms |
| SQLDataclass | **5** | **7.6M** (3.8M + 3.8M) | 0.12 ms | 287 B / 1.7 KiB | 3.09 ms |
| SQLModel | **5** | **10.1M** (6.1M + 4.0M) | 0.11 ms | 287 B / 1.7 KiB | 3.72 ms |
| SQLAlchemy 2 | **5** | **10.2M** (6.0M + 4.2M) | 0.12 ms | 287 B / 1.7 KiB | 4.65 ms |
| Django ORM | **6** | **8.4M** (4.0M + 4.5M) | 0.11 ms | 858 B / 1.8 KiB | 3.67 ms |
| Oxyde | **6** | **10.4M** (2.8M + 7.5M) | 0.13 ms | 229 B / 1.8 KiB | 3.60 ms |
<!-- /dorm:bench -->

### 15. Rich PostgreSQL Types Codec (`rich_types_codec`)

![Rich PostgreSQL types codec CPU instructions](../docs/assets/art/diagrams/bench-rich-types.svg)

<!-- dorm:bench rich_types_codec -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **2** | **221.8M** (124.5M + 97.3M) | 1.20 MiB | 4.70 ms | 244.5 KiB / 61.8 KiB | 18.28 ms |
| SQLAlchemy 2 | **2** | **247.2M** (148.9M + 98.3M) | 1.86 MiB | 4.33 ms | 244.5 KiB / 61.8 KiB | 20.67 ms |
| SQLModel | **2** | **248.1M** (149.7M + 98.5M) | 1.86 MiB | 4.65 ms | 244.5 KiB / 61.8 KiB | 20.89 ms |
| Django ORM | **2** | **542.9M** (435.9M + 107.0M) | 3.13 MiB | 3.38 ms | 246.2 KiB / 56.9 KiB | 42.87 ms |
| **pgdorm** | **3** | **148.5M** (83.0M + 65.4M) | 453.6 KiB | 6.89 ms | 183.2 KiB / 41.5 KiB | 12.44 ms |
| Iceaxe | **4** | **586.5M** (479.4M + 107.1M) | 1.85 MiB | 5.25 ms | 243.6 KiB / 80.2 KiB | 45.40 ms |
| Oxyde | **6** | **386.2M** (290.7M + 95.5M) | 4.04 MiB | 3.47 ms | 185.0 KiB / 60.7 KiB | 31.18 ms |
<!-- /dorm:bench -->

### 10. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **44.1M** (1.3M + 42.8M) | 624.1 KiB | **1** | 2.86 ms | 4.13 ms |
| SQLModel | **44.5M** (1.7M + 42.9M) | 789.2 KiB | **1** | 2.90 ms | 4.16 ms |
| SQLAlchemy 2 | **44.5M** (1.6M + 42.9M) | 661.2 KiB | **1** | 2.87 ms | 4.03 ms |
| **pgdorm** | **49.8M** (3.7M + 46.1M) | 270.8 KiB | **1** | 3.07 ms | 4.29 ms |
| Iceaxe | **78.8M** (65.3M + 13.4M) | 2.58 MiB | **2** | 0.85 ms | 5.82 ms |
| Django ORM | **95.8M** (9.1M + 86.8M) | 543.0 KiB | **1** | 5.86 ms | 8.11 ms |
| Oxyde | **110.7M** (93.1M + 17.6M) | 3.32 MiB | **4** | 0.79 ms | 7.76 ms |
<!-- /dorm:bench -->

### 7. Deep 7-Table Stay Graph (`deep_join_graph`)

![Deep 7-table stay graph CPU instructions and RTTs](../docs/assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Iceaxe | **71.3M** (51.4M + 19.9M) | 6.5 KiB | 3 | 3 | 1.46 ms | 7.24 ms |
| SQLDataclass | **76.8M** (57.7M + 19.1M) | 2.9 KiB | 3 | 3 | 1.15 ms | 7.74 ms |
| **pgdorm** | **79.5M** (60.3M + 19.2M) | 2.9 KiB | 2 | 3 | 1.19 ms | 6.80 ms |
| Oxyde | **86.8M** (65.4M + 21.4M) | 7.7 KiB | 10 | 6 | 0.92 ms | 8.37 ms |
| SQLAlchemy 2 | **129.4M** (99.7M + 29.8M) | 13.2 KiB | 3 | 5 | 1.64 ms | 13.15 ms |
| Django ORM | **146.4M** (120.4M + 26.0M) | 6.8 KiB | 3 | 6 | 1.02 ms | 12.25 ms |
| SQLModel | **151.5M** (121.5M + 30.0M) | 15.2 KiB | 3 | 5 | 1.52 ms | 13.98 ms |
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
