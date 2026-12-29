# 6 · Keyset Pagination (`keyset_pagination`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 9 · The Endless Guest List](../story/09_keyset_pagination_plans.md)

Walk **10 consecutive cursor pages of 50 rows** (`500` hydrated `DoorEvent` rows total) ordered by composite `(recorded_at DESC, door_event_id DESC)` against a matching B-tree index. `pgdorm` compiles `Select.seek_after(ts, eid)` directly into PostgreSQL's row-value comparison `(recorded_at, door_event_id) < ($1, $2)` — both ad-hoc and hoisted once via [`pgd.prepare()`](../guide/prepared-queries.md) — completing in **10 RTTs** (exactly 1 RTT per page, with zero session `BEGIN`/`ROLLBACK` overhead).

## Chart & metrics

![Keyset pagination benchmark chart](../assets/art/diagrams/bench-keyset-pagination.svg)

<!-- dorm:bench keyset_pagination -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **10** | **25.3M** (14.8M + 10.6M) | 68.7 KiB | 0.41 ms | 822 B / 37.6 KiB | 7.64 ms |
| SQLModel | **10** | **44.5M** (33.7M + 10.8M) | 421.3 KiB | 0.53 ms | 842 B / 36.0 KiB | 11.63 ms |
| Django ORM | **10** | **51.9M** (39.0M + 12.9M) | 109.9 KiB | 0.43 ms | 4.4 KiB / 40.1 KiB | 10.40 ms |
| SQLAlchemy 2 | **10** | **103.6M** (31.0M + 72.6M) | 434.8 KiB | 0.39 ms | 842 B / 36.0 KiB | 7.78 ms |
| SQLDataclass | **10** | **110.1M** (25.3M + 84.7M) | 340.7 KiB | 0.50 ms | 842 B / 36.0 KiB | 10.85 ms |
| Iceaxe | **10** | **144.2M** (23.3M + 121.0M) | 347.8 KiB | 0.53 ms | 870 B / 36.0 KiB | 6.84 ms |
| Oxyde | **20** | **102.8M** (27.6M + 75.3M) | 363.8 KiB | 0.68 ms | 964 B / 38.0 KiB | 8.30 ms |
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
