# 3 · Bulk Update (`bulk_update`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Update **2,000 existing rows by primary key** (`label`, `rate`, `active` on `rate_feed`) in a single bulk operation. `pgdorm` emits a single constant-shape PostgreSQL `UPDATE ... FROM unnest($1::bigint[], $2::text[], $3::numeric[], $4::bool[])` via `pgd.update_many(RateFeed, updates, fields=..., by_name=True)` — completing in **1 RTT** with **1 SQL shape** regardless of batch size. `SQLAlchemy 2`, `SQLModel`, and `SQLDataclass` express the same 1-RTT `UPDATE ... FROM func.unnest(...)` join in typed Core (`187.6M–188.1M` total instr vs `pgdorm`'s `192.5M`), while `Iceaxe` (`3` RTTs), `Oxyde` (`4` RTTs), and `Django ORM` (`6` RTTs, chunked `CASE WHEN` `bulk_update()`) pay 3–6 RTTs and 3.8×–27× more total CPU.

## Chart & metrics

![Bulk update UNNEST benchmark chart](../assets/art/diagrams/bench-bulk-update.svg)

<!-- dorm:bench bulk_update -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLModel | **1** | **190.1M** (55.4M + 134.7M) | 513.1 KiB | 16.60 ms | 106.5 KiB / 28 B | 25.20 ms |
| **pgdorm** | **1** | **193.0M** (60.7M + 132.3M) | 718.2 KiB | 10.80 ms | 106.5 KiB / 33 B | 18.59 ms |
| SQLAlchemy 2 | **1** | **302.2M** (55.3M + 246.9M) | 512.0 KiB | 10.93 ms | 106.5 KiB / 28 B | 18.25 ms |
| SQLDataclass | **1** | **317.5M** (55.4M + 262.1M) | 507.9 KiB | 12.40 ms | 106.5 KiB / 28 B | 19.92 ms |
| Iceaxe | **3** | **2.25B** (614.8M + 1.63B) | 2.82 MiB | 28.88 ms | 207.9 KiB / 37.1 KiB | 85.96 ms |
| Oxyde | **4** | **1.55B** (251.4M + 1.30B) | 4.58 MiB | 60.59 ms | 176.7 KiB / 74 B | 97.37 ms |
| Django ORM | **6** | **5.97B** (4.74B + 1.24B) | 10.83 MiB | 33.63 ms | 520.6 KiB / 183 B | 430.0 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Constant-shape `UPDATE ... FROM UNNEST` vs per-row statement framing**
>
> Instead of shipping 2,000 separate parameter sets over `executemany` (`Iceaxe`, `Oxyde`) or generating huge `CASE WHEN pk = ...` SQL strings (`Django ORM`) that churn `pg_stat_statements`, `pgd.update_many()` sends four columnar arrays in **1 single wire round trip** (`autocommit=True` pipeline) and joins them inside PostgreSQL via `UNNEST(...)` — delivering the same 1-RTT plan as hand-wired SQLAlchemy Core `func.unnest()` without manual `table_valued().render_derived()` boilerplate.

## Everyday ORM vs hand-tuned peer code

<!-- dorm:bench-everyday bulk_update -->
All rankings and charts above use each peer's **hand-tuned** zero-raw-SQL adapter. Below is how the same workload behaves using the **official-docs everyday ORM path** (shown for context only; never used in headlines or mosaic scores).

| Peer | Variant | RTTs | Instr (Client + PG) | Peak Py | ms (med) | Everyday LOC | Official Docs |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| SQLAlchemy 2 | Tuned (ranked) | **1** | **302.2M** (55.3M + 246.9M) | 512.0 KiB | 18.25 ms | — | — |
| SQLAlchemy 2 | Everyday ORM | 3 | **745.4M** (158.0M + 587.5M) | 2.80 MiB | 50.66 ms | 14 | [Docs](https://docs.sqlalchemy.org/en/20/orm/queryguide/dml.html#orm-bulk-update-by-primary-key) |
| Django ORM | Tuned (ranked) | **6** | **5.97B** (4.74B + 1.24B) | 10.83 MiB | 430.0 ms | — | — |
| Django ORM | Everyday ORM | 6 | **5.80B** (4.73B + 1.06B) | 10.83 MiB | 413.3 ms | 7 | [Docs](https://docs.djangoproject.com/en/stable/ref/models/querysets/#bulk-update) |

<details class="contender" data-label="SQLAlchemy 2 (everyday)" markdown="1">
<summary>SQLAlchemy 2 — Everyday ORM (14 LOC)</summary>

session.execute(update(FeedItem), dicts) bulk UPDATE by primary key · [`everyday_sa.py`](../../bench/adapters/everyday_sa.py) · [Docs](https://docs.sqlalchemy.org/en/20/orm/queryguide/dml.html#orm-bulk-update-by-primary-key)

```python title="bench/adapters/everyday_sa.py"
async def bulk_update_feed_items_everyday(self, updates: list[FeedUpdateInput]) -> int:
    assert self._session_factory is not None
    payload = [
        {
            "rate_feed_id": u.rate_feed_id,
            "label": u.label,
            "rate": u.rate,
            "active": u.active,
        }
        for u in updates
    ]
    async with self._session_factory() as s, s.begin():
        await s.execute(update(self._feed_item_cls), payload)
    return len(updates)
```

</details>
<details class="contender" data-label="Django ORM (everyday)" markdown="1">
<summary>Django ORM — Everyday ORM (7 LOC)</summary>

FeedItem.objects.bulk_update(objs, fields, batch_size=500) · [`everyday_django.py`](../../bench/adapters/everyday_django.py) · [Docs](https://docs.djangoproject.com/en/stable/ref/models/querysets/#bulk-update)

```python title="bench/adapters/everyday_django.py"
async def bulk_update_feed_items_everyday(self, updates: list[FeedUpdateInput]) -> int:
    objs = [
        self._FeedItem(rate_feed_id=u.rate_feed_id, label=u.label, rate=u.rate, active=u.active)
        for u in updates
    ]
    self._FeedItem.objects.bulk_update(objs, ["label", "rate", "active"], batch_size=500)
    return len(updates)
```

</details>
<!-- /dorm:bench-everyday -->

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code bulk_update -->
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 2 · Bulk Insert](bulk-insert.md) | [4 · OLTP Read →](bulk-read-oltp.md) |
<!-- /dorm:nav -->
