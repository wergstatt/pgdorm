# 7 · Nightly Feed Merge (`staging_merge`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 13 · The Nightly Feed](../story/13_staging_and_merge_import.md)

Synchronize a **2,000-row partner feed** (1,000 rate updates + 1,000 new SKUs) against 2,000 existing rows, returning the exact audit delta `(action, sku, old_rate, new_rate)` for every touched row. `pgdorm` fuses `BEGIN`, `CREATE TEMP TABLE (ON COMMIT DROP)`, `UNNEST`, index creation, `ANALYZE`, `MERGE … RETURNING merge_action(), sku, old.rate, new.rate`, and `COMMIT` into **1 single round trip**. Peer ORMs run their idiomatic transactional select → diff → bulk update/upsert/insert workflow.

## Chart & metrics

![Nightly feed merge CPU instructions and RTTs chart](../assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **213.9M** (47.3M + 166.6M) | 891.5 KiB | 13.32 ms | 127.9 KiB / 107.8 KiB | 20.86 ms |
| SQLAlchemy 2 | **5** | **532.3M** (304.3M + 228.1M) | 3.94 MiB | 15.84 ms | 259.7 KiB / 112.3 KiB | 53.42 ms |
| SQLModel | **5** | **545.9M** (318.6M + 227.4M) | 4.15 MiB | 15.93 ms | 259.7 KiB / 112.3 KiB | 54.77 ms |
| Peewee | **7** | **851.6M** (648.4M + 203.2M) | 3.33 MiB | 14.54 ms | 304.9 KiB / 82.1 KiB | 69.70 ms |
| Piccolo ORM | **6** | **1.08B** (759.4M + 317.6M) | 2.64 MiB | 27.02 ms | 240.6 KiB / 141.8 KiB | 90.70 ms |
| Tortoise ORM | **7** | **1.13B** (796.2M + 338.5M) | 3.89 MiB | 15.66 ms | 476.8 KiB / 147.6 KiB | 96.21 ms |
| SQLDataclass | **4** | **1.51B** (1.24B + 267.9M) | 8.04 MiB | 11.31 ms | 325.9 KiB / 30.2 KiB | 110.2 ms |
| Django ORM | **6** | **2.88B** (2.61B + 273.3M) | 8.00 MiB | 17.67 ms | 297.3 KiB / 82.0 KiB | 227.4 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why `MERGE … RETURNING OLD/NEW` beats client-side diffing**
>
> Computing before/after audit deltas in Python forces a full `SELECT` of existing rows, an in-memory dictionary diff, separate `UPDATE` and `INSERT` batches, and 5–7 round trips under a write lock. Pushing the entire staged merge into one PostgreSQL pipeline keeps the lock window minimal and returns exact `OLD` / `NEW` values directly from the database.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code staging_merge -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.10.0` (pgdorm-wire (Rust)) · **1 RTT** · **47.3M** instr · 20.86 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
_MERGE_FEED_STMT = (
    pg.merge(BenchFeedItem)
    .using(BenchFeedStage)
    .on(BenchFeedItem.sku)
    .when_matched_update(by_name=True)
    .when_not_matched_insert(by_name=True)
    .returning(
        pg.merge_action(),
        BenchFeedItem.sku,
        pg.old(BenchFeedItem.rate),
        pg.new(BenchFeedItem.rate),
    )
)


async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
    assert self._pool is not None
    # BEGIN + CREATE TEMP TABLE (ON COMMIT DROP) + UNNEST + INDEX + ANALYZE +
    # MERGE ... RETURNING OLD/NEW + COMMIT all execute in 1 single RTT.
    async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(
            BenchFeedStage, feed, by_name=True, index_on=(BenchFeedStage.sku,), analyze=True
        )
        h_deltas = pipe.add(_MERGE_FEED_STMT)
    return [(str(a), str(sku), old, new) for a, sku, old, new in h_deltas.all()]
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **5 RTTs** · **304.3M** instr · 53.42 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
    assert self._session_factory is not None
    skus = [r.sku for r in feed]
    deltas: list[MergeDelta] = []
    to_update: list[dict[str, Any]] = []
    to_insert: list[dict[str, Any]] = []

    async with self._session_factory() as s, s.begin():
        existing = {
            item.sku: item
            for item in (
                await s.scalars(select(_FeedItem).where(_FeedItem.sku.in_(skus)))
            ).all()
        }
        for row in feed:
            if (prev := existing.get(row.sku)) is not None:
                deltas.append(("UPDATE", row.sku, prev.rate, row.rate))
                to_update.append(
                    {
                        "bench_feed_item_id": prev.bench_feed_item_id,
                        "label": row.label,
                        "rate": row.rate,
                        "active": row.active,
                    }
                )
            else:
                deltas.append(("INSERT", row.sku, None, row.rate))
                to_insert.append(
                    {
                        "sku": row.sku,
                        "label": row.label,
                        "rate": row.rate,
                        "active": row.active,
                    }
                )
        if to_update:
            await s.execute(sa.update(_FeedItem), to_update)
        if to_insert:
            await s.execute(insert(_FeedItem), to_insert)

    return deltas
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **5 RTTs** · **318.6M** instr · 54.77 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
    assert self._session_factory is not None
    skus = [r.sku for r in feed]
    deltas: list[MergeDelta] = []
    to_update: list[dict[str, Any]] = []
    to_insert: list[dict[str, Any]] = []

    async with self._session_factory() as s, s.begin():
        existing = {
            item.sku: item
            for item in (
                await s.exec(select(_SMFeedItem).where(col(_SMFeedItem.sku).in_(skus)))
            ).all()
        }
        for row in feed:
            if (prev := existing.get(row.sku)) is not None:
                deltas.append(("UPDATE", row.sku, prev.rate, row.rate))
                to_update.append(
                    {
                        "bench_feed_item_id": prev.bench_feed_item_id,
                        "label": row.label,
                        "rate": row.rate,
                        "active": row.active,
                    }
                )
            else:
                deltas.append(("INSERT", row.sku, None, row.rate))
                to_insert.append(
                    {
                        "sku": row.sku,
                        "label": row.label,
                        "rate": row.rate,
                        "active": row.active,
                    }
                )
        if to_update:
            await s.execute(sa.update(_SMFeedItem), to_update)
        if to_insert:
            await s.execute(insert(_SMFeedItem), to_insert)

    return deltas
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (psycopg3 (sync)) · **4 RTTs** · **1.24B** instr · 110.2 ms · [`sqldataclass_adapter.py`](../../bench/adapters/sqldataclass_adapter.py)

```python title="bench/adapters/sqldataclass_adapter.py"
async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
    assert self._engine is not None
    tbl = SdFeedItem.__table__
    skus = [r.sku for r in feed]
    with self._engine.begin() as conn:
        existing = {
            row.sku: row.rate
            for row in conn.execute(
                select(tbl.c.sku, tbl.c.rate).where(tbl.c.sku.in_(skus))
            ).all()
        }
        stmt = pg_insert(tbl).values(feed_item_dicts(feed))
        stmt = stmt.on_conflict_do_update(
            index_elements=[tbl.c.sku],
            set_={"label": stmt.excluded.label, "rate": stmt.excluded.rate},
        )
        conn.execute(stmt)
    return [
        ("UPDATE" if r.sku in existing else "INSERT", r.sku, existing.get(r.sku), r.rate)
        for r in feed
    ]
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **6 RTTs** · **2.61B** instr · 227.4 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

```python title="bench/adapters/django_adapter.py"
async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
    assert self._FeedItem is not None
    skus = [r.sku for r in feed]
    deltas: list[MergeDelta] = []
    to_update: list[Any] = []
    to_insert: list[Any] = []

    with transaction.atomic():
        existing: dict[str, Any] = {
            item.sku: item for item in self._FeedItem.objects.filter(sku__in=skus)
        }
        for row in feed:
            if (prev := existing.get(row.sku)) is not None:
                deltas.append(("UPDATE", row.sku, Decimal(prev.rate), row.rate))
                prev.label = row.label
                prev.rate = row.rate
                prev.active = row.active
                to_update.append(prev)
            else:
                deltas.append(("INSERT", row.sku, None, row.rate))
                to_insert.append(
                    self._FeedItem(
                        sku=row.sku,
                        label=row.label,
                        rate=row.rate,
                        active=row.active,
                    )
                )
        if to_update:
            self._FeedItem.objects.bulk_update(
                to_update, ["label", "rate", "active"], batch_size=500
            )
        if to_insert:
            self._FeedItem.objects.bulk_create(to_insert, batch_size=1000)

    return deltas
```

</details>

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **7 RTTs** · **796.2M** instr · 96.21 ms · [`tortoise_adapter.py`](../../bench/adapters/tortoise_adapter.py)

```python title="bench/adapters/tortoise_adapter.py"
async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
    skus = [r.sku for r in feed]
    deltas: list[MergeDelta] = []
    to_update: list[_TFeedItem] = []
    to_insert: list[_TFeedItem] = []

    async with in_transaction():
        existing = {item.sku: item for item in await _TFeedItem.filter(sku__in=skus)}
        for row in feed:
            if (prev := existing.get(row.sku)) is not None:
                deltas.append(("UPDATE", row.sku, Decimal(prev.rate), row.rate))
                prev.label = row.label
                prev.rate = row.rate
                prev.active = row.active
                to_update.append(prev)
            else:
                deltas.append(("INSERT", row.sku, None, row.rate))
                to_insert.append(
                    _TFeedItem(
                        sku=row.sku,
                        label=row.label,
                        rate=row.rate,
                        active=row.active,
                    )
                )
        if to_update:
            await _TFeedItem.bulk_update(
                to_update, fields=["label", "rate", "active"], batch_size=500
            )
        if to_insert:
            await _TFeedItem.bulk_create(to_insert, batch_size=1000)

    return deltas
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **6 RTTs** · **759.4M** instr · 90.70 ms · [`piccolo_adapter.py`](../../bench/adapters/piccolo_adapter.py)

```python title="bench/adapters/piccolo_adapter.py"
async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
    assert self._engine is not None
    skus = [r.sku for r in feed]
    deltas: list[MergeDelta] = []
    upsert_objs: list[Any] = []

    async with self._engine.transaction():
        existing = {
            item.sku: item
            for item in await self._FeedItem.objects().where(self._FeedItem.sku.is_in(skus))
        }
        for row in feed:
            if (prev := existing.get(row.sku)) is not None:
                deltas.append(("UPDATE", row.sku, Decimal(prev.rate), row.rate))
            else:
                deltas.append(("INSERT", row.sku, None, row.rate))
            upsert_objs.append(
                self._FeedItem(
                    sku=row.sku,
                    label=row.label,
                    rate=row.rate,
                    active=row.active,
                )
            )
        for i in range(0, len(upsert_objs), 1000):
            await self._FeedItem.insert(*upsert_objs[i : i + 1000]).on_conflict(
                target=self._FeedItem.sku,
                action="DO UPDATE",
                values=[
                    self._FeedItem.label,
                    self._FeedItem.rate,
                    self._FeedItem.active,
                ],
            )

    return deltas
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **7 RTTs** · **648.4M** instr · 69.70 ms · [`peewee_adapter.py`](../../bench/adapters/peewee_adapter.py)

```python title="bench/adapters/peewee_adapter.py"
async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
    assert self._db is not None
    skus = [r.sku for r in feed]
    deltas: list[MergeDelta] = []
    to_update: list[_PWFeedItem] = []
    to_insert: list[dict[str, Any]] = []

    with self._db.atomic():
        existing = {
            item.sku: item for item in _PWFeedItem.select().where(_PWFeedItem.sku.in_(skus))
        }
        for row in feed:
            if (prev := existing.get(row.sku)) is not None:
                deltas.append(("UPDATE", row.sku, Decimal(prev.rate), row.rate))
                prev.label = row.label
                prev.rate = row.rate
                prev.active = row.active
                to_update.append(prev)
            else:
                deltas.append(("INSERT", row.sku, None, row.rate))
                to_insert.append(
                    {
                        "sku": row.sku,
                        "label": row.label,
                        "rate": row.rate,
                        "active": row.active,
                    }
                )
        if to_update:
            _PWFeedItem.bulk_update(
                to_update,
                fields=[_PWFeedItem.label, _PWFeedItem.rate, _PWFeedItem.active],
                batch_size=500,
            )
        if to_insert:
            for batch in pw.chunked(to_insert, 1000):
                _PWFeedItem.insert_many(batch).execute()

    return deltas
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 9 · Nested JSON API](nested-json-api.md) | [8 · Multi-Tenant RLS →](rls-tenant-query.md) |
<!-- /dorm:nav -->
