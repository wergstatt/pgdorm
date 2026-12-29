# 20 · 2-Level Nested Top-N per Parent (`nested_top_n`)

[← All benchmarks](index.md) · **Related chapter:** [Field Note 3 · Nested Hydration & Graphs](../story/field_notes_nested_hydration.md)

Fetch **50 guests**, each with only their **latest 3 bookings** (out of 200 bookings per guest, indexed on `(guest_id, booking_id DESC)`), and all **5 charges** on each of those 3 bookings (750 charges returned out of 50,000 stored). `pgdorm` expresses this directly in one typed 2-level nested `pgd.include(..., limit=3).include(...)` compiled to `CROSS JOIN LATERAL ... LIMIT $1` and decorrelated `ROW(...)` array aggregation in **1 RTT**. Tuned peers use SQLAlchemy Core `LATERAL` joins or Django `Window(RowNumber())` subqueries.

## Chart & metrics

![2-level nested top-N benchmark chart](../assets/art/diagrams/bench-nested-top-n.svg)

<!-- dorm:bench nested_top_n -->
<!-- /dorm:bench -->

## Everyday ORM vs hand-tuned peer code

<!-- dorm:bench-everyday nested_top_n -->
<!-- /dorm:bench-everyday -->

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code nested_top_n -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
<!-- /dorm:nav -->
