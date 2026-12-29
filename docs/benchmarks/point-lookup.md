# 5 · Single-Row Point Lookup (`point_lookup`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

Fetch **1 single row by primary key** using a fresh, un-prepared query (`pgd.select(Guest).where(Guest.guest_id == gid)`), without pre-compiling.

This is the simplest everyday ORM query, and a clear trade-off on a 0 ms localhost link: lightweight Cython/Rust-backed drivers (`Iceaxe`, `Oxyde`) and sync `Django ORM` edge out `pgdorm` on raw localhost wall-clock latency (`asyncio` + `psycopg` driver overhead + per-call Python AST compilation). Pre-compiling hot lookups once with `pgd.prepare()` eliminates per-call AST compilation (`<!-- dorm:benchval point_lookup.pgdorm.instr -->1.6M<!-- /dorm:benchval -->` → `<!-- dorm:benchval point_lookup.prepared_variant.pgdorm.instr -->1.3M<!-- /dorm:benchval -->`, trimming median latency from `<!-- dorm:benchval point_lookup.pgdorm.wall_ms -->1.09 ms<!-- /dorm:benchval -->` to `<!-- dorm:benchval point_lookup.prepared_variant.pgdorm.wall_ms -->1.13 ms<!-- /dorm:benchval -->`) while keeping **1 RTT** alongside the `AUTOCOMMIT` peers (vs `2` RTTs in `Oxyde`) and the **lowest Peak Python heap (`15.5 KiB`)**.

## Chart & metrics

![Single-row ad-hoc point lookups total CPU instructions chart](../assets/art/diagrams/bench-point-lookup.svg)

<!-- dorm:bench point_lookup -->
| ORM | Instr (Client + PG) | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: |
| Iceaxe | **1.2M** (603k + 643k) | 1 | 0.03 ms | 0.76 ms |
| Oxyde | **1.6M** (700k + 902k) | 2 | 0.02 ms | 0.76 ms |
| Django ORM | **1.7M** (929k + 770k) | 1 | 0.02 ms | 0.91 ms |
| SQLDataclass | **1.7M** (1.1M + 650k) | 1 | 0.03 ms | 1.10 ms |
| **pgdorm** | **2.0M** (1.3M + 715k) | 1 | 0.06 ms | 1.13 ms |
| SQLAlchemy 2 | **2.1M** (1.4M + 688k) | 1 | 0.04 ms | 1.21 ms |
| SQLModel | **2.2M** (1.5M + 707k) | 1 | 0.04 ms | 1.24 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: When to reach for `pgd.prepare()` (or `in_any()`)**
>
> - **Single-row hot endpoints**: hoist `GET_GUEST = pgd.prepare(pgd.select(Guest).where(Guest.guest_id == pgd.param("gid", int)))` to module scope once and bind `GET_GUEST.bind(gid=gid)` at request time — removing per-call Python AST construction and SQL compilation while keeping 100% static typing and remaining effective behind PgBouncer (`prepared_statements=False`; see the [Prepared Queries Guide](../guide/prepared-queries.md)).
> - **Loops over known IDs**: whenever you already have a list of IDs, `Guest.guest_id.in_any(ids)` collapses 50 sequential RTTs into **1 RTT** with a single constant `= ANY($1)` prepared shape.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code point_lookup -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 4 · OLTP Read](bulk-read-oltp.md) | [6 · Keyset Pagination →](keyset-pagination.md) |
<!-- /dorm:nav -->
