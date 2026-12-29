# 10 · Nested Parent + Children JSON API (`nested_json_api`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 9 · The Endless Guest List](../story/09_keyset_pagination_plans.md)

Fetch **200 bookings + 2,000 nested charges** and return a verified UTF-8 JSON API response (`[{"reference_code": …, "charges": […]}, …]`). `pgdorm` compiles declarative `Select.include().into()` directly into a decorrelated CTE JSON aggregation (`JsonMode.SERVER` default) via `pool.json()` in **<!-- dorm:benchval nested_json_api.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT** with zero Python model hydration (`JsonMode.CLIENT` available as explicit opt-in). Hand-authored SQLAlchemy Core `AUTOCOMMIT` `func.json_agg` CTEs (`SQLDataclass`, `SQLModel`, `SQLAlchemy 2`) also complete in **1 RTT** (`44.2M–44.5M` total instr vs `pgdorm`'s `49.6M`, and `Django ORM`'s `95.7M`), while `pgdorm` achieves the **lowest Peak Python heap (`<!-- dorm:benchval nested_json_api.pgdorm.peak_py -->270.5 KiB<!-- /dorm:benchval -->` vs `543.3 KiB–3.32 MiB`)** and retires **1.6×–2.2× fewer total instructions** than prefetch+encode peers (`Iceaxe`, `Oxyde`).

## Chart & metrics

![Nested parent and children JSON API CPU instructions chart](../assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **44.2M** (1.3M + 42.9M) | 624.0 KiB | **1** | 2.89 ms | 4.27 ms |
| SQLModel | **44.5M** (1.6M + 42.9M) | 597.2 KiB | **1** | 2.86 ms | 4.14 ms |
| SQLAlchemy 2 | **44.5M** (1.7M + 42.9M) | 661.4 KiB | **1** | 2.88 ms | 4.09 ms |
| **pgdorm** | **49.6M** (3.5M + 46.1M) | 270.5 KiB | **1** | 3.29 ms | 4.58 ms |
| Iceaxe | **78.6M** (65.3M + 13.3M) | 2.56 MiB | **2** | 1.31 ms | 6.13 ms |
| Django ORM | **95.7M** (9.1M + 86.6M) | 543.3 KiB | **1** | 6.16 ms | 8.48 ms |
| Oxyde | **107.6M** (93.1M + 14.5M) | 3.32 MiB | **4** | 0.76 ms | 7.90 ms |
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
