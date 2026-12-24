# Trade-Offs & Design Choices

[← All benchmarks](index.md) · **Related:** [Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)

Single-database specialization and statelessness carry deliberate architectural trade-offs. Below are the four primary trade-offs alongside the **17 of 17 one-zone (`1 ms/RTT`) wins** and **11 of 17 localhost (`0 ms`) wins** (using `pgd.prepare()` where benchmarked) over native compiled Rust `SeaORM` and the Python peers.

## 1. Stateless by design: no hidden Identity Map

When multiple decoupled service helpers inside one request transaction call `get_by_pk()` for the exact same rows, ORMs with a session-scoped **Identity Map** (SQLAlchemy 2 and SQLModel) hit PostgreSQL once per entity and serve repeat lookups from RAM in **0 RTTs**, whereas a stateless ORM issues each query explicitly.

- **Why `pgdorm` makes this trade-off:** No hidden session cache avoids stale-object bugs, implicit flushes, and detached-instance errors while keeping `__slots__` memory predictable in long-running workers. For this reason, repeated N+1 `get_by_pk()` loops are not included as a benchmark workload.
- **Idiomatic `pgdorm` remedy:** Load the needed rows once at the handler boundary (`in_any(ids)` in **1 RTT**) and pass the slotted objects explicitly to pure domain helpers.

## 2. Loopback CPU crossover vs native compiled Rust & ad-hoc AST cost

When building fresh ad-hoc queries for tiny 1–4 row operations on a `0 ms` localhost link, compiling a fresh Python AST across PyO3 into Rust IR + SQL + `ShapeHash` plus async Tokio scheduling adds measurable overhead compared to a native compiled Rust binary with zero Python interpreter crossing:

- On [Workload 4 · Point Lookups](point-lookup.md), native compiled **`SeaORM (Rust)`** (`<!-- dorm:benchval point_lookup.seaorm.wall_ms -->0.93 ms<!-- /dorm:benchval -->`, `<!-- dorm:benchval point_lookup.seaorm.instr -->330k<!-- /dorm:benchval -->` client instr) edges out `pgdorm` (`<!-- dorm:benchval point_lookup.prepared_variant.pgdorm.wall_ms -->1.06 ms<!-- /dorm:benchval -->` prepared / `<!-- dorm:benchval point_lookup.pgdorm.wall_ms -->1.26 ms<!-- /dorm:benchval -->` ad-hoc) on `0 ms` localhost wall time, while `pgdorm` still beats SQLAlchemy 2 and SQLModel (`<!-- dorm:benchval point_lookup.sqlalchemy.wall_ms -->2.90 ms<!-- /dorm:benchval -->`–`<!-- dorm:benchval point_lookup.sqlmodel.wall_ms -->3.10 ms<!-- /dorm:benchval -->`). Pre-compiling once with `pgd.prepare()` cuts `pgdorm`'s client CPU nearly in half (`<!-- dorm:benchval point_lookup.pgdorm.instr -->735k<!-- /dorm:benchval -->` → `<!-- dorm:benchval point_lookup.prepared_variant.pgdorm.instr -->441k<!-- /dorm:benchval -->` instructions) while holding **`<!-- dorm:benchval point_lookup.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `SeaORM`'s `<!-- dorm:benchval point_lookup.seaorm.rtts -->3<!-- /dorm:benchval -->` RTTs — flipping `pgdorm` to **#1 at `1 ms/RTT`**.
- On [Workload 1 · Multi-Stmt Tx](pipeline-tx.md), `pgd.prepare()` drops `pgdorm`'s client instructions from `<!-- dorm:benchval pipeline_tx.pgdorm.instr -->3.0M<!-- /dorm:benchval -->` down to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->1.2M<!-- /dorm:benchval -->`** in **`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `<!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval -->` RTTs.
- **0 ms loopback vs real networks:** Using the primary benchmarked path (`pgd.prepare()` where present), Python + Rust-core `pgdorm` beats compiled Rust `SeaORM` on raw `0 ms` localhost wall time in **11 of 17 workloads** and uses fewer or equal wire RTTs across all 17 (tying Django ORM at `1` RTT on the 4 single-statement read workloads: `bulk_read_oltp`, `api_json`, `point_lookup`, and `distinct_on_latest`, and strictly fewer on the remaining 13). On the remaining 6 workloads (`bulk_read_oltp`, `point_lookup`, `split_load`, `nested_json_api`, `nested_m2m_api`, `workflow_escalation`), pure Rust `SeaORM` wins raw `0 ms` wall time before a `1 ms/RTT` one-zone link flips **all 17 of 17** to `pgdorm`.

## 3. Server-side JSONB offloading ([Workload 10 · Nested JSON API](nested-json-api.md), [Workload 7 · M:N Pydantic DTO](nested-m2m-api.md))

Using `Select.include()` or `LATERAL jsonb_agg` + `pool.json()` cuts Python client CPU dramatically and drops nested payloads to **1 RTT**, while shifting nested aggregation work onto PostgreSQL (`Server ms` rises on heavy JSONB lateral loads). On CPU-bound PostgreSQL primaries with abundant stateless web workers, a 2-query pipelined fetch (`deep_join_graph` style) + client assembly can leave more headroom on the database server.

## 4. SQL shape parity when peers opt into `ANY` ([Workload 2 · Bulk Insert](bulk-insert.md))

Several peers already achieve `1` insert SQL shape across varied batch sizes via driver-level pipelined `executemany`. On `IN` lookups, peers default to variable-length `IN ($1, ..., $N)` (`5` shapes in the default audit), though PostgreSQL squashes `IN` lists inside `pg_stat_statements` and SQLAlchemy users can explicitly opt into `any_()`. `pgdorm` enforces `UNNEST` and `= ANY($1)` unconditionally at compile time.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 17 · Escalation Chain](workflow-escalation.md) | [Package & Wheel Footprint →](package-footprint.md) |
<!-- /dorm:nav -->
