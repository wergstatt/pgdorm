# Where `pgdorm` Does Not Win (Honest Trade-Offs)

[← All benchmarks](index.md) · **Related field note:** [Field Note 1 · Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)

Single-database specialization and zero-state purity are real engineering choices — not magic free lunches. Every trade-off below is measured directly in this benchmark suite on live PostgreSQL 18+.

## 1. Repeated-PK lookups inside one transaction ([Workload 13 · Identity Map Reads](identity-map-read.md))

![Repeated-PK service lookups total CPU instructions chart](../assets/art/diagrams/bench-identity-map.svg)

When multiple layered service helpers inside one request transaction call `get_by_pk()` for the same rows, ORMs with a session-scoped **Identity Map** (SQLAlchemy 2 and SQLModel) hit PostgreSQL once per entity and serve repeat lookups from RAM in **0 RTTs** — beating stateless `pgdorm` by **~2.6× on CPU instructions and ~2.7× on wire RTTs**.

- **Why `pgdorm` makes this trade-off:** No hidden session cache means zero stale-object bugs, zero implicit flushes, and predictable `__slots__` memory in long-running workers.
- **Idiomatic `pgdorm` remedy:** Load the needed rows once at the handler boundary (`in_any(ids)` in **1 RTT**) and pass the slotted objects explicitly.

## 2. Un-prepared ad-hoc single-row queries on 0 ms localhost ([Workload 12 · Point Lookups](point-lookup.md), [Workload 1 · Multi-Stmt Tx](pipeline-tx.md))

![Single-row ad-hoc point lookups total CPU instructions chart](../assets/art/diagrams/bench-point-lookup.svg)

When building fresh ad-hoc queries for tiny 1–4 row operations on a 0 ms localhost link, compiling a fresh Python AST across PyO3 into Rust IR + SQL + ShapeHash costs more client CPU than ultra-lightweight single-table ORMs:

- On [Workload 12 · Point Lookups](point-lookup.md), lightweight peers match or beat un-prepared `pgdorm` on client CPU; pre-compiling once with `pg.prepare()` cuts `pgdorm`'s CPU roughly in half.
- On [Workload 1 · Multi-Stmt Tx](pipeline-tx.md), ad-hoc `pgdorm` retires slightly more client instructions (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->4.3M<!-- /dorm:benchval -->`) than Tortoise (`<!-- dorm:benchval pipeline_tx.tortoise.instr -->1.7M<!-- /dorm:benchval -->`) and Peewee (`<!-- dorm:benchval pipeline_tx.peewee.instr -->1.9M<!-- /dorm:benchval -->`), while `pg.prepare()` drops `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->2.7M<!-- /dorm:benchval -->`** in **`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `<!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–5<!-- /dorm:benchval -->` RTTs.

## 3. Server-side JSONB offloading ([Workload 9 · Nested JSON API](nested-json-api.md))

Using `pg.lateral_jsonb()` + `pool.json()` cuts Python client CPU dramatically and drops nested payloads to **1 RTT**, but shifts JSONB aggregation work onto the PostgreSQL server (`Server ms` rises, so combined Client + PG total instructions can be close to lightweight peers that hydrate in Python). On CPU-bound PostgreSQL primaries with abundant stateless web workers, a 2-RTT `split_load()` + client serialization can leave more headroom on the database server.

## 4. Native Rust memory outside Python `tracemalloc` ([Workload 6 · PG ↔ Polars](arrow-polars.md), [Workload 10 · Reverse ETL](reverse-etl-duckdb.md))

- `pgdorm`'s tiny Python peak heap (`<!-- dorm:benchval arrow_polars.export.pgdorm.peak_py -->538.0 KiB<!-- /dorm:benchval -->` export / `<!-- dorm:benchval arrow_polars.ingest.pgdorm.peak_py -->535.8 KiB<!-- /dorm:benchval -->` ingest) proves zero Python row allocation, while Arrow column arrays and the temporary `COPY` decode buffer live in native Rust memory (compact and GC-free, but outside Python's `tracemalloc` counter).
- On [Workload 10 · Reverse ETL](reverse-etl-duckdb.md), `COPY FROM STDIN` takes 2 true network turnarounds (`5` RTTs total vs `4` RTTs for sync peers) in exchange for much lower client CPU and peak Python heap (`<!-- dorm:benchval reverse_etl_duckdb.pgdorm.peak_py -->606.2 KiB<!-- /dorm:benchval -->`).

## 5. SQL shape parity when peers opt into `ANY` ([Workload 2 · Bulk Insert](bulk-insert.md))

Several peers already achieve `1` insert SQL shape across varied batch sizes via driver-level pipelined `executemany`. On `IN` lookups, peers default to variable-length `IN ($1, ..., $N)` (`5` shapes in the default audit), though PostgreSQL squashes `IN` lists inside `pg_stat_statements` and SQLAlchemy users can explicitly opt into `any_()`. `pgdorm` enforces `UNNEST` and `= ANY($1)` unconditionally at compile time.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 13 · Identity Map Reads](identity-map-read.md) | [External ORM Suite (A–K) →](orm-benchmarks.md) |
<!-- /dorm:nav -->
