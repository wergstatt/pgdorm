# 6 · Keyset Pagination (`keyset_pagination`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 9 · The Endless Guest List](../story/09_keyset_pagination_plans.md)

Walk **10 consecutive cursor pages of 50 rows** (`500` hydrated `DoorEvent` rows total) ordered by composite `(recorded_at DESC, door_event_id DESC)` against a matching B-tree index. `pgdorm` compiles `Select.seek_after(ts, eid)` directly into PostgreSQL's row-value comparison `(recorded_at, door_event_id) < ($1, $2)` — both ad-hoc and hoisted once via [`pgd.prepare()`](../guide/prepared-queries.md) — completing in **10 RTTs** (exactly 1 RTT per page, with zero session `BEGIN`/`ROLLBACK` overhead).

## Chart & metrics

![Keyset pagination benchmark chart](../assets/art/diagrams/bench-keyset-pagination.svg)

<!-- dorm:bench keyset_pagination -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Iceaxe | **10** | **35.4M** (23.2M + 12.2M) | 347.6 KiB | 0.60 ms | 870 B / 36.0 KiB | 5.73 ms |
| **pgdorm** | **10** | **35.9M** (25.4M + 10.4M) | 73.4 KiB | 0.61 ms | 872 B / 37.6 KiB | 11.32 ms |
| Django ORM | **10** | **55.0M** (39.2M + 15.8M) | 110.4 KiB | 0.63 ms | 4.3 KiB / 40.0 KiB | 9.29 ms |
| SQLAlchemy 2 | **12** | **47.5M** (36.5M + 11.0M) | 437.7 KiB | 0.36 ms | 833 B / 36.0 KiB | 8.75 ms |
| SQLModel | **12** | **52.7M** (41.7M + 11.0M) | 449.7 KiB | 0.36 ms | 833 B / 36.0 KiB | 9.64 ms |
| SQLDataclass | **12** | **54.9M** (44.0M + 10.8M) | 340.7 KiB | 0.37 ms | 833 B / 36.0 KiB | 8.82 ms |
| Oxyde | **20** | **46.9M** (27.2M + 19.6M) | 363.8 KiB | 0.47 ms | 964 B / 38.0 KiB | 7.62 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Typed row-value seeks + `pgd.prepare()` across paginated feeds**
>
> Keyset pagination is inherently sequential across pages (page `N+1` needs the last `(recorded_at, door_event_id)` cursor from page `N`), making every unnecessary session `BEGIN`/`ROLLBACK` or `RESET ALL` round trip show up directly in the wire count. `pgdorm`'s `.seek_after()` enforces deterministic tie-breaking at query-build time and composes directly with `pgd.prepare()` to eliminate per-page AST compilation.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code keyset_pagination -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 5 · Point Lookup](point-lookup.md) | [7 · Deep Stay Graph →](deep-join-graph.md) |
<!-- /dorm:nav -->
