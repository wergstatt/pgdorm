# 6 · Keyset Pagination (`keyset_pagination`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 9 · The Endless Guest List](../story/09_keyset_pagination_plans.md)

Walk **10 consecutive cursor pages of 50 rows** (`500` hydrated `DoorEvent` rows total) ordered by composite `(recorded_at DESC, door_event_id DESC)` against a matching B-tree index. `pgdorm` compiles `Select.seek_after(ts, eid)` directly into PostgreSQL's row-value comparison `(recorded_at, door_event_id) < ($1, $2)` — both ad-hoc and hoisted once via [`pgd.prepare()`](../guide/prepared-queries.md) — completing in **10 RTTs** (exactly 1 RTT per page, with zero session `BEGIN`/`ROLLBACK` overhead).

## Chart & metrics

![Keyset pagination benchmark chart](../assets/art/diagrams/bench-keyset-pagination.svg)

<!-- dorm:bench keyset_pagination -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **10** | **25.1M** (14.8M + 10.3M) | 68.8 KiB | 0.49 ms | 822 B / 37.6 KiB | 6.79 ms |
| SQLDataclass | **10** | **34.4M** (24.9M + 9.5M) | 341.0 KiB | 0.35 ms | 842 B / 36.0 KiB | 6.62 ms |
| Iceaxe | **10** | **35.2M** (23.3M + 12.0M) | 348.1 KiB | 0.58 ms | 870 B / 36.0 KiB | 6.26 ms |
| SQLAlchemy 2 | **10** | **41.3M** (31.3M + 9.9M) | 434.7 KiB | 0.33 ms | 842 B / 36.0 KiB | 7.87 ms |
| SQLModel | **10** | **42.3M** (33.4M + 8.9M) | 421.4 KiB | 0.34 ms | 842 B / 36.0 KiB | 7.65 ms |
| Django ORM | **10** | **53.1M** (38.9M + 14.3M) | 109.4 KiB | 0.32 ms | 4.4 KiB / 40.1 KiB | 9.60 ms |
| Oxyde | **20** | **45.3M** (27.5M + 17.8M) | 363.8 KiB | 0.54 ms | 964 B / 38.0 KiB | 7.55 ms |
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
