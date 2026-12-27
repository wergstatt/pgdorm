# Trade-Offs & Design Choices

[← All benchmarks](index.md) · **Related:** [Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)

Single-database specialization and statelessness carry deliberate architectural trade-offs. Below are the four primary trade-offs alongside `pgdorm`'s **17 of 17 wire RTT wins/ties** (**13 of 17** strictly fewer RTTs than every peer), **14 of 17 Peak Python Heap wins** over Python peers, and real-network duration dominance — beating **SeaORM (Rust)**, **Oxyde (Rust)**, **SQLAlchemy 2**, and **SQLModel** in **17 of 17** workloads at `10 ms/RTT` (**13 of 17** vs `SeaORM`, **17 of 17** vs `Oxyde` & `SQLModel`, **16 of 17** vs `SQLAlchemy 2`, and **15 of 17** vs `Django ORM` at `1 ms/RTT` One-Zone latency).

## 1. Stateless by design: no hidden Identity Map

When multiple decoupled service helpers inside one request transaction call `get_by_pk()` for the exact same rows, ORMs with a session-scoped **Identity Map** (SQLAlchemy 2 and SQLModel) hit PostgreSQL once per entity and serve repeat lookups from RAM in **0 RTTs**, whereas a stateless ORM issues each query explicitly.

- **Why `pgdorm` makes this trade-off:** No hidden session cache avoids stale-object bugs, implicit flushes, and detached-instance errors while keeping `__slots__` memory predictable in long-running workers. For this reason, repeated N+1 `get_by_pk()` loops are not included as a benchmark workload.
- **Idiomatic `pgdorm` remedy:** Load the needed rows once at the handler boundary (`in_any(ids)` in **1 RTT**) and pass the slotted objects explicitly to pure domain helpers.

## 2. Loopback CPU crossover vs native compiled Rust & ad-hoc AST cost

When building fresh ad-hoc queries for tiny 1–4 row operations on a `0 ms` localhost link, compiling a fresh Python AST into canonical SQL + `ShapeHash` plus `asyncio` event-loop scheduling adds measurable overhead compared to a native compiled Rust binary (`SeaORM`) with zero Python interpreter overhead:

- On [Workload 4 · Point Lookups](point-lookup.md), native compiled **`SeaORM (Rust)`** (`<!-- dorm:benchval point_lookup.seaorm.wall_ms -->0.72 ms<!-- /dorm:benchval -->`, `<!-- dorm:benchval point_lookup.seaorm.instr -->327k<!-- /dorm:benchval -->` client instr), **`Iceaxe`** (`<!-- dorm:benchval point_lookup.iceaxe.wall_ms -->0.73 ms<!-- /dorm:benchval -->`, `<!-- dorm:benchval point_lookup.iceaxe.instr -->612k<!-- /dorm:benchval -->` client instr), **`Oxyde`**, and **`Django ORM`** edge out `pgdorm` (`<!-- dorm:benchval point_lookup.prepared_variant.pgdorm.wall_ms -->1.50 ms<!-- /dorm:benchval -->` prepared / `<!-- dorm:benchval point_lookup.pgdorm.wall_ms -->1.56 ms<!-- /dorm:benchval -->` ad-hoc) on `0 ms` localhost wall time, while `pgdorm` beats SQLAlchemy 2 and SQLModel (`<!-- dorm:benchval point_lookup.sqlalchemy.wall_ms -->1.82 ms<!-- /dorm:benchval -->`–`<!-- dorm:benchval point_lookup.sqlmodel.wall_ms -->1.81 ms<!-- /dorm:benchval -->`). Pre-compiling once with `pgd.prepare()` eliminates per-call Python AST construction (`<!-- dorm:benchval point_lookup.pgdorm.instr -->1.6M<!-- /dorm:benchval -->` → `<!-- dorm:benchval point_lookup.prepared_variant.pgdorm.instr -->1.6M<!-- /dorm:benchval -->` instructions, where `psycopg` execution dominates tiny single-row queries) while holding **`<!-- dorm:benchval point_lookup.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `SeaORM`'s `<!-- dorm:benchval point_lookup.seaorm.rtts -->3<!-- /dorm:benchval -->` RTTs.
- On [Workload 1 · Multi-Stmt Tx](pipeline-tx.md), fusing `BEGIN` + 4 `INSERT`s + `COMMIT` holds **`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `<!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval -->` RTTs across all peers (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->6.3M<!-- /dorm:benchval -->` ad-hoc / `<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->6.6M<!-- /dorm:benchval -->` prepared client instructions), winning decisively at `1 ms/RTT` and `10 ms/RTT` where 3–5 eliminated round trips dominate client CPU.
- **0 ms loopback vs real networks:** On raw `0 ms` localhost wall time, pure-Python `pgdorm` beats every contender (including compiled Rust `SeaORM`) in **6 of 17 workloads** (`staging_merge`, `rls_tenant_query`, `workflow_checkin`, `copy_ingest`, `get_or_create_batch`, `work_queue_claim`, plus `nested_m2m_api` vs `SeaORM` = **7 of 17** vs `SeaORM`) and beats all Python peers in **10 of 17** (**16 of 17** vs SQLAlchemy 2 & SQLModel, **15 of 17** vs Django ORM, **14 of 17** vs Oxyde), while using fewer or equal wire RTTs across all **17 of 17** (tying Iceaxe/Django at `1` RTT on the 4 single-statement read workloads — `bulk_read_oltp`, `api_json`, `point_lookup`, `distinct_on_latest` — and strictly fewer on the other 13). Once traffic crosses a real network (`1 ms/RTT` One-Zone / `10 ms/RTT` Remote), `pgdorm`'s 1–2 RTT pipelining overtakes **`SeaORM (Rust)`** in **13/17** (`1 ms`) and **17/17** (`10 ms`), **`Oxyde`** in **17/17**, **`SQLAlchemy 2`** in **16/17** (`1 ms`) and **17/17** (`10 ms`), and **`SQLModel`** in **17/17** — with only Cython-accelerated `Iceaxe` (`asyncpg`) staying narrowly ahead on the 4 client-hydration-bound read workloads where RTT counts tie (or differ by 1 RTT on `deep_join_graph`).

## 3. Binary columnar JSON vs server-side JSONB assembly ([Workload 10 · Nested JSON API](nested-json-api.md))

Passing declarative `Select.include().into(Dto)` directly to `pool.json()` defaults to **`JsonMode.SERVER`**, compiling a decorrelated materialized CTE (`WITH _p AS MATERIALIZED (...), _c0 AS (SELECT fk, json_agg(json_build_object(...) ORDER BY ...) ...) SELECT coalesce(json_agg(json_build_object(...)), '[]'::json) FROM _p LEFT JOIN _c0 ...`) that emits ready-to-send UTF-8 JSON bytes in **1 RTT** with minimal Python heap (`<!-- dorm:benchval nested_json_api.pgdorm.peak_py -->271.5 KiB<!-- /dorm:benchval -->`). Whenever you want to offload JSON formatting from PostgreSQL or preserve exact string-quoted `Decimal` values on the client, pass `mode=pgd.enums.JsonMode.CLIENT` explicitly.

## 4. SQL shape parity when peers opt into `ANY` ([Workload 2 · Bulk Insert](bulk-insert.md))

Several peers already achieve `1` insert SQL shape across varied batch sizes via driver-level pipelined `executemany`. On `IN` lookups, peers default to variable-length `IN ($1, ..., $N)` (`5` shapes in the default audit), though PostgreSQL squashes `IN` lists inside `pg_stat_statements` and SQLAlchemy users can explicitly opt into `any_()`. `pgdorm` enforces `UNNEST` and `= ANY($1)` unconditionally at compile time.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 17 · Escalation Chain](workflow-escalation.md) | [Package & Wheel Footprint →](package-footprint.md) |
<!-- /dorm:nav -->
