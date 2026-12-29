# 8 · M:N Junction & Nested Pydantic DTO (`nested_m2m_api`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 5 · Group Bookings & Folios](../story/05_joins_and_folios.md)

Hydrate **200 confirmed bookings** across **6 relational tables** — joining the lead guest (`Guest.alias("lead")`), room assignment, room, and dormitory, while nesting **two 1:N / M:N collections** (`payments` and M:N `companions` via the `booking_companion` junction table) straight into a typed **Pydantic v2 `BaseModel` DTO**. `pgdorm` compiles `Select.include(Guest, through=BookingCompanion, ...).include(Payment, ...).into(BookingM2mDetail)` into **1 single round trip** using native binary columnar `array_agg(...)`. `SQLDataclass`, `SQLModel`, and `SQLAlchemy 2` also reach **1 RTT** via hand-authored decorrelated `func.json_agg` CTEs + Pydantic `TypeAdapter.validate_json()` (`85.1M–86.9M` total instr), while `Iceaxe` (`3` RTTs), `Django ORM` (`3` RTTs), and `Oxyde` (`10` RTTs) run multi-RTT eager loaders.

## Chart & metrics

![M:N junction and nested Pydantic DTO benchmark chart](../assets/art/diagrams/bench-nested-m2m.svg)

<!-- dorm:bench nested_m2m_api -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **77.9M** (47.4M + 30.6M) | 1.11 MiB | 1.93 ms | 58 B / 151.1 KiB | 6.53 ms |
| SQLDataclass | **1** | **85.1M** (25.1M + 60.0M) | 1.98 MiB | 3.89 ms | 511 B / 205.8 KiB | 7.43 ms |
| SQLModel | **1** | **85.6M** (25.5M + 60.1M) | 1.83 MiB | 3.59 ms | 511 B / 205.8 KiB | 7.35 ms |
| SQLAlchemy 2 | **1** | **86.9M** (25.5M + 61.3M) | 1.87 MiB | 3.68 ms | 511 B / 205.8 KiB | 7.34 ms |
| Iceaxe | **3** | **63.3M** (43.0M + 20.3M) | 1.86 MiB | 1.17 ms | 7.2 KiB / 107.6 KiB | 6.19 ms |
| Django ORM | **3** | **111.1M** (80.1M + 31.0M) | 2.06 MiB | 1.11 ms | 12.1 KiB / 79.4 KiB | 10.35 ms |
| Oxyde | **10** | **138.7M** (113.8M + 24.9M) | 3.14 MiB | 1.10 ms | 10.1 KiB / 131.0 KiB | 12.31 ms |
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
