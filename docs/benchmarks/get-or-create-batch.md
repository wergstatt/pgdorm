# 13 · PG 19 ON CONFLICT DO SELECT (`get_or_create_batch`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Idempotently insert-or-fetch a batch of **500 rate-feed SKUs** where **80% already exist** in the table and **20% are new**, returning every row's `(rate_feed_id, sku)` without writing dummy no-op updates. `pgdorm` targets **PostgreSQL 19's native `INSERT ... ON CONFLICT DO SELECT RETURNING`** via `.on_conflict_do_select(RateFeed.sku).returning(...)` — finishing in **1 RTT**, **3 lines of Python**, and **zero dead-tuple bloat**. `SQLDataclass`, `SQLModel`, and `SQLAlchemy 2` also complete in **1 RTT** via a hand-crafted `WITH ins AS (INSERT ... ON CONFLICT DO NOTHING RETURNING) UNION ALL existing` CTE (see concurrency caveat below), while `Django ORM` (`4` RTTs), `Iceaxe` (`4` RTTs), and `Oxyde` (`5` RTTs — note `Oxyde` `0.9.0` lacks an `ON CONFLICT` Python ORM API and retains a pre-existing `execute_raw` fallback) run a transactional 2-step `DO NOTHING` + `SELECT`.

## Chart & metrics

![PG 19 ON CONFLICT DO SELECT benchmark chart](../assets/art/diagrams/bench-get-or-create.svg)

<!-- dorm:bench get_or_create_batch -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **50.8M** (16.1M + 34.7M) | 178.0 KiB | 4.29 ms | 25.9 KiB / 16.2 KiB | 6.69 ms |
| SQLDataclass | **1** | **54.6M** (18.1M + 36.4M) | 429.8 KiB | 4.28 ms | 26.9 KiB / 16.1 KiB | 7.13 ms |
| SQLModel | **1** | **55.2M** (18.5M + 36.7M) | 435.0 KiB | 4.14 ms | 26.9 KiB / 16.1 KiB | 7.55 ms |
| SQLAlchemy 2 | **1** | **55.9M** (18.4M + 37.4M) | 433.9 KiB | 4.21 ms | 26.9 KiB / 16.1 KiB | 7.52 ms |
| Django ORM | **4** | **155.4M** (94.4M + 61.0M) | 395.6 KiB | 7.30 ms | 31.8 KiB / 14.8 KiB | 16.49 ms |
| Iceaxe | **4** | **192.1M** (136.8M + 55.3M) | 617.5 KiB | 5.43 ms | 59.1 KiB / 26.4 KiB | 18.41 ms |
| Oxyde | **5** | **73.8M** (23.3M + 50.6M) | 338.6 KiB | 4.19 ms | 30.6 KiB / 16.2 KiB | 9.84 ms |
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
| SQLAlchemy 2 | Tuned (ranked) | **1** | **55.9M** (18.4M + 37.4M) | 433.9 KiB | 7.52 ms | — | — |
| SQLAlchemy 2 | Everyday ORM | 4 | **397.4M** (351.8M + 45.5M) | 1.46 MiB | 34.37 ms | 22 | [Docs](https://docs.sqlalchemy.org/en/20/dialects/postgresql.html#insert-on-conflict-upsert) |
| Django ORM | Tuned (ranked) | **4** | **155.4M** (94.4M + 61.0M) | 395.6 KiB | 16.49 ms | — | — |
| Django ORM | Everyday ORM | 4 | **155.7M** (94.4M + 61.2M) | 351.9 KiB | 16.98 ms | 16 | [Docs](https://docs.djangoproject.com/en/stable/ref/models/querysets/#bulk-create) |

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
