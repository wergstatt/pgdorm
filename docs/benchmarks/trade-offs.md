# Trade-Offs & Design Choices

[← All benchmarks](index.md) · **Related:** [Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)

Single-database specialization and statelessness carry deliberate architectural trade-offs. Below are the four primary trade-offs alongside the **16 of 17 one-zone (`1 ms/RTT`) wins** (**17 of 17** at `10 ms/RTT`) and **11 of 17 localhost (`0 ms`) wins** (**15 of 17** vs Python peers) over native compiled Rust `SeaORM` and the Python peers.

## 1. Stateless by design: no hidden Identity Map

When multiple decoupled service helpers inside one request transaction call `get_by_pk()` for the exact same rows, ORMs with a session-scoped **Identity Map** (SQLAlchemy 2 and SQLModel) hit PostgreSQL once per entity and serve repeat lookups from RAM in **0 RTTs**, whereas a stateless ORM issues each query explicitly.

- **Why `pgdorm` makes this trade-off:** No hidden session cache avoids stale-object bugs, implicit flushes, and detached-instance errors while keeping `__slots__` memory predictable in long-running workers. For this reason, repeated N+1 `get_by_pk()` loops are not included as a benchmark workload.
- **Idiomatic `pgdorm` remedy:** Load the needed rows once at the handler boundary (`in_any(ids)` in **1 RTT**) and pass the slotted objects explicitly to pure domain helpers.

## 2. Loopback CPU crossover vs native compiled Rust & ad-hoc AST cost

When building fresh ad-hoc queries for tiny 1–4 row operations on a `0 ms` localhost link, compiling a fresh Python AST across PyO3 into Rust IR + SQL + `ShapeHash` plus async Tokio scheduling adds measurable overhead compared to a native compiled Rust binary with zero Python interpreter crossing:

- On [Workload 4 · Point Lookups](point-lookup.md), native compiled **`SeaORM (Rust)`** (`<!-- dorm:benchval point_lookup.seaorm.wall_ms -->0.66 ms<!-- /dorm:benchval -->`, `<!-- dorm:benchval point_lookup.seaorm.instr -->327k<!-- /dorm:benchval -->` client instr) and **`Iceaxe`** (`<!-- dorm:benchval point_lookup.iceaxe.wall_ms -->0.71 ms<!-- /dorm:benchval -->`, `<!-- dorm:benchval point_lookup.iceaxe.instr -->615k<!-- /dorm:benchval -->` client instr) edge out `pgdorm` (`<!-- dorm:benchval point_lookup.prepared_variant.pgdorm.wall_ms -->0.78 ms<!-- /dorm:benchval -->` prepared / `<!-- dorm:benchval point_lookup.pgdorm.wall_ms -->1.04 ms<!-- /dorm:benchval -->` ad-hoc) on `0 ms` localhost wall time, while `pgdorm` still beats SQLAlchemy 2, SQLModel, and Django ORM (`<!-- dorm:benchval point_lookup.sqlalchemy.wall_ms -->1.71 ms<!-- /dorm:benchval -->`–`<!-- dorm:benchval point_lookup.sqlmodel.wall_ms -->1.72 ms<!-- /dorm:benchval -->`). Pre-compiling once with `pgd.prepare()` cuts `pgdorm`'s client CPU nearly in half (`<!-- dorm:benchval point_lookup.pgdorm.instr -->733k<!-- /dorm:benchval -->` → `<!-- dorm:benchval point_lookup.prepared_variant.pgdorm.instr -->428k<!-- /dorm:benchval -->` instructions — beating every Python peer on client CPU) while holding **`<!-- dorm:benchval point_lookup.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `SeaORM`'s `<!-- dorm:benchval point_lookup.seaorm.rtts -->3<!-- /dorm:benchval -->` RTTs.
- On [Workload 1 · Multi-Stmt Tx](pipeline-tx.md), `pgd.prepare()` drops `pgdorm`'s client instructions from `<!-- dorm:benchval pipeline_tx.pgdorm.instr -->3.0M<!-- /dorm:benchval -->` down to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->1.2M<!-- /dorm:benchval -->`** in **`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `<!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval -->` RTTs.
- **0 ms loopback vs real networks:** Python + Rust-core `pgdorm` beats compiled Rust `SeaORM` on raw `0 ms` localhost wall time in **11 of 17 workloads** (including **Workload 7 · M:N Pydantic DTO** at `4.72 ms` vs `SeaORM` `8.89 ms` / `Iceaxe` `6.25 ms`) and uses fewer or equal wire RTTs across all 17 (tying Iceaxe/Django at `1` RTT on the 4 single-statement read workloads: `bulk_read_oltp`, `api_json`, `point_lookup`, and `distinct_on_latest`, and strictly fewer on the remaining 13). On the remaining 6 workloads (`pipeline_tx`, `bulk_read_oltp`, `api_json`, `split_load`, `nested_json_api`, `point_lookup`), pure Rust `SeaORM` edges out raw `0 ms` wall time before real network latency flips **16 of 17** at `1 ms/RTT` and **17 of 17** at `10 ms/RTT` to `pgdorm`.

## 3. Server-side JSONB offloading ([Workload 10 · Nested JSON API](nested-json-api.md))

Using hand-written `LATERAL jsonb_agg` + `pool.json()` cuts Python client CPU dramatically (`2.5M` instr) and drops nested JSON payloads to **1 RTT**, while shifting nested JSONB serialization onto PostgreSQL (`Server ms` rises on heavy JSONB lateral loads). On CPU-bound PostgreSQL primaries with abundant stateless web workers, typed `Select.include()` (which decorrelates via a materialized CTE + native binary columnar `array_agg`, keeping server time low as in Workloads 5 and 7) or a 2-query pipelined fetch (`deep_join_graph` style) leaves more headroom on the database server.

## 4. SQL shape parity when peers opt into `ANY` ([Workload 2 · Bulk Insert](bulk-insert.md))

Several peers already achieve `1` insert SQL shape across varied batch sizes via driver-level pipelined `executemany`. On `IN` lookups, peers default to variable-length `IN ($1, ..., $N)` (`5` shapes in the default audit), though PostgreSQL squashes `IN` lists inside `pg_stat_statements` and SQLAlchemy users can explicitly opt into `any_()`. `pgdorm` enforces `UNNEST` and `= ANY($1)` unconditionally at compile time.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 17 · Escalation Chain](workflow-escalation.md) | [Package & Wheel Footprint →](package-footprint.md) |
<!-- /dorm:nav -->
