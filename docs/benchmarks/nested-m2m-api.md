# 8 · M:N Junction & Nested Pydantic DTO (`nested_m2m_api`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 5 · Group Bookings & Folios](../story/05_joins_and_folios.md)

Hydrate **200 confirmed bookings** across **6 relational tables** — joining the lead guest (`Guest.alias("lead")`), room assignment, room, and dormitory, while nesting **two 1:N / M:N collections** (`payments` and M:N `companions` via the `booking_companion` junction table) straight into a typed **Pydantic v2 `BaseModel` DTO**. `pgdorm` compiles `Select.include(Guest, through=BookingCompanion, ...).include(Payment, ...).into(BookingM2mDetail)` into **1 single round trip** and hydrates the full nested DTO tree directly. Peer ORMs execute 3–24 eager-load round trips and validate each nested model in Python.

## Chart & metrics

![M:N junction and nested Pydantic DTO benchmark chart](../assets/art/diagrams/bench-nested-m2m.svg)

<!-- dorm:bench nested_m2m_api -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **78.0M** (47.4M + 30.5M) | 1.11 MiB | 1.89 ms | 58 B / 151.1 KiB | 6.45 ms |
| Iceaxe | **3** | **63.4M** (42.9M + 20.4M) | 1.86 MiB | 1.20 ms | 7.2 KiB / 107.6 KiB | 6.36 ms |
| Django ORM | **3** | **229.4M** (199.1M + 30.3M) | 2.76 MiB | 1.00 ms | 5.0 KiB / 102.2 KiB | 18.35 ms |
| SQLDataclass | **5** | **152.1M** (128.8M + 23.3M) | 2.02 MiB | 1.08 ms | 8.4 KiB / 100.6 KiB | 13.54 ms |
| SQLAlchemy 2 | **5** | **199.2M** (176.7M + 22.5M) | 4.10 MiB | 0.91 ms | 8.4 KiB / 121.7 KiB | 18.42 ms |
| SQLModel | **5** | **214.9M** (189.6M + 25.2M) | 4.42 MiB | 1.32 ms | 8.4 KiB / 121.7 KiB | 19.80 ms |
| Oxyde | **10** | **137.2M** (113.4M + 23.8M) | 3.14 MiB | 1.25 ms | 10.1 KiB / 131.0 KiB | 12.10 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Decorrelated columnar `Select.include(..., through=)` + trusted Pydantic hydration in 1 RTT**
>
> Real API endpoints rarely return flat tables — they return nested response DTOs combining N:1 chains, 1:N children, and M:N junction tables (`booking_companion`). `pgdorm` compiles `.include(..., through=...)` into a materialized base CTE (`WITH _pgd_inc_base AS MATERIALIZED`) joined against decorrelated single-probe `= ANY (ARRAY (...))` child aggregates using native PostgreSQL binary columnar `array_agg(...)` — scanning each child index once with zero JSONB serialization overhead — and constructs each `BookingM2mDetail` directly via pre-bound `__slots__` setters and trusted Pydantic v2 construction in **1 RTT**.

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
