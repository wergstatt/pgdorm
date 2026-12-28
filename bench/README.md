# `bench/` — Opinionated PostgreSQL ORM Benchmarks

> **Full disclosure:** This is an **openly opinionated benchmark** built to show what specializing exclusively for **PostgreSQL 18+ + pure Python 3.14+/3.15+** can achieve. It is **not** meant to blame general-purpose ORMs like SQLAlchemy, SQLModel, or Django — they solve a much broader cross-database problem. Our goal is simply to measure what single-database specialization buys in wire round trips, hardware CPU instructions, memory footprint, and SQL plan hygiene — and to be equally honest wherever `pgdorm` does *not* come out ahead.

For the full illustrated write-up (including day/night interactive charts and technical deep dives), see **[Benchmarks in The Elephant Dormitory](../docs/benchmarks/index.md)**.

## Methodology

- **Isolated subprocess per ORM ([`worker.py`](./worker.py)):** Each of the 7 Python ORMs runs in a clean isolated Python subprocess so physical memory (`ri_phys_footprint`), CPU counters, and global ORM registries (`django.setup`) never cross-contaminate.
- **Deterministic metrics first ([`metrics.py`](./metrics.py), [`proxy.py`](./proxy.py)):**
  - **Wire RTTs & bytes:** Measured objectively on the PostgreSQL v3 TCP stream via a local thread-hosted proxy counting true network turnarounds (client→server burst starting after server bytes have arrived, post-startup). No artificial sleep delays — `RTTs × your DB ping` gives the network floor delta (note that on tiny localhost transactions client CPU can outweigh 1–2 RTTs).
  - **Hardware CPU instructions & cycles:** Read unprivileged on macOS via `proc_pid_rusage(RUSAGE_INFO_V6)` (captures both Python bytecode and Rust/C extensions; low-single-digit IQR jitter, ~1–2% on bulk workloads and up to <!-- dorm:benchval meta.pipeline_iqr_max_pct -->4.1%<!-- /dorm:benchval --> on the 4-row checkout). Falls back to `time.process_time_ns()` on Linux.
  - **Server execution time (`Server ms`):** Measured via `pg_stat_statements.total_exec_time` (`WHERE toplevel`) delta per iteration outside the client CPU/wall-time bracket.
  - **Memory in a separate pass:** `tracemalloc` slows Python allocations ~3×, so retained Python heap (`Heap/row`) and peak Python heap (`Peak Py`) are always measured in a dedicated pass outside timing/CPU runs. (`tracemalloc` covers Python heap only; native Rust/C buffers live outside it.)
  - **SQL shape count:** Distinct `Parse`/`Query` SQL shapes observed on the wire across 5 batch sizes and 5 `IN` / `= ANY($1)` list lengths.
- **Idiomatic peer paths:** Every peer ORM uses its own idiomatic ORM query builder (using minimal `set_config` calls only where an ORM lacks a typed RLS helper, and library-safe batch chunking where required) and passes identical correctness assertions on every iteration.

## Environment & Versions

<!-- dorm:bench meta -->
- **Machine:** Apple M1 Pro (8 cores · 32 GiB RAM) · Darwin 25.6.0 (arm64)
- **Runtime:** Python `3.15.2` · PostgreSQL `19.0` · Hardware counters: macOS `proc_pid_rusage` (`ri_instructions` / `ri_cycles` / `ri_phys_footprint`) (client + PostgreSQL server)
- **Scale (`full`):** 5,000 OLTP/bulk · 2,000 bulk update · 20,000 COPY · 200×10 nested JSON · 10×50 keyset · 1,000u+1,000i merge · 500 DO SELECT · 1,000 rich types · 1,000 DISTINCT ON sites · warmup=2, repeats=7 (medians)
- **Libraries:** **pgdorm** `0.133.0` (psycopg[binary] (libpq)) · **SQLDataclass** `0.4.3` (asyncpg) · **Oxyde** `0.9.0` (oxyde-core (sqlx)) · **Iceaxe** `0.18.0` (asyncpg + Cython) · **SQLAlchemy 2** `2.1.10` (asyncpg) · **SQLModel** `0.0.50` (asyncpg) · **Django ORM** `6.1.4` (psycopg3)
- **Snapshot:** `2026-12-28T06:52:40+00:00` · rev `muuvpszmunzp/64d84b4bc1df`
<!-- /dorm:bench -->

## Executive Summary

<!-- dorm:bench summary -->
| Scenario | RTTs (`pgdorm` vs Best Peer) | `pgdorm` Instr (Client + PG) | Best Peer Instr | CPU Ratio |
| :--- | ---: | ---: | ---: | ---: |
| [1. Multi-Stmt Tx (`pgd.prepare()`)](../docs/benchmarks/pipeline-tx.md) | **1** vs 4 | **6.7M** (4.8M + 2.0M) | 5.3M (Iceaxe) | 0.8× |
| [2. Bulk Insert (5k)](../docs/benchmarks/bulk-insert.md) | **1** vs 3 | **543.6M** (356.8M + 186.9M) | 635.4M (SQLDataclass) | 1.2× |
| [3. Bulk Update (2k)](../docs/benchmarks/bulk-update.md) | **1** vs 3 | **279.9M** (148.5M + 131.4M) | 385.3M (SQLDataclass) | 1.4× |
| [4. OLTP Read (5k)](../docs/benchmarks/bulk-read-oltp.md) | **1** vs 1 | **188.0M** (158.5M + 29.5M) | 163.8M (Iceaxe) | 0.9× |
| [5. Point Lookup (`pgd.prepare()`)](../docs/benchmarks/point-lookup.md) | **1** vs 1 | **2.2M** (1.3M + 868k) | 1.2M (Iceaxe) | 0.6× |
| [6. Keyset Pagination (`pgd.prepare()`)](../docs/benchmarks/keyset-pagination.md) | **10** vs 10 | **37.7M** (27.9M + 9.8M) | 35.4M (Iceaxe) | 0.9× |
| [7. Deep 7-Table Stay Graph](../docs/benchmarks/deep-join-graph.md) | **2** vs 3 | **88.0M** (69.0M + 19.0M) | 71.3M (Iceaxe) | 0.8× |
| [8. M:N Pydantic DTO (6 tables)](../docs/benchmarks/nested-m2m-api.md) | **1** vs 3 | **78.0M** (47.4M + 30.5M) | 63.4M (Iceaxe) | 0.8× |
| [9. Latest per Group (DISTINCT ON)](../docs/benchmarks/distinct-on-latest.md) | **1** vs 1 | **73.3M** (30.3M + 43.0M) | 66.1M (Iceaxe) | 0.9× |
| [10. Nested JSON API (200+2k)](../docs/benchmarks/nested-json-api.md) | **1** vs 2 | **49.5M** (3.5M + 46.0M) | 80.3M (Iceaxe) | 1.6× |
| [11. Binary COPY Ingest (20k)](../docs/benchmarks/copy-ingest.md) | **2** vs 3 | **1.15B** (585.7M + 561.6M) | 2.51B (SQLDataclass) | 2.2× |
| [12. Nightly Merge (2k)](../docs/benchmarks/staging-merge.md) | **1** vs 5 | **260.0M** (92.6M + 167.4M) | 461.1M (SQLDataclass) | 1.8× |
| [13. PG 19 ON CONFLICT DO SELECT](../docs/benchmarks/get-or-create-batch.md) | **1** vs 4 | **53.9M** (18.9M + 35.0M) | 74.0M (Oxyde) | 1.4× |
| [14. Multi-Tenant RLS](../docs/benchmarks/rls-tenant-query.md) | **1** vs 5 | **6.3M** (4.1M + 2.2M) | 5.5M (Iceaxe) | 0.9× |
| [15. Rich PG Types (1k)](../docs/benchmarks/rich-types-codec.md) | **3** vs 4 | **230.0M** (164.0M + 65.9M) | 235.0M (SQLDataclass) | 1.0× |
| [16. SKIP LOCKED Job Queue](../docs/benchmarks/work-queue-claim.md) | **1** vs 4 | **6.1M** (3.0M + 3.1M) | 5.5M (Iceaxe) | 0.9× |
| [17. Check-In Workflow (`pgd.prepare()`)](../docs/benchmarks/workflow-checkin.md) | **2** vs 9 | **11.2M** (7.0M + 4.1M) | 11.7M (SQLDataclass) | 1.0× |
| [18. Sequential Escalation](../docs/benchmarks/workflow-escalation.md) | **6** vs 8 | **15.2M** (10.2M + 5.0M) | 10.4M (Iceaxe) | 0.7× |
<!-- /dorm:bench -->

## Detailed Results

### 1. Multi-Statement Transaction (`pipeline_tx`)

![Multi-statement transaction wire RTTs](../docs/assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **6.7M** (4.8M + 2.0M) | 0.32 ms | 442 B / 1.1 KiB | 2.68 ms (IQR 0.94) |
| Iceaxe | **4** | **5.3M** (2.1M + 3.3M) | 0.11 ms | 479 B / 207 B | 2.56 ms (IQR 0.42) |
| SQLDataclass | **4** | **5.4M** (2.2M + 3.2M) | 0.12 ms | 483 B / 150 B | 2.98 ms (IQR 0.79) |
| Django ORM | **4** | **6.1M** (2.4M + 3.7M) | 0.06 ms | 589 B / 220 B | 2.92 ms (IQR 0.29) |
| SQLAlchemy 2 | **4** | **7.3M** (3.8M + 3.4M) | 0.11 ms | 395 B / 201 B | 3.24 ms (IQR 0.37) |
| SQLModel | **4** | **8.0M** (4.4M + 3.6M) | 0.12 ms | 395 B / 201 B | 3.51 ms (IQR 0.37) |
| Oxyde | **6** | **6.2M** (2.3M + 3.9M) | 0.08 ms | 545 B / 429 B | 2.51 ms (IQR 0.26) |
<!-- /dorm:bench -->

*Honest note:* Compiling four fresh ad-hoc ASTs per call on 0 ms localhost, `pgdorm` (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->6.3M<!-- /dorm:benchval -->` instr) retires more client instructions than Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`). Using compile-once `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->4.8M<!-- /dorm:benchval -->` instr** — beating every peer on total CPU **and** keeping **<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT vs <!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval --> RTTs**.

### 2. Bulk Insert & Plan Hygiene (`bulk_insert`)

![Bulk insert CPU instructions and SQL shapes](../docs/assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **543.6M** (356.8M + 186.9M) | 1 | 13.01 ms | 267.7 KiB | 1 / 1 | 39.63 ms |
| SQLDataclass | **635.4M** (277.9M + 357.5M) | 3 | 16.24 ms | 528.0 KiB | 1 / 5 | 47.26 ms |
| SQLAlchemy 2 | **751.8M** (396.8M + 355.1M) | 3 | 16.48 ms | 528.0 KiB | 1 / 5 | 55.81 ms |
| SQLModel | **756.6M** (396.5M + 360.0M) | 3 | 15.93 ms | 528.0 KiB | 1 / 5 | 54.29 ms |
| Oxyde | **1.02B** (790.8M + 233.4M) | 4 | 14.06 ms | 283.8 KiB | 5 / 5 | 74.07 ms |
| Django ORM | **1.26B** (1.05B + 209.4M) | 3 | 13.07 ms | 253.2 KiB | 5 / 5 | 85.23 ms |
| Iceaxe | **2.16B** (1.75B + 405.3M) | 3 | 17.45 ms | 523.1 KiB | 1 / 1 | 147.3 ms |
<!-- /dorm:bench -->

### 3. Bulk Update (`bulk_update`)

![Bulk update CPU instructions and RTTs](../docs/assets/art/diagrams/bench-bulk-update.svg)

<!-- dorm:bench bulk_update -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **279.9M** (148.5M + 131.4M) | 875.7 KiB | 11.12 ms | 68.0 KiB / 33 B | 21.72 ms |
| SQLDataclass | **3** | **385.3M** (105.8M + 279.5M) | 1.19 MiB | 24.18 ms | 207.9 KiB / 37.1 KiB | 47.92 ms |
| SQLAlchemy 2 | **3** | **444.7M** (164.4M + 280.3M) | 2.80 MiB | 23.51 ms | 207.9 KiB / 37.1 KiB | 51.15 ms |
| SQLModel | **3** | **447.2M** (163.8M + 283.4M) | 2.80 MiB | 23.91 ms | 207.9 KiB / 37.1 KiB | 51.70 ms |
| Oxyde | **4** | **868.2M** (248.1M + 620.2M) | 4.58 MiB | 62.76 ms | 176.7 KiB / 74 B | 96.71 ms |
| Iceaxe | **4** | **918.8M** (625.6M + 293.3M) | 3.01 MiB | 25.59 ms | 208.0 KiB / 184.5 KiB | 83.50 ms |
| Django ORM | **6** | **5.16B** (4.74B + 416.9M) | 10.66 MiB | 41.10 ms | 341.4 KiB / 123 B | 417.2 ms |
<!-- /dorm:bench -->

### 4. Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

![Bulk OLTP read CPU instructions and retained memory](../docs/assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Iceaxe | **163.8M** (134.8M + 29.0M) | 1275 B | 6.08 MiB | 1 | 1.90 ms | 9.90 ms |
| **pgdorm** | **188.0M** (158.5M + 29.5M) | 389 B | 1.86 MiB | 1 | 2.05 ms | 11.66 ms |
| Oxyde | **212.1M** (182.7M + 29.4M) | 1435 B | 8.71 MiB | 2 | 2.07 ms | 13.68 ms |
| Django ORM | **230.6M** (194.9M + 35.7M) | 549 B | 2.94 MiB | 1 | 2.68 ms | 15.35 ms |
| SQLAlchemy 2 | **261.6M** (231.0M + 30.6M) | 1880 B | 9.83 MiB | 3 | 2.05 ms | 19.05 ms |
| SQLModel | **309.4M** (278.8M + 30.6M) | 2133 B | 10.98 MiB | 3 | 2.00 ms | 23.21 ms |
| SQLDataclass | **360.1M** (330.5M + 29.6M) | 456 B | 2.54 MiB | 3 | 2.00 ms | 26.45 ms |
<!-- /dorm:bench -->

### 6. Keyset Pagination (`keyset_pagination`)

![Keyset pagination CPU instructions and RTTs](../docs/assets/art/diagrams/bench-keyset-pagination.svg)

<!-- dorm:bench keyset_pagination -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Iceaxe | **10** | **35.4M** (23.2M + 12.2M) | 347.6 KiB | 0.60 ms | 870 B / 36.0 KiB | 5.73 ms |
| **pgdorm** | **10** | **37.7M** (27.9M + 9.8M) | 72.9 KiB | 0.84 ms | 872 B / 37.6 KiB | 10.31 ms |
| Django ORM | **10** | **55.0M** (39.2M + 15.8M) | 110.4 KiB | 0.63 ms | 4.3 KiB / 40.0 KiB | 9.29 ms |
| SQLAlchemy 2 | **12** | **47.5M** (36.5M + 11.0M) | 437.7 KiB | 0.36 ms | 833 B / 36.0 KiB | 8.75 ms |
| SQLModel | **12** | **52.7M** (41.7M + 11.0M) | 449.7 KiB | 0.36 ms | 833 B / 36.0 KiB | 9.64 ms |
| SQLDataclass | **12** | **54.9M** (44.0M + 10.8M) | 340.7 KiB | 0.37 ms | 833 B / 36.0 KiB | 8.82 ms |
| Oxyde | **20** | **46.9M** (27.2M + 19.6M) | 363.8 KiB | 0.47 ms | 964 B / 38.0 KiB | 7.62 ms |
<!-- /dorm:bench -->

### 12. Nightly Feed Merge (`staging_merge`)

![Nightly feed merge CPU instructions and RTTs](../docs/assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **260.0M** (92.6M + 167.4M) | 917.5 KiB | 13.72 ms | 105.7 KiB / 107.7 KiB | 22.62 ms |
| SQLDataclass | **5** | **461.1M** (234.4M + 226.7M) | 1.66 MiB | 16.31 ms | 259.7 KiB / 112.3 KiB | 46.74 ms |
| SQLAlchemy 2 | **5** | **534.2M** (304.7M + 229.5M) | 3.94 MiB | 15.75 ms | 259.7 KiB / 112.3 KiB | 52.01 ms |
| SQLModel | **5** | **545.5M** (316.9M + 228.5M) | 4.15 MiB | 15.55 ms | 259.7 KiB / 112.3 KiB | 52.13 ms |
| Oxyde | **6** | **546.1M** (297.5M + 248.6M) | 3.07 MiB | 19.68 ms | 187.6 KiB / 91.8 KiB | 50.91 ms |
| Iceaxe | **5** | **846.8M** (614.4M + 232.5M) | 2.56 MiB | 16.37 ms | 255.9 KiB / 130.8 KiB | 72.35 ms |
| Django ORM | **6** | **2.88B** (2.60B + 278.5M) | 7.91 MiB | 22.69 ms | 262.0 KiB / 82.0 KiB | 226.9 ms |
<!-- /dorm:bench -->

### 14. Multi-Tenant RLS Request (`rls_tenant_query`)

![Multi-tenant RLS request wire RTTs](../docs/assets/art/diagrams/bench-rls-tenant.svg)

<!-- dorm:bench rls_tenant_query -->
| ORM | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **6.3M** (4.1M + 2.2M) | 0.12 ms | 335 B / 1.8 KiB | 1.75 ms |
| Iceaxe | **5** | **5.5M** (1.8M + 3.6M) | 0.10 ms | 239 B / 1.7 KiB | 2.78 ms |
| SQLDataclass | **5** | **8.2M** (4.4M + 3.8M) | 0.11 ms | 287 B / 1.7 KiB | 3.33 ms |
| SQLModel | **5** | **10.2M** (6.1M + 4.0M) | 0.11 ms | 287 B / 1.7 KiB | 3.99 ms |
| SQLAlchemy 2 | **5** | **10.2M** (6.2M + 4.0M) | 0.11 ms | 287 B / 1.7 KiB | 3.89 ms |
| Oxyde | **6** | **6.8M** (2.8M + 3.9M) | 0.13 ms | 229 B / 1.8 KiB | 2.92 ms |
| Django ORM | **6** | **9.0M** (4.0M + 5.0M) | 0.13 ms | 686 B / 1.8 KiB | 4.02 ms |
<!-- /dorm:bench -->

### 15. Rich PostgreSQL Types Codec (`rich_types_codec`)

![Rich PostgreSQL types codec CPU instructions](../docs/assets/art/diagrams/bench-rich-types.svg)

<!-- dorm:bench rich_types_codec -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **3** | **230.0M** (164.0M + 65.9M) | 877.3 KiB | 9.61 ms | 192.0 KiB / 41.5 KiB | 16.69 ms |
| Django ORM | **4** | **576.4M** (467.1M + 109.3M) | 2.87 MiB | 3.49 ms | 223.8 KiB / 56.9 KiB | 46.36 ms |
| Iceaxe | **4** | **592.8M** (484.1M + 108.6M) | 1.88 MiB | 4.80 ms | 243.6 KiB / 80.2 KiB | 44.92 ms |
| SQLDataclass | **6** | **235.0M** (136.5M + 98.5M) | 1.20 MiB | 4.67 ms | 244.6 KiB / 61.9 KiB | 21.51 ms |
| SQLAlchemy 2 | **6** | **253.1M** (154.0M + 99.1M) | 1.85 MiB | 4.24 ms | 244.6 KiB / 61.9 KiB | 22.97 ms |
| SQLModel | **6** | **254.8M** (156.2M + 98.5M) | 1.85 MiB | 4.19 ms | 244.6 KiB / 61.9 KiB | 22.83 ms |
| Oxyde | **6** | **369.9M** (280.3M + 89.6M) | 2.82 MiB | 4.07 ms | 185.0 KiB / 60.7 KiB | 30.10 ms |
<!-- /dorm:bench -->

### 10. Nested Parent + Children JSON API (`nested_json_api`)

![Nested parent and children JSON API CPU instructions](../docs/assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **49.5M** (3.5M + 46.0M) | 270.5 KiB | **1** | 3.08 ms | 4.37 ms |
| Iceaxe | **80.3M** (67.1M + 13.2M) | 2.80 MiB | **2** | 0.79 ms | 6.10 ms |
| Oxyde | **109.7M** (95.2M + 14.4M) | 3.32 MiB | **4** | 0.80 ms | 7.85 ms |
| SQLAlchemy 2 | **150.2M** (135.6M + 14.6M) | 4.42 MiB | **4** | 0.76 ms | 13.17 ms |
| SQLModel | **171.5M** (157.2M + 14.3M) | 4.92 MiB | **4** | 0.70 ms | 14.76 ms |
| SQLDataclass | **198.1M** (183.2M + 14.9M) | 2.12 MiB | **4** | 1.70 ms | 17.08 ms |
| Django ORM | **209.6M** (194.0M + 15.6M) | 3.09 MiB | **2** | 0.76 ms | 15.04 ms |
<!-- /dorm:bench -->

### 7. Deep 7-Table Stay Graph (`deep_join_graph`)

![Deep 7-table stay graph CPU instructions and RTTs](../docs/assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Iceaxe | **71.3M** (51.4M + 19.8M) | 6.4 KiB | 3 | 3 | 1.21 ms | 6.38 ms |
| Oxyde | **87.1M** (65.9M + 21.2M) | 7.7 KiB | 14 | 6 | 0.78 ms | 9.25 ms |
| **pgdorm** | **88.0M** (69.0M + 19.0M) | 2.9 KiB | 2 | 3 | 1.11 ms | 7.54 ms |
| SQLDataclass | **126.9M** (105.5M + 21.5M) | 2.9 KiB | 5 | 6 | 1.11 ms | 11.47 ms |
| SQLAlchemy 2 | **140.4M** (110.2M + 30.2M) | 17.2 KiB | 5 | 6 | 1.46 ms | 14.35 ms |
| Django ORM | **144.9M** (120.3M + 24.6M) | 6.8 KiB | 3 | 6 | 1.26 ms | 12.28 ms |
| SQLModel | **158.5M** (128.0M + 30.5M) | 19.3 KiB | 5 | 6 | 1.56 ms | 15.78 ms |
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
