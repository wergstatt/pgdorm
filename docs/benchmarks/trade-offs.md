# Trade-Offs & Design Choices

[← All benchmarks](index.md) · **Related:** [Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)

Single-database specialization and statelessness carry deliberate architectural trade-offs. Below are the four primary trade-offs alongside the **17 of 17 one-zone (`1 ms/RTT`) wins** (**17 of 17** at `10 ms/RTT`), **17 of 17 Peak Python Heap wins** over Python peers, and **12 of 17 raw localhost (`0 ms`) wall-time wins** (**16 of 17** vs Python peers) over native compiled Rust `SeaORM` and the Python peers.

## 1. Stateless by design: no hidden Identity Map

When multiple decoupled service helpers inside one request transaction call `get_by_pk()` for the exact same rows, ORMs with a session-scoped **Identity Map** (SQLAlchemy 2 and SQLModel) hit PostgreSQL once per entity and serve repeat lookups from RAM in **0 RTTs**, whereas a stateless ORM issues each query explicitly.

- **Why `pgdorm` makes this trade-off:** No hidden session cache avoids stale-object bugs, implicit flushes, and detached-instance errors while keeping `__slots__` memory predictable in long-running workers. For this reason, repeated N+1 `get_by_pk()` loops are not included as a benchmark workload.
- **Idiomatic `pgdorm` remedy:** Load the needed rows once at the handler boundary (`in_any(ids)` in **1 RTT**) and pass the slotted objects explicitly to pure domain helpers.

## 2. Loopback CPU crossover vs native compiled Rust & ad-hoc AST cost

When building fresh ad-hoc queries for tiny 1–4 row operations on a `0 ms` localhost link, compiling a fresh Python AST across PyO3 into Rust IR + SQL + `ShapeHash` plus async Tokio scheduling adds measurable overhead compared to a native compiled Rust binary with zero Python interpreter crossing:

- On [Workload 4 · Point Lookups](point-lookup.md), native compiled **`SeaORM (Rust)`** (`<!-- dorm:benchval point_lookup.seaorm.wall_ms -->0.72 ms<!-- /dorm:benchval -->`, `<!-- dorm:benchval point_lookup.seaorm.instr -->327k<!-- /dorm:benchval -->` client instr) and **`Iceaxe`** (`<!-- dorm:benchval point_lookup.iceaxe.wall_ms -->0.61 ms<!-- /dorm:benchval -->`, `<!-- dorm:benchval point_lookup.iceaxe.instr -->614k<!-- /dorm:benchval -->` client instr) edge out `pgdorm` (`<!-- dorm:benchval point_lookup.prepared_variant.pgdorm.wall_ms -->0.86 ms<!-- /dorm:benchval -->` prepared / `<!-- dorm:benchval point_lookup.pgdorm.wall_ms -->0.91 ms<!-- /dorm:benchval -->` ad-hoc) on `0 ms` localhost wall time, while `pgdorm` still beats SQLAlchemy 2, SQLModel, and Django ORM (`<!-- dorm:benchval point_lookup.sqlalchemy.wall_ms -->1.97 ms<!-- /dorm:benchval -->`–`<!-- dorm:benchval point_lookup.sqlmodel.wall_ms -->1.90 ms<!-- /dorm:benchval -->`). Pre-compiling once with `pgd.prepare()` cuts `pgdorm`'s client CPU nearly in half (`<!-- dorm:benchval point_lookup.pgdorm.instr -->740k<!-- /dorm:benchval -->` → `<!-- dorm:benchval point_lookup.prepared_variant.pgdorm.instr -->427k<!-- /dorm:benchval -->` instructions — beating every Python peer on client CPU) while holding **`<!-- dorm:benchval point_lookup.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `SeaORM`'s `<!-- dorm:benchval point_lookup.seaorm.rtts -->3<!-- /dorm:benchval -->` RTTs.
- On [Workload 1 · Multi-Stmt Tx](pipeline-tx.md), `pgd.prepare()` drops `pgdorm`'s client instructions from `<!-- dorm:benchval pipeline_tx.pgdorm.instr -->3.0M<!-- /dorm:benchval -->` down to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->1.1M<!-- /dorm:benchval -->`** in **`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `<!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval -->` RTTs.
- **0 ms loopback vs real networks:** Python + Rust-core `pgdorm` beats compiled Rust `SeaORM` on raw `0 ms` localhost wall time in **12 of 17 workloads** (including **Workload 10 · Nested JSON API** at `<!-- dorm:benchval nested_json_api.pgdorm.wall_ms -->3.31 ms<!-- /dorm:benchval -->` vs `SeaORM` `<!-- dorm:benchval nested_json_api.seaorm.wall_ms -->3.38 ms<!-- /dorm:benchval -->` / `Iceaxe` `<!-- dorm:benchval nested_json_api.iceaxe.wall_ms -->5.98 ms<!-- /dorm:benchval -->`, **Workload 9 · API JSON**, and **Workload 11 · Binary COPY Ingest**) and beats every Python peer in **16 of 17** on `0 ms` localhost, using fewer or equal wire RTTs across all 17 (tying Iceaxe/Django at `1` RTT on the 4 single-statement read workloads: `bulk_read_oltp`, `api_json`, `point_lookup`, and `distinct_on_latest`, and strictly fewer on the remaining 13). On the remaining 5 workloads (`pipeline_tx`, `bulk_read_oltp`, `split_load`, `point_lookup`, `workflow_escalation`), pure Rust `SeaORM` edges out raw `0 ms` wall time before real network latency flips **17 of 17** at `1 ms/RTT` and **17 of 17** at `10 ms/RTT` to `pgdorm`.

## 3. Binary columnar JSON vs server-side JSONB assembly ([Workload 10 · Nested JSON API](nested-json-api.md))

Hand-written `LATERAL jsonb_agg(json_object(...))` cuts Python client CPU, but shifts heavy JSONB construction and key-sorting onto PostgreSQL (~78M PG instructions on 200 bookings + 2,000 charges). Passing declarative `Select.include().into(Dto)` directly to `pool.json()` (default `JsonMode.CLIENT`) eliminates that trade-off: PostgreSQL executes a decorrelated materialized CTE + native binary columnar `array_agg()` (~20M PG instructions, 3.8× leaner on the database) and Rust streams the nested UTF-8 JSON straight from binary wire buffers in **1 RTT** with zero Python hydration (`<!-- dorm:benchval nested_json_api.pgdorm.peak_py -->245.9 KiB<!-- /dorm:benchval -->` peak heap). Reserve `JsonMode.SERVER` for flat queries where you specifically want PostgreSQL to emit a single pre-serialized JSON document.

## 4. SQL shape parity when peers opt into `ANY` ([Workload 2 · Bulk Insert](bulk-insert.md))

Several peers already achieve `1` insert SQL shape across varied batch sizes via driver-level pipelined `executemany`. On `IN` lookups, peers default to variable-length `IN ($1, ..., $N)` (`5` shapes in the default audit), though PostgreSQL squashes `IN` lists inside `pg_stat_statements` and SQLAlchemy users can explicitly opt into `any_()`. `pgdorm` enforces `UNNEST` and `= ANY($1)` unconditionally at compile time.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 17 · Escalation Chain](workflow-escalation.md) | [Package & Wheel Footprint →](package-footprint.md) |
<!-- /dorm:nav -->
