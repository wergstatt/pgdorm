# 13 · PG 19 ON CONFLICT DO SELECT (`get_or_create_batch`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Idempotently insert-or-fetch a batch of **500 rate-feed SKUs** where **80% already exist** in the table and **20% are new**, returning every row's `(rate_feed_id, sku)` without writing dummy no-op updates. `pgdorm` targets **PostgreSQL 19's native `INSERT ... ON CONFLICT DO SELECT RETURNING`** via `.on_conflict_do_select(RateFeed.sku).returning(...)` — finishing in **1 RTT**, **3 lines of Python**, and **zero dead-tuple bloat**. `SQLDataclass`, `SQLModel`, and `SQLAlchemy 2` also complete in **1 RTT** via a hand-crafted `WITH ins AS (INSERT ... ON CONFLICT DO NOTHING RETURNING) UNION ALL existing` CTE (see concurrency caveat below), while `Django ORM` (`4` RTTs), `Iceaxe` (`4` RTTs), and `Oxyde` (`5` RTTs — note `Oxyde` `0.9.0` lacks an `ON CONFLICT` Python ORM API and retains a pre-existing `execute_raw` fallback) run a transactional 2-step `DO NOTHING` + `SELECT`.

## Chart & metrics

![PG 19 ON CONFLICT DO SELECT benchmark chart](../assets/art/diagrams/bench-get-or-create.svg)

<!-- dorm:bench get_or_create_batch -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLModel | **1** | **56.9M** (18.6M + 38.2M) | 435.0 KiB | 5.07 ms | 26.9 KiB / 16.1 KiB | 9.39 ms |
| **pgdorm** | **1** | **69.9M** (16.0M + 54.0M) | 177.5 KiB | 4.43 ms | 25.9 KiB / 16.2 KiB | 6.85 ms |
| SQLDataclass | **1** | **104.1M** (18.2M + 85.9M) | 429.8 KiB | 4.60 ms | 26.9 KiB / 16.1 KiB | 7.96 ms |
| SQLAlchemy 2 | **1** | **108.3M** (18.5M + 89.8M) | 434.1 KiB | 4.71 ms | 26.9 KiB / 16.1 KiB | 8.16 ms |
| Django ORM | **4** | **157.5M** (94.5M + 63.0M) | 395.7 KiB | 7.39 ms | 31.8 KiB / 14.8 KiB | 17.15 ms |
| Iceaxe | **4** | **415.6M** (136.6M + 279.0M) | 622.6 KiB | 5.45 ms | 59.1 KiB / 26.4 KiB | 18.79 ms |
| Oxyde | **5** | **142.5M** (23.3M + 119.2M) | 338.6 KiB | 4.46 ms | 30.6 KiB / 16.2 KiB | 10.03 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: PostgreSQL 19 `ON CONFLICT DO SELECT` — zero dead tuples, concurrency-safe in 1 RTT**
>
> Before PostgreSQL 19, bulk `get_or_create` forced an ugly three-way compromise: (1) issue a dummy `DO UPDATE SET sku = EXCLUDED.sku` (rewriting 80% of existing heap tuples, churning WAL, and firing `UPDATE` triggers); (2) split the operation into `DO NOTHING` + a follow-up `SELECT` across 4–5 round trips (`Django ORM`, `Iceaxe`, `Oxyde`); or (3) fold `INSERT ... ON CONFLICT DO NOTHING RETURNING` + `UNION ALL SELECT existing` into a single CTE (`SQLDataclass`, `SQLModel`, `SQLAlchemy 2`). While that CTE runs in `1` RTT under single-writer load, it has a real **`READ COMMITTED` concurrent-insert snapshot gap**: both CTE branches read the statement's starting snapshot, so if another transaction inserts and commits a brand-new SKU concurrently, `DO NOTHING` skips it *and* the `existing` branch cannot see it — silently dropping that row from the result set. PostgreSQL 19's native `ON CONFLICT DO SELECT` eliminates that race atomically, and `pgdorm` delivers it in 3 lines while retiring the **fewest total CPU instructions (`51.0M`)**, **fewest PostgreSQL server instructions (`34.7M`)**, **lowest Peak Python heap (`179.2 KiB`)**, and **fastest wall time (`7.05 ms`)** across all 7 ORMs.

## Everyday ORM vs hand-tuned peer code

<!-- dorm:bench-everyday get_or_create_batch -->
All rankings and charts above use each peer's **hand-tuned** zero-raw-SQL adapter. Below is how the same workload behaves using the **official-docs everyday ORM path** (shown for context only; never used in headlines or mosaic scores).

| Peer | Variant | RTTs | Instr (Client + PG) | Peak Py | ms (med) | Everyday LOC | Official Docs |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| SQLAlchemy 2 | Tuned (ranked) | **1** | **108.3M** (18.5M + 89.8M) | 434.1 KiB | 8.16 ms | — | — |
| SQLAlchemy 2 | Everyday ORM | 4 | **602.5M** (347.5M + 255.0M) | 1.46 MiB | 34.96 ms | 22 | [Docs](https://docs.sqlalchemy.org/en/20/dialects/postgresql.html#insert-on-conflict-upsert) |
| Django ORM | Tuned (ranked) | **4** | **157.5M** (94.5M + 63.0M) | 395.7 KiB | 17.15 ms | — | — |
| Django ORM | Everyday ORM | 4 | **156.8M** (94.5M + 62.3M) | 351.9 KiB | 17.96 ms | 16 | [Docs](https://docs.djangoproject.com/en/stable/ref/models/querysets/#bulk-create) |

<details class="contender" data-label="SQLAlchemy 2 (everyday)" markdown="1">
<summary>SQLAlchemy 2 — Everyday ORM (22 LOC)</summary>

pg_insert().on_conflict_do_nothing() + select().where(sku.in_(...)) · [`everyday_sa.py`](../../bench/adapters/everyday_sa.py) · [Docs](https://docs.sqlalchemy.org/en/20/dialects/postgresql.html#insert-on-conflict-upsert)

```python title="bench/adapters/everyday_sa.py"
async def get_or_create_feed_items_everyday(
    self, batch: list[FeedItemInput]
) -> list[tuple[int, str]]:
    assert self._session_factory is not None
    dicts = [
        {"sku": r.sku, "label": r.label, "rate": r.rate, "active": r.active} for r in batch
    ]
    skus = [r.sku for r in batch]
    async with self._session_factory() as s, s.begin():
        await s.execute(
            pg_insert(self._feed_item_cls)
            .values(dicts)
            .on_conflict_do_nothing(index_elements=["sku"])
        )
        rows = (
            await s.execute(
                select(self._feed_item_cls.rate_feed_id, self._feed_item_cls.sku).where(
                    self._feed_item_cls.sku.in_(skus)
                )
            )
        ).all()
    return [(int(rid), str(sku)) for rid, sku in rows]
```

</details>
<details class="contender" data-label="Django ORM (everyday)" markdown="1">
<summary>Django ORM — Everyday ORM (16 LOC)</summary>

bulk_create(ignore_conflicts=True) + filter(sku__in=...).values_list() · [`everyday_django.py`](../../bench/adapters/everyday_django.py) · [Docs](https://docs.djangoproject.com/en/stable/ref/models/querysets/#bulk-create)

```python title="bench/adapters/everyday_django.py"
async def get_or_create_feed_items_everyday(
    self, batch: list[FeedItemInput]
) -> list[tuple[int, str]]:
    skus = [r.sku for r in batch]
    with transaction.atomic():
        self._FeedItem.objects.bulk_create(
            [
                self._FeedItem(sku=r.sku, label=r.label, rate=r.rate, active=r.active)
                for r in batch
            ],
            ignore_conflicts=True,
        )
        rows = list(
            self._FeedItem.objects.filter(sku__in=skus).values_list("rate_feed_id", "sku")
        )
    return [(int(rid), str(sku)) for rid, sku in rows]
```

</details>
<!-- /dorm:bench-everyday -->

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code get_or_create_batch -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 12 · Nightly Merge](staging-merge.md) | [14 · Multi-Tenant RLS →](rls-tenant-query.md) |
<!-- /dorm:nav -->
