# 10 · Nested Parent + Children JSON API (`nested_json_api`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 9 · The Endless Guest List](../story/09_keyset_pagination_plans.md)

Fetch **200 bookings + 2,000 nested charges** and return a verified UTF-8 JSON API response (`[{"reference_code": …, "charges": […]}, …]`). `pgdorm` compiles declarative `Select.include().into()` directly into a decorrelated CTE JSON aggregation (`JsonMode.SERVER` default) via `pool.json()` in **<!-- dorm:benchval nested_json_api.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT** with zero Python model hydration (`JsonMode.CLIENT` available as explicit opt-in) — retiring **<!-- dorm:benchval nested_json_api.ratio_range -->2×–4×<!-- /dorm:benchval --> fewer total CPU instructions** (client + PostgreSQL combined) than peer Python ORMs.

## Chart & metrics

![Nested parent and children JSON API CPU instructions chart](../assets/art/diagrams/bench-nested-json.svg)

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

> [!IMPORTANT]
> **Best practice: Decorrelated CTE `Select.include().into()` + `pool.json()` (`JsonMode.SERVER` default)**
>
> Passing declarative `Select.include(...).into(Dto)` directly to `pool.json()` defaults to **`JsonMode.SERVER`**, compiling a decorrelated materialized CTE (`WITH _p AS MATERIALIZED (...), _c0 AS (SELECT fk, json_agg(json_build_object(...) ORDER BY ...) ...) SELECT coalesce(json_agg(json_build_object(...)), '[]'::json) FROM _p LEFT JOIN _c0 ...`) that keeps **1 RTT** and minimal Python heap (`<!-- dorm:benchval nested_json_api.pgdorm.peak_py -->270.5 KiB<!-- /dorm:benchval -->`) without N+1 queries or Cartesian blowup. Pass `mode=pgd.enums.JsonMode.CLIENT` explicitly whenever you want client-side serialization from binary wire arrays.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code nested_json_api -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 9 · DISTINCT ON Latest](distinct-on-latest.md) | [11 · Binary COPY →](copy-ingest.md) |
<!-- /dorm:nav -->
