# 6 · Keyset Pagination (`keyset_pagination`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 9 · The Endless Guest List](../story/09_keyset_pagination_plans.md)

Walk **10 consecutive cursor pages of 50 rows** (`500` hydrated `DoorEvent` rows total) ordered by composite `(recorded_at DESC, door_event_id DESC)` against a matching B-tree index. `pgdorm` compiles `Select.seek_after(ts, eid)` directly into PostgreSQL's row-value comparison `(recorded_at, door_event_id) < ($1, $2)` — both ad-hoc and hoisted once via [`pgd.prepare()`](../guide/prepared-queries.md) — completing in **10 RTTs** (exactly 1 RTT per page, with zero session `BEGIN`/`ROLLBACK` overhead).

## Chart & metrics

![Keyset pagination benchmark chart](../assets/art/diagrams/bench-keyset-pagination.svg)

<!-- dorm:bench keyset_pagination -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLDataclass | **10** | **33.7M** (25.0M + 8.7M) | 341.0 KiB | 0.35 ms | 842 B / 36.0 KiB | 6.97 ms |
| Iceaxe | **10** | **35.9M** (23.3M + 12.6M) | 348.4 KiB | 0.77 ms | 870 B / 36.0 KiB | 7.48 ms |
| **pgdorm** | **10** | **36.2M** (25.4M + 10.8M) | 73.4 KiB | 0.64 ms | 872 B / 37.6 KiB | 10.92 ms |
| SQLAlchemy 2 | **10** | **39.8M** (30.1M + 9.7M) | 411.8 KiB | 0.36 ms | 842 B / 36.0 KiB | 7.46 ms |
| SQLModel | **10** | **43.4M** (33.6M + 9.9M) | 421.2 KiB | 0.34 ms | 842 B / 36.0 KiB | 7.49 ms |
| Django ORM | **10** | **52.1M** (39.5M + 12.6M) | 108.8 KiB | 0.42 ms | 4.4 KiB / 40.1 KiB | 9.26 ms |
| Oxyde | **20** | **46.4M** (27.6M + 18.8M) | 363.8 KiB | 0.63 ms | 964 B / 38.0 KiB | 8.51 ms |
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
