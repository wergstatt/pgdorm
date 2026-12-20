# Where `pgdorm` Does Not Win (Honest Trade-Offs)

[← All benchmarks](index.md) · **Related field note:** [Field Note 1 · Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)

Single-database specialization and zero-state purity are real engineering choices — not magic free lunches. Every trade-off below is measured directly in this benchmark suite on live PostgreSQL 18+.

## 1. Repeated-PK lookups inside one transaction ([Workload 11 · Identity Map Reads](identity-map-read.md))

![Repeated-PK service lookups total CPU instructions chart](../assets/art/diagrams/bench-identity-map.svg)

When multiple layered service helpers inside one request transaction call `get_by_pk()` for the same rows, ORMs with a session-scoped **Identity Map** (SQLAlchemy 2 and SQLModel) hit PostgreSQL once per entity and serve repeat lookups from RAM in **0 RTTs** — beating stateless `pgdorm` by **~2.6× on CPU instructions and ~2.7× on wire RTTs**.

- **Why `pgdorm` makes this trade-off:** No hidden session cache means zero stale-object bugs, zero implicit flushes, and predictable `__slots__` memory in long-running workers.
- **Idiomatic `pgdorm` remedy:** Load the needed rows once at the handler boundary (`in_any(ids)` in **1 RTT**) and pass the slotted objects explicitly.

## 2. Un-prepared ad-hoc single-row queries on 0 ms localhost ([Workload 10 · Point Lookups](point-lookup.md), [Workload 1 · Multi-Stmt Tx](pipeline-tx.md))

![Single-row ad-hoc point lookups total CPU instructions chart](../assets/art/diagrams/bench-point-lookup.svg)

When building fresh ad-hoc queries for tiny 1–4 row operations on a 0 ms localhost link, compiling a fresh Python AST across PyO3 into Rust IR + SQL + ShapeHash plus async Tokio scheduling adds measurable overhead compared to thin synchronous drivers:

- On [Workload 10 · Point Lookups](point-lookup.md), Django ORM over synchronous `psycopg` edges out `pgdorm` on 0 ms localhost wall time; pre-compiling once with `pg.prepare()` drops `pgdorm`'s client CPU from `590k` to `365k` instructions.
- On [Workload 1 · Multi-Stmt Tx](pipeline-tx.md), ad-hoc `pgdorm` retires slightly more client instructions (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->2.8M<!-- /dorm:benchval -->`) than Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`), while `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->994k<!-- /dorm:benchval -->`** in **`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `<!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval -->` RTTs.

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
