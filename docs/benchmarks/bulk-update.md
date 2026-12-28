# 3 · Bulk Update (`bulk_update`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Update **2,000 existing rows by primary key** (`label`, `rate`, `active` on `rate_feed`) in a single bulk operation. `pgdorm` emits a single constant-shape PostgreSQL `UPDATE ... FROM unnest($1::bigint[], $2::text[], $3::numeric[], $4::bool[])` via `pgd.update_many(RateFeed, updates, fields=..., by_name=True)` — completing in **1 RTT** with **1 SQL shape** regardless of batch size. Peer ORMs run pipelined `executemany` parameter batches or chunked `CASE WHEN` `bulk_update()` statements across **3–6 RTTs**.

## Chart & metrics

![Bulk update UNNEST benchmark chart](../assets/art/diagrams/bench-bulk-update.svg)

<!-- dorm:bench bulk_update -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **279.9M** (148.5M + 131.4M) | 875.7 KiB | 11.12 ms | 68.0 KiB / 33 B | 21.72 ms |
| SQLDataclass | **3** | **385.3M** (105.8M + 279.5M) | 1.19 MiB | 24.18 ms | 207.9 KiB / 37.1 KiB | 47.92 ms |
| SQLAlchemy 2 | **3** | **444.7M** (164.4M + 280.3M) | 2.80 MiB | 23.51 ms | 207.9 KiB / 37.1 KiB | 51.15 ms |
| SQLModel | **3** | **447.2M** (163.8M + 283.4M) | 2.80 MiB | 23.91 ms | 207.9 KiB / 37.1 KiB | 51.70 ms |
| Oxyde | **4** | **868.2M** (248.1M + 620.2M) | 4.58 MiB | 62.76 ms | 176.7 KiB / 74 B | 96.71 ms |
| Iceaxe | **4** | **918.8M** (625.6M + 293.3M) | 3.01 MiB | 25.59 ms | 208.0 KiB / 184.5 KiB | 83.50 ms |
| Django ORM | **6** | **5.16B** (4.74B + 416.9M) | 10.66 MiB | 41.10 ms | 341.4 KiB / 123 B | 417.2 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Constant-shape `UPDATE ... FROM UNNEST` vs per-row statement framing**
>
> Instead of shipping 2,000 separate parameter sets over `executemany` or generating huge `CASE WHEN pk = ...` SQL strings that churn `pg_stat_statements`, `pgd.update_many()` sends four columnar arrays in **1 single wire round trip** (`autocommit=True` pipeline) and joins them inside PostgreSQL via `UNNEST(...)`.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code bulk_update -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.133.0` (psycopg[binary] (libpq)) · **1 RTT** · **148.5M** instr · 21.72 ms · [`pg_native_pgdorm.py`](../../bench/adapters/pg_native_pgdorm.py)

```python title="bench/adapters/pg_native_pgdorm.py"
async def bulk_update_feed_items(self, updates: list[FeedUpdateInput]) -> int:
    from bench.adapters.pgdorm_adapter import RateFeed

    assert self._pool is not None
    return await self._pool.execute(
        pgd.update_many(
            RateFeed,
            updates,
            fields=(RateFeed.label, RateFeed.rate, RateFeed.active),
            by_name=True,
        )
    )
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (asyncpg) · **3 RTTs** · **105.8M** instr · 47.92 ms · [`pg_native_sqldataclass.py`](../../bench/adapters/pg_native_sqldataclass.py)

```python title="bench/adapters/pg_native_sqldataclass.py"
async def bulk_update_feed_items(self, updates: list[FeedUpdateInput]) -> int:
    assert self._engine is not None
    tf = self._feed_item_tbl
    params = [
        {"b_id": u.rate_feed_id, "label": u.label, "rate": u.rate, "active": u.active}
        for u in updates
    ]
    async with self._engine.begin() as conn:
        await conn.execute(
            update(tf)
            .where(tf.c.rate_feed_id == sa.bindparam("b_id"))
            .values(
                label=sa.bindparam("label"),
                rate=sa.bindparam("rate"),
                active=sa.bindparam("active"),
            ),
            params,
        )
    return len(updates)
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **4 RTTs** · **248.1M** instr · 96.71 ms · [`pg_native_oxyde.py`](../../bench/adapters/pg_native_oxyde.py)

```python title="bench/adapters/pg_native_oxyde.py"
async def bulk_update_feed_items(self, updates: list[FeedUpdateInput]) -> int:
    objs = [
        self._feed_item_cls(
            rate_feed_id=u.rate_feed_id,
            sku="",
            label=u.label,
            rate=u.rate,
            active=u.active,
        )
        for u in updates
    ]
    async with atomic():
        await self._feed_item_cls.objects.bulk_update(objs, ["label", "rate", "active"])
    return len(updates)
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **4 RTTs** · **625.6M** instr · 83.50 ms · [`pg_native_iceaxe.py`](../../bench/adapters/pg_native_iceaxe.py)

```python title="bench/adapters/pg_native_iceaxe.py"
async def bulk_update_feed_items(self, updates: list[FeedUpdateInput]) -> int:
    assert self._conn is not None
    async with self._conn.transaction():
        existing = {
            int(item.rate_feed_id or 0): item
            for item in await self._conn.exec(select(self._feed_item_cls))
        }
        to_update = []
        for u in updates:
            obj = existing[u.rate_feed_id]
            obj.label = u.label
            obj.rate = u.rate
            obj.active = u.active
            to_update.append(obj)
        await self._conn.update(to_update)
    return len(updates)
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **3 RTTs** · **164.4M** instr · 51.15 ms · [`pg_native_sa.py`](../../bench/adapters/pg_native_sa.py)

```python title="bench/adapters/pg_native_sa.py"
async def bulk_update_feed_items(self, updates: list[FeedUpdateInput]) -> int:
    assert self._session_factory is not None
    dicts = [
        {
            "rate_feed_id": u.rate_feed_id,
            "label": u.label,
            "rate": u.rate,
            "active": u.active,
        }
        for u in updates
    ]
    async with self._session_factory() as s, s.begin():
        await s.execute(update(self._feed_item_cls), dicts)
    return len(updates)
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **3 RTTs** · **163.8M** instr · 51.70 ms · [`pg_native_sqlmodel.py`](../../bench/adapters/pg_native_sqlmodel.py)

```python title="bench/adapters/pg_native_sqlmodel.py"
async def bulk_update_feed_items(self, updates: list[FeedUpdateInput]) -> int:
    assert self._session_factory is not None
    dicts = [
        {
            "rate_feed_id": u.rate_feed_id,
            "label": u.label,
            "rate": u.rate,
            "active": u.active,
        }
        for u in updates
    ]
    async with self._session_factory() as s, s.begin():
        await s.execute(update(self._feed_item_cls), dicts)
    return len(updates)
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **6 RTTs** · **4.74B** instr · 417.2 ms · [`pg_native_django.py`](../../bench/adapters/pg_native_django.py)

```python title="bench/adapters/pg_native_django.py"
async def bulk_update_feed_items(self, updates: list[FeedUpdateInput]) -> int:
    assert self._FeedItem is not None
    objs = [
        self._FeedItem(
            rate_feed_id=u.rate_feed_id,
            label=u.label,
            rate=u.rate,
            active=u.active,
        )
        for u in updates
    ]
    with transaction.atomic():
        self._FeedItem.objects.bulk_update(objs, ["label", "rate", "active"], batch_size=500)
    return len(updates)
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 2 · Bulk Insert](bulk-insert.md) | [4 · OLTP Read →](bulk-read-oltp.md) |
<!-- /dorm:nav -->
