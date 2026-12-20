# Where `pgdorm` Does Not Win (Honest Trade-Offs)

[← All benchmarks](index.md) · **Related field note:** [Field Note 1 · Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)

Single-database specialization and zero-state purity are real engineering choices — not magic free lunches. Every trade-off below is measured directly in this PostgreSQL 19 benchmark suite alongside the 8 of 13 localhost wins (and 12 of 13 one-zone wins) over native Rust `SeaORM` and the Python peers.

## 1. Repeated-PK lookups inside one transaction ([Workload 11 · Identity Map Reads](identity-map-read.md))

![Repeated-PK service lookups total CPU instructions chart](../assets/art/diagrams/bench-identity-map.svg)

When multiple layered service helpers inside one request transaction call `get_by_pk()` for the same rows, ORMs with a session-scoped **Identity Map** (SQLAlchemy 2 and SQLModel) hit PostgreSQL once per entity and serve repeat lookups from RAM in **0 RTTs** — beating stateless `pgdorm` by **~2.6× on CPU instructions and ~2.7× on wire RTTs**.

- **Why `pgdorm` makes this trade-off:** No hidden session cache means zero stale-object bugs, zero implicit flushes, and predictable `__slots__` memory in long-running workers.
- **Idiomatic `pgdorm` remedy:** Load the needed rows once at the handler boundary (`in_any(ids)` in **1 RTT**) and pass the slotted objects explicitly.

## 2. Un-prepared ad-hoc single-row queries on 0 ms localhost ([Workload 10 · Point Lookups](point-lookup.md), [Workload 1 · Multi-Stmt Tx](pipeline-tx.md))

![Single-row ad-hoc point lookups total CPU instructions chart](../assets/art/diagrams/bench-point-lookup.svg)

When building fresh ad-hoc queries for tiny 1–4 row operations on a 0 ms localhost link, compiling a fresh Python AST across PyO3 into Rust IR + SQL + ShapeHash plus async Tokio scheduling adds measurable overhead compared to native compiled Rust or thin synchronous drivers:

- On [Workload 10 · Point Lookups](point-lookup.md), native compiled **`SeaORM (Rust)`** (`<!-- dorm:benchval point_lookup.seaorm.wall_ms -->0.68 ms<!-- /dorm:benchval -->`, `<!-- dorm:benchval point_lookup.seaorm.instr -->319k<!-- /dorm:benchval -->` client instr) edges out ad-hoc `pgdorm` (`<!-- dorm:benchval point_lookup.pgdorm.wall_ms -->0.74 ms<!-- /dorm:benchval -->`, `<!-- dorm:benchval point_lookup.pgdorm.instr -->669k<!-- /dorm:benchval -->` client instr) on 0 ms localhost wall time, while `pgdorm` still beats Django ORM (`<!-- dorm:benchval point_lookup.django.wall_ms -->0.83 ms<!-- /dorm:benchval -->`) and SQLAlchemy 2 / SQLModel (`<!-- dorm:benchval point_lookup.sqlalchemy.wall_ms -->1.59 ms<!-- /dorm:benchval -->`–`<!-- dorm:benchval point_lookup.sqlmodel.wall_ms -->1.72 ms<!-- /dorm:benchval -->`). Pre-compiling once with `pg.prepare()` cuts `pgdorm`'s client CPU nearly in half (`<!-- dorm:benchval point_lookup.pgdorm.instr -->669k<!-- /dorm:benchval -->` → `<!-- dorm:benchval point_lookup.prepared_variant.pgdorm.instr -->365k<!-- /dorm:benchval -->` instructions) while holding **`<!-- dorm:benchval point_lookup.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `SeaORM`'s `<!-- dorm:benchval point_lookup.seaorm.rtts -->3<!-- /dorm:benchval -->` RTTs — flipping `pgdorm` to #1 at `1 ms/RTT`.
- On [Workload 1 · Multi-Stmt Tx](pipeline-tx.md), ad-hoc `pgdorm` retires slightly more client instructions (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->2.8M<!-- /dorm:benchval -->`) than Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`) and `SeaORM (Rust)` (`<!-- dorm:benchval pipeline_tx.seaorm.instr -->682k<!-- /dorm:benchval -->`), while `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->994k<!-- /dorm:benchval -->`** in **`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `<!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval -->` RTTs (beating `SeaORM` on both total Client + PG instructions and wall time: `<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.wall_ms -->1.30 ms<!-- /dorm:benchval -->` vs `<!-- dorm:benchval pipeline_tx.seaorm.wall_ms -->1.41 ms<!-- /dorm:benchval -->`).
- **Loopback CPU crossover vs native compiled Rust (`SeaORM`):** Even though Python + Rust-core `pgdorm` beats native compiled `SeaORM (Rust)` on raw `0 ms` localhost wall time in **8 of 13 workloads** (and uses fewer RTTs in all 13), a pure-Rust binary with zero Python interpreter or PyO3 crossing still wins **5 of 13** workloads on `0 ms` loopback: [Point Lookups](point-lookup.md) (`<!-- dorm:benchval point_lookup.seaorm.wall_ms -->0.68 ms<!-- /dorm:benchval -->` vs `<!-- dorm:benchval point_lookup.pgdorm.wall_ms -->0.74 ms<!-- /dorm:benchval -->`), [Parent + Children Graph Load](split-load.md) (`<!-- dorm:benchval split_load.seaorm.wall_ms -->3.02 ms<!-- /dorm:benchval -->` vs `<!-- dorm:benchval split_load.pgdorm.wall_ms -->5.53 ms<!-- /dorm:benchval -->`), [Nested JSON API](nested-json-api.md) (`<!-- dorm:benchval nested_json_api.seaorm.wall_ms -->3.32 ms<!-- /dorm:benchval -->` vs `<!-- dorm:benchval nested_json_api.pgdorm.wall_ms -->6.47 ms<!-- /dorm:benchval -->`), [Sequential Chain Escalation](workflow-escalation.md) (`<!-- dorm:benchval workflow_escalation.seaorm.wall_ms -->3.12 ms<!-- /dorm:benchval -->` vs `<!-- dorm:benchval workflow_escalation.pgdorm.wall_ms -->3.60 ms<!-- /dorm:benchval -->`), and [Identity Map Reads](identity-map-read.md) (`<!-- dorm:benchval identity_map_read.seaorm.wall_ms -->19.93 ms<!-- /dorm:benchval -->` vs `<!-- dorm:benchval identity_map_read.pgdorm.wall_ms -->29.53 ms<!-- /dorm:benchval -->`). Once PostgreSQL sits on a real network (`1 ms/RTT` one-zone or `10 ms/RTT` remote), `pgdorm`'s `1–2` RTT pipelining overtakes `SeaORM` on the first four — finishing **#1 overall in 12 of 13 workloads**.

## 3. Server-side JSONB offloading ([Workload 8 · Nested JSON API](nested-json-api.md))

Using `Select.include()` or `LATERAL jsonb_agg` + `pool.json()` cuts Python client CPU dramatically and drops nested payloads to **1 RTT**, while shifting nested aggregation work into PostgreSQL (`Server ms` can rise on heavy JSONB lateral loads). On CPU-bound PostgreSQL primaries with abundant stateless web workers, a 2-query pipelined fetch + client serialization can leave more headroom on the database server.

## 4. SQL shape parity when peers opt into `ANY` ([Workload 2 · Bulk Insert](bulk-insert.md))

Several peers already achieve `1` insert SQL shape across varied batch sizes via driver-level pipelined `executemany`. On `IN` lookups, peers default to variable-length `IN ($1, ..., $N)` (`5` shapes in the default audit), though PostgreSQL squashes `IN` lists inside `pg_stat_statements` and SQLAlchemy users can explicitly opt into `any_()`. `pgdorm` enforces `UNNEST` and `= ANY($1)` unconditionally at compile time.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 11 · Identity Map Reads](identity-map-read.md) | [Package & Wheel Footprint →](package-footprint.md) |
<!-- /dorm:nav -->
