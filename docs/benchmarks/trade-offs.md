# Trade-Offs & Design Choices

[← All benchmarks](index.md) · **Related:** [Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)

Single-database specialization and pure-Python transparency carry deliberate architectural trade-offs — and clear empirical payoffs. Database latency was never bottlenecked on Python formatting SQL strings: across **18 live PostgreSQL 19 workloads** comparing **7 Python ORMs** (`pgdorm`, `SQLDataclass`, `Oxyde`, `Iceaxe`, `SQLAlchemy 2`, `SQLModel`, `Django ORM`), universal pure-Python `pgdorm` (`py3-none-any`, Python 3.14+ and free-threaded `3.15t`, zero FFI walls) achieves **18 of 18 wire RTT wins/ties** (**14 of 18** strictly fewer RTTs than every peer), **15 of 18 Peak Python Heap wins**, beats Rust-backed Python ORM **Oxyde** (`PyO3` + `Tokio` + `sqlx`) in **15 of 18** workloads on `0 ms` localhost and **18 of 18** at both `1 ms/RTT` and `10 ms/RTT`, beats **SQLDataclass**, **SQLAlchemy 2**, and **SQLModel** in **17 of 18** at `1 ms/RTT` and **18 of 18** at `10 ms/RTT`, beats **Django ORM** in **17 of 18** at `1 ms/RTT` and `10 ms/RTT`, and beats Cython-accelerated **Iceaxe** in **13 of 18** at `1 ms/RTT` and **14 of 18** at `10 ms/RTT`. Below are the four primary trade-offs behind those numbers.

## 1. Stateless by design: no hidden Identity Map

When multiple decoupled service helpers inside one request transaction call `get_by_pk()` for the exact same rows, ORMs with a session-scoped **Identity Map** (SQLAlchemy 2 and SQLModel) hit PostgreSQL once per entity and serve repeat lookups from RAM in **0 RTTs**, whereas a stateless ORM issues each query explicitly.

- **Why `pgdorm` makes this trade-off:** No hidden session cache avoids stale-object bugs, implicit flushes, and detached-instance errors while keeping `__slots__` memory predictable in long-running workers. For this reason, repeated N+1 `get_by_pk()` loops are not included as a benchmark workload.
- **Idiomatic `pgdorm` remedy:** Load the needed rows once at the handler boundary (`in_any(ids)` in **1 RTT**) and pass the slotted objects explicitly to pure domain helpers.

## 2. Loopback CPU crossover vs Cython/Rust-backed drivers & ad-hoc AST cost

When building fresh ad-hoc queries for tiny 1–4 row operations on a `0 ms` localhost link, compiling a fresh Python AST into canonical SQL + `ShapeHash` plus `asyncio` event-loop scheduling adds measurable overhead compared to Cython-compiled `Iceaxe` (`asyncpg`), Rust-backed `Oxyde` (`sqlx`), or synchronous `Django ORM`:

- On [Workload 5 · Point Lookups](point-lookup.md), **`Iceaxe`** (`<!-- dorm:benchval point_lookup.iceaxe.wall_ms -->0.67 ms<!-- /dorm:benchval -->`, `<!-- dorm:benchval point_lookup.iceaxe.instr -->602k<!-- /dorm:benchval -->` client instr), **`Oxyde`**, and **`Django ORM`** edge out `pgdorm` (`<!-- dorm:benchval point_lookup.prepared_variant.pgdorm.wall_ms -->1.38 ms<!-- /dorm:benchval -->` prepared / `<!-- dorm:benchval point_lookup.pgdorm.wall_ms -->1.20 ms<!-- /dorm:benchval -->` ad-hoc) on `0 ms` localhost wall time, while `pgdorm` beats SQLAlchemy 2 and SQLModel (`<!-- dorm:benchval point_lookup.sqlalchemy.wall_ms -->1.81 ms<!-- /dorm:benchval -->`–`<!-- dorm:benchval point_lookup.sqlmodel.wall_ms -->1.73 ms<!-- /dorm:benchval -->`). Pre-compiling once with `pgd.prepare()` eliminates per-call Python AST construction (`<!-- dorm:benchval point_lookup.pgdorm.instr -->1.6M<!-- /dorm:benchval -->` → `<!-- dorm:benchval point_lookup.prepared_variant.pgdorm.instr -->1.3M<!-- /dorm:benchval -->` instructions) while holding **`<!-- dorm:benchval point_lookup.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `2–3` RTTs in pooled `asyncpg` and `sqlx` peers.
- On [Workload 1 · Multi-Stmt Tx](pipeline-tx.md), fusing `BEGIN` + 4 `INSERT`s + `COMMIT` holds **`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `<!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval -->` RTTs across all peers (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->6.3M<!-- /dorm:benchval -->` ad-hoc / `<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->4.8M<!-- /dorm:benchval -->` prepared client instructions), winning decisively at `1 ms/RTT` and `10 ms/RTT` where 3–5 eliminated round trips dominate client CPU.
- **0 ms loopback vs real networks:** On raw `0 ms` localhost, Cython-accelerated `Iceaxe` (`asyncpg`) or lightweight `SQLDataclass` (SQLAlchemy Core + `asyncpg`) can stay close on pure single-query hydration or bulk client encoding, while `pgdorm`'s 1–2 RTT pipelining pulls ahead across every multi-statement workload once traffic crosses a real network (`1 ms/RTT` One-Zone and `10 ms/RTT` Remote).

## 3. Binary columnar JSON vs server-side JSONB assembly ([Workload 10 · Nested JSON API](nested-json-api.md))

When hydrating Python objects via `pool.all(Select.include(...).into(Dto))`, `pgdorm` uses native PostgreSQL binary columnar `array_agg(...)` directly into `__slots__` / Pydantic DTOs. When an endpoint only needs HTTP JSON bytes, passing that same declarative `Select.include().into(Dto)` straight to `pool.json()` defaults to **`JsonMode.SERVER`**, compiling a decorrelated materialized CTE (`WITH _p AS MATERIALIZED (...), _c0 AS (SELECT fk, json_agg(json_build_object(...) ORDER BY ...) ...) SELECT coalesce(json_agg(json_build_object(...)), '[]'::json) FROM _p LEFT JOIN _c0 ...`) that emits ready-to-send UTF-8 JSON bytes in **1 RTT** with minimal Python heap (`<!-- dorm:benchval nested_json_api.pgdorm.peak_py -->270.5 KiB<!-- /dorm:benchval -->`). Whenever you want to offload JSON formatting from PostgreSQL or preserve exact string-quoted `Decimal` values on the client, pass `mode=pgd.enums.JsonMode.CLIENT` explicitly.

## 4. SQL shape parity when peers opt into `ANY` ([Workload 2 · Bulk Insert](bulk-insert.md))

Several peers already achieve `1` insert SQL shape across varied batch sizes via driver-level pipelined `executemany`. On `IN` lookups, peers default to variable-length `IN ($1, ..., $N)` (`5` shapes in the default audit), though PostgreSQL squashes `IN` lists inside `pg_stat_statements` and SQLAlchemy users can explicitly opt into `any_()`. `pgdorm` enforces `UNNEST` and `= ANY($1)` unconditionally at compile time.

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 18 · Escalation Chain](workflow-escalation.md) | [Package & Wheel Footprint →](package-footprint.md) |
<!-- /dorm:nav -->
