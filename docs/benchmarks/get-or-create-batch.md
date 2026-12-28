# 13 · PG 19 ON CONFLICT DO SELECT (`get_or_create_batch`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Idempotently insert-or-fetch a batch of **500 rate-feed SKUs** where **80% already exist** in the table and **20% are new**, returning every row's `(rate_feed_id, sku)` without writing dummy no-op updates. `pgdorm` targets **PostgreSQL 19's native `INSERT ... ON CONFLICT DO SELECT RETURNING`** via `.on_conflict_do_select(RateFeed.sku).returning(...)` — finishing in **1 RTT**, **3 lines of Python**, and **zero dead-tuple bloat**. Peer ORMs must run a transactional 2-step `INSERT ... ON CONFLICT DO NOTHING` followed by `SELECT ... WHERE sku IN (...)` across **4–6 RTTs**.

## Chart & metrics

![PG 19 ON CONFLICT DO SELECT benchmark chart](../assets/art/diagrams/bench-get-or-create.svg)

<!-- dorm:bench get_or_create_batch -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **51.0M** (16.3M + 34.7M) | 179.2 KiB | 4.17 ms | 25.9 KiB / 16.2 KiB | 6.79 ms |
| SQLModel | **4** | **102.4M** (45.3M + 57.1M) | 621.3 KiB | 5.07 ms | 60.5 KiB / 26.4 KiB | 13.41 ms |
| SQLDataclass | **4** | **102.9M** (45.8M + 57.1M) | 616.5 KiB | 5.74 ms | 60.5 KiB / 26.4 KiB | 13.94 ms |
| SQLAlchemy 2 | **4** | **103.0M** (45.3M + 57.8M) | 598.2 KiB | 5.21 ms | 60.5 KiB / 26.4 KiB | 13.43 ms |
| Django ORM | **4** | **162.0M** (95.4M + 66.6M) | 371.9 KiB | 7.43 ms | 25.9 KiB / 14.8 KiB | 17.01 ms |
| Iceaxe | **4** | **191.4M** (136.2M + 55.2M) | 622.6 KiB | 5.18 ms | 59.1 KiB / 26.4 KiB | 18.16 ms |
| Oxyde | **5** | **74.0M** (23.3M + 50.7M) | 338.6 KiB | 4.22 ms | 30.6 KiB / 16.2 KiB | 9.79 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: PostgreSQL 19 `ON CONFLICT DO SELECT` — zero dead tuples, 1 RTT**
>
> Before PostgreSQL 19, bulk `get_or_create` forced an ugly dilemma: either issue a dummy `DO UPDATE SET sku = EXCLUDED.sku` (rewriting 80% of existing heap tuples, churning WAL, and firing `UPDATE` triggers) or split the operation into `DO NOTHING` + a follow-up `SELECT` across 4–6 round trips. Because `pgdorm` commits 100% to modern PostgreSQL, `on_conflict_do_select()` ships as a first-class typed primitive — retiring the **fewest PostgreSQL server instructions**, using the **lowest peak Python heap**, and completing in **1 RTT** across all 7 Python ORMs.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code get_or_create_batch -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.133.0` (psycopg[binary] (libpq)) · **1 RTT** · **16.3M** instr · 6.79 ms · [`pg_native_pgdorm.py`](../../bench/adapters/pg_native_pgdorm.py)

```python title="bench/adapters/pg_native_pgdorm.py"
async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
    from bench.adapters.pgdorm_adapter import RateFeed

    assert self._pool is not None
    rows = await self._pool.all(
        pgd.insert_many(RateFeed, batch, by_name=True)
        .on_conflict_do_select(RateFeed.sku)
        .returning(RateFeed.rate_feed_id, RateFeed.sku)
    )
    return [(int(rid), str(sku)) for rid, sku in rows]
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (asyncpg) · **4 RTTs** · **45.8M** instr · 13.94 ms · [`pg_native_sqldataclass.py`](../../bench/adapters/pg_native_sqldataclass.py)

```python title="bench/adapters/pg_native_sqldataclass.py"
async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
    assert self._engine is not None
    dicts = [
        {"sku": r.sku, "label": r.label, "rate": r.rate, "active": r.active} for r in batch
    ]
    skus = [r.sku for r in batch]
    tbl = self._feed_item_tbl
    async with self._engine.begin() as conn:
        await conn.execute(
            pg_insert(tbl).on_conflict_do_nothing(index_elements=["sku"]),
            dicts,
        )
        rows = (
            await conn.execute(
                sa.select(tbl.c.rate_feed_id, tbl.c.sku).where(tbl.c.sku.in_(skus))
            )
        ).all()
    return [(int(rid), str(sku)) for rid, sku in rows]
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **5 RTTs** · **23.3M** instr · 9.79 ms · [`pg_native_oxyde.py`](../../bench/adapters/pg_native_oxyde.py)

```python title="bench/adapters/pg_native_oxyde.py"
async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
    skus = [r.sku for r in batch]
    chunk_size = _PG_MAX_PARAMS // 4
    async with atomic():
        for i in range(0, len(batch), chunk_size):
            chunk = batch[i : i + chunk_size]
            params: list[Any] = []
            for r in chunk:
                params.extend((r.sku, r.label, r.rate, r.active))
            await execute_raw(_build_conflict_insert_sql(len(chunk)), params)
        rows = await (
            self._feed_item_cls.objects.filter(sku__in=skus)
            .values_list("rate_feed_id", "sku")
            .all()
        )
    return [(int(rid), str(sku)) for rid, sku in rows]
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **4 RTTs** · **136.2M** instr · 18.16 ms · [`pg_native_iceaxe.py`](../../bench/adapters/pg_native_iceaxe.py)

```python title="bench/adapters/pg_native_iceaxe.py"
async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
    assert self._conn is not None
    cls: Any = self._feed_item_cls
    objs = [cls(sku=r.sku, label=r.label, rate=r.rate, active=r.active) for r in batch]
    skus = [r.sku for r in batch]
    async with self._conn.transaction():
        await self._conn.upsert(objs, conflict_fields=(cls.sku,), update_fields=None)
        rows = await self._conn.exec(
            select((cls.rate_feed_id, cls.sku)).where(cls.sku.in_(skus))
        )
    return [(int(rid), str(sku)) for rid, sku in rows]
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **4 RTTs** · **45.3M** instr · 13.43 ms · [`pg_native_sa.py`](../../bench/adapters/pg_native_sa.py)

```python title="bench/adapters/pg_native_sa.py"
async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
    assert self._session_factory is not None
    dicts = [
        {"sku": r.sku, "label": r.label, "rate": r.rate, "active": r.active} for r in batch
    ]
    skus = [r.sku for r in batch]
    tbl = self._feed_item_cls.__table__
    async with self._session_factory() as s, s.begin():
        await s.execute(
            pg_insert(tbl).on_conflict_do_nothing(index_elements=["sku"]),
            dicts,
        )
        rows = (
            await s.execute(select(tbl.c.rate_feed_id, tbl.c.sku).where(tbl.c.sku.in_(skus)))
        ).all()
    return [(int(rid), str(sku)) for rid, sku in rows]
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **45.3M** instr · 13.41 ms · [`pg_native_sqlmodel.py`](../../bench/adapters/pg_native_sqlmodel.py)

```python title="bench/adapters/pg_native_sqlmodel.py"
async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
    assert self._session_factory is not None
    dicts = [
        {"sku": r.sku, "label": r.label, "rate": r.rate, "active": r.active} for r in batch
    ]
    skus = [r.sku for r in batch]
    tbl = self._feed_item_cls.__table__
    async with self._session_factory() as s, s.begin():
        await s.execute(
            pg_insert(tbl).on_conflict_do_nothing(index_elements=["sku"]),
            dicts,
        )
        rows = (
            await s.execute(sa.select(tbl.c.rate_feed_id, tbl.c.sku).where(tbl.c.sku.in_(skus)))
        ).all()
    return [(int(rid), str(sku)) for rid, sku in rows]
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **4 RTTs** · **95.4M** instr · 17.01 ms · [`pg_native_django.py`](../../bench/adapters/pg_native_django.py)

```python title="bench/adapters/pg_native_django.py"
async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
    assert self._FeedItem is not None
    objs = [
        self._FeedItem(sku=r.sku, label=r.label, rate=r.rate, active=r.active) for r in batch
    ]
    skus = [r.sku for r in batch]
    with transaction.atomic():
        self._FeedItem.objects.bulk_create(objs, ignore_conflicts=True)
        rows = list(
            self._FeedItem.objects.filter(sku__in=skus).values_list("rate_feed_id", "sku")
        )
    return [(int(rid), str(sku)) for rid, sku in rows]
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 12 · Nightly Merge](staging-merge.md) | [14 · Multi-Tenant RLS →](rls-tenant-query.md) |
<!-- /dorm:nav -->
