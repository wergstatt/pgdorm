# 13 · PG 19 ON CONFLICT DO SELECT (`get_or_create_batch`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Idempotently insert-or-fetch a batch of **500 rate-feed SKUs** where **80% already exist** in the table and **20% are new**, returning every row's `(rate_feed_id, sku)` without writing dummy no-op updates. `pgdorm` targets **PostgreSQL 19's native `INSERT ... ON CONFLICT DO SELECT RETURNING`** via `.on_conflict_do_select(RateFeed.sku).returning(...)` — finishing in **1 RTT**, **3 lines of Python**, and **zero dead-tuple bloat**. Peer ORMs must run a transactional 2-step `INSERT ... ON CONFLICT DO NOTHING` followed by `SELECT ... WHERE sku IN (...)` across **4–6 RTTs**.

## Chart & metrics

![PG 19 ON CONFLICT DO SELECT benchmark chart](../assets/art/diagrams/bench-get-or-create.svg)

<!-- dorm:bench get_or_create_batch -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **45.2M** (10.3M + 34.9M) | 114.1 KiB | 4.23 ms | 25.9 KiB / 16.1 KiB | 6.51 ms |
| SQLModel | **4** | **102.0M** (45.3M + 56.8M) | 599.2 KiB | 5.44 ms | 60.5 KiB / 26.4 KiB | 14.34 ms |
| SQLAlchemy 2 | **4** | **102.6M** (45.1M + 57.5M) | 650.4 KiB | 5.59 ms | 60.5 KiB / 26.4 KiB | 13.99 ms |
| Django ORM | **4** | **156.7M** (95.4M + 61.2M) | 371.9 KiB | 7.38 ms | 25.9 KiB / 14.8 KiB | 17.15 ms |
| SeaORM (Rust) | **6** | **58.7M** (11.4M + 47.2M) | 0 B | 4.26 ms | 32.7 KiB / 37.4 KiB | 7.87 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: PostgreSQL 19 `ON CONFLICT DO SELECT` — zero dead tuples, 1 RTT**
>
> Before PostgreSQL 19, bulk `get_or_create` forced an ugly dilemma: either issue a dummy `DO UPDATE SET sku = EXCLUDED.sku` (rewriting 80% of existing heap tuples, churning WAL, and firing `UPDATE` triggers) or split the operation into `DO NOTHING` + a follow-up `SELECT` across 4–6 round trips. Because `pgdorm` commits 100% to modern PostgreSQL, `on_conflict_do_select()` ships as a first-class typed primitive — retiring the **fewest client AND server instructions of all 5 ORMs** (including compiled Rust `SeaORM`).

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code get_or_create_batch -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.127.0` (pgdorm-wire (Rust)) · **1 RTT** · **10.3M** instr · 6.51 ms · [`pg_native_pgdorm.py`](../../bench/adapters/pg_native_pgdorm.py)

```python title="bench/adapters/pg_native_pgdorm.py"
async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
    from bench.adapters.pgdorm_adapter import RateFeed

    assert self._pool is not None
    rows = await self._pool.all(
        pg.insert_many(RateFeed, batch, by_name=True)
        .on_conflict_do_select(RateFeed.sku)
        .returning(RateFeed.rate_feed_id, RateFeed.sku)
    )
    return [(int(rid), str(sku)) for rid, sku in rows]
```

</details>

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **6 RTTs** · **11.4M** instr · 7.87 ms · [`scenarios/pg_native.rs`](../../bench/rust_seaorm/src/scenarios/pg_native.rs)

```rust title="bench/rust_seaorm/src/scenarios/pg_native.rs"
pub async fn get_or_create_feed_items(
    db: &DatabaseConnection,
    batch: &[FeedItemInput],
) -> Result<Vec<(i64, String)>, String> {
    let skus: Vec<String> = batch.iter().map(|r| r.sku.clone()).collect();
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let models: Vec<rate_feed::ActiveModel> = batch
        .iter()
        .map(|r| rate_feed::ActiveModel {
            sku: Set(r.sku.clone()),
            label: Set(r.label.clone()),
            rate: Set(r.rate),
            active: Set(r.active),
            ..Default::default()
        })
        .collect();
    let chunk_size = PG_MAX_PARAMS / 4;
    for chunk in models.chunks(chunk_size) {
        rate_feed::Entity::insert_many(chunk.to_vec())
            .on_conflict(OnConflict::column(rate_feed::Column::Sku).do_nothing().to_owned())
            .do_nothing()
            .exec(&txn)
            .await
            .map_err(|e| e.to_string())?;
    }
    let rows = rate_feed::Entity::find()
        .filter(rate_feed::Column::Sku.is_in(skus))
        .all(&txn)
        .await
        .map_err(|e| e.to_string())?;
    txn.commit().await.map_err(|e| e.to_string())?;
    Ok(rows.into_iter().map(|r| (r.rate_feed_id, r.sku)).collect())
}
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **4 RTTs** · **45.1M** instr · 13.99 ms · [`pg_native_sa.py`](../../bench/adapters/pg_native_sa.py)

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

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **45.3M** instr · 14.34 ms · [`pg_native_sqlmodel.py`](../../bench/adapters/pg_native_sqlmodel.py)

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

**Django ORM** `6.1.3` (psycopg3) · **4 RTTs** · **95.4M** instr · 17.15 ms · [`pg_native_django.py`](../../bench/adapters/pg_native_django.py)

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
