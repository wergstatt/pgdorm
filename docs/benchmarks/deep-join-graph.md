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
| **pgdorm** | **46.6M** (27.8M + 18.8M) | 2.8 KiB | 2 | 3 | 1.22 ms | 4.74 ms |
| Iceaxe | **135.8M** (51.2M + 84.6M) | 6.2 KiB | 3 | 3 | 1.38 ms | 7.38 ms |
| Oxyde | **144.7M** (65.4M + 79.2M) | 7.7 KiB | 10 | 6 | 0.90 ms | 8.74 ms |
| Django ORM | **146.5M** (120.3M + 26.3M) | 6.8 KiB | 3 | 6 | 1.04 ms | 12.58 ms |
| SQLDataclass | **147.6M** (58.5M + 89.1M) | 2.9 KiB | 3 | 3 | 1.40 ms | 8.66 ms |
| SQLModel | **151.3M** (121.5M + 29.8M) | 15.2 KiB | 3 | 5 | 1.60 ms | 14.21 ms |
| SQLAlchemy 2 | **249.5M** (110.0M + 139.5M) | 17.4 KiB | 3 | 5 | 1.80 ms | 16.47 ms |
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
