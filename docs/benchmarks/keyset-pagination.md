# 6 · Keyset Pagination (`keyset_pagination`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 9 · The Endless Guest List](../story/09_keyset_pagination_plans.md)

Walk **10 consecutive cursor pages of 50 rows** (`500` hydrated `DoorEvent` rows total) ordered by composite `(recorded_at DESC, door_event_id DESC)` against a matching B-tree index. `pgdorm` compiles `Select.seek_after(ts, eid)` directly into PostgreSQL's row-value comparison `(recorded_at, door_event_id) < ($1, $2)` — both ad-hoc and hoisted once via [`pgd.prepare()`](../guide/prepared-queries.md) — completing in **10 RTTs** (exactly 1 RTT per page, with zero session `BEGIN`/`ROLLBACK` overhead).

## Chart & metrics

![Keyset pagination benchmark chart](../assets/art/diagrams/bench-keyset-pagination.svg)

<!-- dorm:bench keyset_pagination -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Iceaxe | **10** | **34.6M** (23.2M + 11.4M) | 347.9 KiB | 0.63 ms | 870 B / 36.0 KiB | 6.24 ms |
| SQLDataclass | **10** | **34.8M** (25.0M + 9.9M) | 341.1 KiB | 0.41 ms | 842 B / 36.0 KiB | 8.07 ms |
| **pgdorm** | **10** | **36.1M** (25.4M + 10.7M) | 73.4 KiB | 0.70 ms | 872 B / 37.6 KiB | 10.15 ms |
| SQLAlchemy 2 | **10** | **39.9M** (29.9M + 9.9M) | 411.7 KiB | 0.40 ms | 842 B / 36.0 KiB | 7.70 ms |
| SQLModel | **10** | **42.5M** (33.3M + 9.2M) | 421.1 KiB | 0.37 ms | 842 B / 36.0 KiB | 7.38 ms |
| Django ORM | **10** | **51.0M** (39.1M + 12.0M) | 109.5 KiB | 0.38 ms | 4.4 KiB / 40.1 KiB | 8.92 ms |
| Oxyde | **20** | **46.3M** (27.4M + 18.9M) | 363.7 KiB | 0.66 ms | 964 B / 38.0 KiB | 8.20 ms |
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
