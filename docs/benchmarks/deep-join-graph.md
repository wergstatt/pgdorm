# 7 · Deep Multi-Join Stay Graph (`deep_join_graph`)

[← All benchmarks](index.md) · **Related field note:** [Field Note 3 · Nested Hydration & Graphs](../story/field_notes_nested_hydration.md)

Hydrate **200 active Elephant Dormitory stays** across **7 linked tables** without N+1 queries or Cartesian 1:N row multiplication:

- **4-hop N:1 ancestor chain + sibling N:1**: `Booking` → `Guest`, and `Booking` ← `RoomAssignment` → `Room` → `Dormitory` → `Region` (filtered by `status_id = CONFIRMED` and target region codes).
- **2 parallel 1:N branches**: `Charge` (5 per booking = 1,000 rows) and `Payment` (1 per booking = 200 rows).

`pgdorm` combines **explicit Nested `Select.into(BookingCard)`** (1 RTT, pre-bound positional `__slots__` hydration over a 5-table `JOIN ... USING` chain) with a **1-RTT pipelined `= ANY($1)` split fetch** for `Charge` and `Payment` (**2 RTTs total**, constant SQL shapes) — compared against SQLAlchemy 2 & SQLModel (`joinedload` + `selectinload`) and Django ORM (`select_related` + `filter(booking_id__in=...)`).

## Chart & metrics

![Deep 7-table stay graph CPU instructions and RTTs chart](../assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **46.8M** (27.8M + 19.0M) | 2.8 KiB | 2 | 3 | 1.15 ms | 4.43 ms |
| Iceaxe | **71.2M** (51.3M + 19.9M) | 6.4 KiB | 3 | 3 | 1.37 ms | 6.68 ms |
| SQLDataclass | **77.0M** (57.9M + 19.1M) | 3.0 KiB | 3 | 3 | 1.35 ms | 7.27 ms |
| Oxyde | **86.7M** (65.4M + 21.3M) | 7.7 KiB | 10 | 6 | 0.86 ms | 8.28 ms |
| SQLAlchemy 2 | **140.1M** (110.1M + 30.1M) | 17.4 KiB | 3 | 5 | 1.64 ms | 13.55 ms |
| Django ORM | **146.3M** (119.9M + 26.4M) | 6.8 KiB | 3 | 6 | 1.06 ms | 12.69 ms |
| SQLModel | **150.8M** (121.5M + 29.3M) | 15.2 KiB | 3 | 5 | 1.90 ms | 13.91 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why 2 RTTs + Nested `.into()` beats both Cartesian JOINs and 3–10 RTT eager loaders**
>
> - **No Cartesian M×N blowup**: Joining two parallel 1:N branches (`Charge` × `Payment`) into the root `SELECT` multiplies every parent row by `|Charges| × |Payments|` and forces deduplication in Python. Keeping the 4-hop N:1 ancestor chain in **RTT 1** (`Select.into(BookingCard)`) and pipelining both 1:N child tables in **RTT 2** (`Charge` + `Payment` under a single `Sync`) achieves the **fewest RTTs (`2` vs `3–10`)**, **lowest localhost wall time (`6.95 ms`)**, and **lowest Peak Python heap (`621.7 KiB`)** across all 7 contenders.
> - **Constant SQL shapes (`= ANY($1)`)**: Both child queries bind `bk_ids` as a single typed `BIGINT[]` parameter (`WHERE booking_id = ANY($1)`). Whether a request returns 10 stays or 200 stays, PostgreSQL caches **3** prepared statements total (`SQLDataclass` and `Iceaxe` also opt into `3` shapes, while `SQLAlchemy 2`, `SQLModel`, `Django ORM`, and `Oxyde` emit `5–6` shapes).
> - **Explicit vs. implicit eager loading**: `pgdorm` keeps models pure and explicit: you declare the exact nested projection DTO at the query site with `.into(BookingCard)` instead of relying on implicit session-tracked relationship graphs.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code deep_join_graph -->
<!-- /dorm:bench-code -->
