# 13 · PG 19 ON CONFLICT DO SELECT (`get_or_create_batch`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Idempotently insert-or-fetch a batch of **500 rate-feed SKUs** where **80% already exist** in the table and **20% are new**, returning every row's `(rate_feed_id, sku)` without writing dummy no-op updates. `pgdorm` targets **PostgreSQL 19's native `INSERT ... ON CONFLICT DO SELECT RETURNING`** via `.on_conflict_do_select(RateFeed.sku).returning(...)` — finishing in **1 RTT**, **3 lines of Python**, and **zero dead-tuple bloat**. Peer ORMs must run a transactional 2-step `INSERT ... ON CONFLICT DO NOTHING` followed by `SELECT ... WHERE sku IN (...)` across **4–6 RTTs**.

## Chart & metrics

![PG 19 ON CONFLICT DO SELECT benchmark chart](../assets/art/diagrams/bench-get-or-create.svg)

<!-- dorm:bench get_or_create_batch -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **69.6M** (34.7M + 34.9M) | 244.9 KiB | 4.10 ms | 18.8 KiB / 16.2 KiB | 7.79 ms |
| SQLAlchemy 2 | **4** | **102.4M** (45.3M + 57.1M) | 650.4 KiB | 5.49 ms | 60.5 KiB / 26.4 KiB | 13.72 ms |
| SQLModel | **4** | **102.5M** (45.4M + 57.1M) | 599.2 KiB | 5.23 ms | 60.5 KiB / 26.4 KiB | 13.78 ms |
| Django ORM | **4** | **161.1M** (95.5M + 65.6M) | 371.9 KiB | 7.72 ms | 25.9 KiB / 14.8 KiB | 17.82 ms |
| Iceaxe | **4** | **192.1M** (136.3M + 55.8M) | 617.5 KiB | 5.48 ms | 59.1 KiB / 26.4 KiB | 19.00 ms |
| Oxyde | **5** | **73.9M** (23.4M + 50.5M) | 338.6 KiB | 4.69 ms | 30.6 KiB / 16.2 KiB | 10.55 ms |
| SeaORM (Rust) | **6** | **59.4M** (11.5M + 47.8M) | 0 B | 4.42 ms | 32.7 KiB / 37.4 KiB | 8.22 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: PostgreSQL 19 `ON CONFLICT DO SELECT` — zero dead tuples, 1 RTT**
>
> Before PostgreSQL 19, bulk `get_or_create` forced an ugly dilemma: either issue a dummy `DO UPDATE SET sku = EXCLUDED.sku` (rewriting 80% of existing heap tuples, churning WAL, and firing `UPDATE` triggers) or split the operation into `DO NOTHING` + a follow-up `SELECT` across 4–6 round trips. Because `pgdorm` commits 100% to modern PostgreSQL, `on_conflict_do_select()` ships as a first-class typed primitive — retiring the **fewest PostgreSQL server instructions of all 7 ORMs** (`1.4×–1.9×` fewer than peers), using the **lowest peak Python heap** of all Python ORMs, and beating every contender — including compiled Rust `SeaORM` and Rust-backed `Oxyde` — in wall-clock time even on `0 ms` localhost (`7.79 ms` vs `8.22–19.00 ms`).

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code get_or_create_batch -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.132.0` (psycopg[binary] (libpq)) · **1 RTT** · **34.7M** instr · 7.79 ms · [`pg_native_pgdorm.py`](../../bench/adapters/pg_native_pgdorm.py)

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

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **6 RTTs** · **11.5M** instr · 8.22 ms · [`scenarios/pg_native.rs`](../../bench/rust_seaorm/src/scenarios/pg_native.rs)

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

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **5 RTTs** · **23.4M** instr · 10.55 ms · [`pg_native_oxyde.py`](../../bench/adapters/pg_native_oxyde.py)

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

**Iceaxe** `0.18.0` (asyncpg + Cython) · **4 RTTs** · **136.3M** instr · 19.00 ms · [`pg_native_iceaxe.py`](../../bench/adapters/pg_native_iceaxe.py)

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

**SQLAlchemy 2** `2.1.10` (asyncpg) · **4 RTTs** · **45.3M** instr · 13.72 ms · [`pg_native_sa.py`](../../bench/adapters/pg_native_sa.py)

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

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **45.4M** instr · 13.78 ms · [`pg_native_sqlmodel.py`](../../bench/adapters/pg_native_sqlmodel.py)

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

**Django ORM** `6.1.4` (psycopg3) · **4 RTTs** · **95.5M** instr · 17.82 ms · [`pg_native_django.py`](../../bench/adapters/pg_native_django.py)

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
