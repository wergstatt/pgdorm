# 8 · M:N Junction & Nested Pydantic DTO (`nested_m2m_api`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 5 · Group Bookings & Folios](../story/05_joins_and_folios.md)

Hydrate **200 confirmed bookings** across **6 relational tables** — joining the lead guest (`Guest.alias("lead")`), room assignment, room, and dormitory, while nesting **two 1:N / M:N collections** (`payments` and M:N `companions` via the `booking_companion` junction table) straight into a typed **Pydantic v2 `BaseModel` DTO**. `pgdorm` compiles `Select.include(pgd.include(Guest, through=BookingCompanion, ...), pgd.include(Payment, ...)).into(BookingM2mDetail)` into **1 single round trip** using native binary columnar `array_agg(...)`. `SQLDataclass`, `SQLModel`, and `SQLAlchemy 2` also reach **1 RTT** via hand-authored decorrelated `func.json_agg` CTEs + Pydantic `TypeAdapter.validate_json()` (`85.1M–86.9M` total instr), while `Iceaxe` (`3` RTTs), `Django ORM` (`3` RTTs), and `Oxyde` (`10` RTTs) run multi-RTT eager loaders.

## Chart & metrics

![M:N junction and nested Pydantic DTO benchmark chart](../assets/art/diagrams/bench-nested-m2m.svg)

<!-- dorm:bench nested_m2m_api -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **78.1M** (47.3M + 30.7M) | 1.11 MiB | 1.94 ms | 58 B / 151.1 KiB | 6.25 ms |
| SQLDataclass | **1** | **85.3M** (25.1M + 60.2M) | 1.89 MiB | 3.90 ms | 511 B / 205.8 KiB | 7.48 ms |
| SQLModel | **1** | **85.7M** (25.4M + 60.2M) | 1.98 MiB | 3.70 ms | 511 B / 205.8 KiB | 7.38 ms |
| SQLAlchemy 2 | **1** | **86.4M** (25.4M + 61.0M) | 1.98 MiB | 3.72 ms | 511 B / 205.8 KiB | 7.57 ms |
| Iceaxe | **3** | **63.5M** (43.0M + 20.5M) | 1.86 MiB | 1.17 ms | 7.2 KiB / 107.6 KiB | 6.15 ms |
| Django ORM | **3** | **111.1M** (80.3M + 30.8M) | 2.06 MiB | 1.21 ms | 12.1 KiB / 79.4 KiB | 10.14 ms |
| Oxyde | **10** | **138.4M** (113.9M + 24.5M) | 3.14 MiB | 1.10 ms | 10.1 KiB / 131.0 KiB | 12.39 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Decorrelated columnar `Select.include(..., through=)` + trusted Pydantic hydration in 1 RTT**
>
> Real API endpoints rarely return flat tables — they return nested response DTOs combining N:1 chains, 1:N children, and M:N junction tables (`booking_companion`). `pgdorm` compiles `.include(..., through=...)` into a materialized base CTE (`WITH _pgd_inc_base AS MATERIALIZED`) joined against decorrelated single-probe `= ANY (ARRAY (...))` child aggregates using native PostgreSQL binary columnar `array_agg(...)` — scanning each child index once with zero JSON serialization overhead on PostgreSQL (`30.6M` server instr vs `60.0M–61.3M` for SA Core `json_agg` CTEs) — and constructs each `BookingM2mDetail` directly via pre-bound `__slots__` setters and trusted Pydantic v2 construction in **1 RTT** with the **lowest Peak Python heap (`1.11 MiB` vs `1.83–3.14 MiB`)**.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code nested_m2m_api -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 7 · Deep Stay Graph](deep-join-graph.md) | [9 · DISTINCT ON Latest →](distinct-on-latest.md) |
<!-- /dorm:nav -->
