# 12 · Nightly Feed Merge (`staging_merge`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 13 · The Nightly Feed](../story/13_staging_and_merge_import.md)

Synchronize a **2,000-row partner feed** (1,000 rate updates + 1,000 new SKUs) against 2,000 existing rows, returning the exact audit delta `(action, sku, old_rate, new_rate)` for every touched row. `pgdorm` fuses `BEGIN`, `CREATE TEMP TABLE (ON COMMIT DROP)`, `UNNEST`, index creation, `ANALYZE`, `MERGE … RETURNING merge_action(), sku, old.rate, new.rate`, and `COMMIT` into **1 single round trip**. Peer ORMs run their idiomatic transactional select → diff → bulk update/upsert/insert workflow.

## Chart & metrics

![Nightly feed merge CPU instructions and RTTs chart](../assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **6** | **290.9M** (43.8M + 247.1M) | 0 B | 24.57 ms | 154.3 KiB / 110.4 KiB | 35.39 ms |
| **pgdorm** | **1** | **322.8M** (155.9M + 166.9M) | 1.02 MiB | 12.84 ms | 97.8 KiB / 107.7 KiB | 26.62 ms |
| SQLAlchemy 2 | **5** | **531.8M** (303.8M + 228.0M) | 3.94 MiB | 15.98 ms | 259.7 KiB / 112.3 KiB | 53.23 ms |
| Oxyde | **6** | **544.5M** (297.5M + 247.0M) | 3.07 MiB | 19.84 ms | 187.6 KiB / 91.8 KiB | 50.32 ms |
| SQLModel | **5** | **549.1M** (321.8M + 227.4M) | 4.15 MiB | 16.25 ms | 259.7 KiB / 112.3 KiB | 55.39 ms |
| Iceaxe | **5** | **844.7M** (614.5M + 230.2M) | 2.56 MiB | 16.77 ms | 255.9 KiB / 130.8 KiB | 72.64 ms |
| Django ORM | **6** | **2.88B** (2.61B + 272.3M) | 7.91 MiB | 19.02 ms | 262.0 KiB / 82.0 KiB | 222.2 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why `MERGE … RETURNING OLD/NEW` beats client-side diffing**
>
> Computing before/after audit deltas in Python forces a full `SELECT` of existing rows, an in-memory dictionary diff, separate `UPDATE` and `INSERT` batches, and 5–7 round trips under a write lock. Pushing the entire staged merge into one PostgreSQL pipeline keeps the lock window minimal and returns exact `OLD` / `NEW` values directly from the database.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code staging_merge -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.132.0` (psycopg[binary] (libpq)) · **1 RTT** · **155.9M** instr · 26.62 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
_MERGE_FEED_STMT = (
    pgd.merge(RateFeed)
    .using(StageRateFeed)
    .on(RateFeed.sku)
    .when_matched_update(by_name=True)
    .when_not_matched_insert(by_name=True)
    .returning(
        pgd.merge_action(),
        RateFeed.sku,
        pgd.old(RateFeed.rate),
        pgd.new(RateFeed.rate),
    )
)


async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
    assert self._pool is not None
    # BEGIN + CREATE TEMP TABLE (ON COMMIT DROP) + UNNEST + INDEX + ANALYZE +
    # MERGE ... RETURNING OLD/NEW + COMMIT all execute in 1 single RTT.
    async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(
            StageRateFeed,
            feed,
            pgd.StageOptions(by_name=True, index_on=(StageRateFeed.sku,), analyze=True),
        )
        h_deltas = pipe.add(_MERGE_FEED_STMT)
    return [(str(a), str(sku), old, new) for a, sku, old, new in h_deltas.all()]
```

</details>

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **6 RTTs** · **43.8M** instr · 35.39 ms · [`scenarios/core.rs`](../../bench/rust_seaorm/src/scenarios/core.rs)

```rust title="bench/rust_seaorm/src/scenarios/core.rs"
pub async fn merge_feed_items(
    db: &DatabaseConnection,
    feed: &[FeedItemInput],
) -> Result<Vec<MergeDelta>, String> {
    let skus: Vec<String> = feed.iter().map(|r| r.sku.clone()).collect();
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let existing: HashMap<String, rate_feed::Model> = rate_feed::Entity::find()
        .filter(rate_feed::Column::Sku.is_in(skus))
        .all(&txn)
        .await
        .map_err(|e| e.to_string())?
        .into_iter()
        .map(|item| (item.sku.clone(), item))
        .collect();

    let mut deltas = Vec::with_capacity(feed.len());
    let mut models = Vec::with_capacity(feed.len());
    for row in feed {
        if let Some(prev) = existing.get(&row.sku) {
            deltas.push(MergeDelta {
                action: "UPDATE".to_string(),
                sku: row.sku.clone(),
                old_rate: Some(prev.rate),
                new_rate: row.rate,
            });
        } else {
            deltas.push(MergeDelta {
                action: "INSERT".to_string(),
                sku: row.sku.clone(),
                old_rate: None,
                new_rate: row.rate,
            });
        }
        models.push(rate_feed::ActiveModel {
            sku: Set(row.sku.clone()),
            label: Set(row.label.clone()),
            rate: Set(row.rate),
            active: Set(row.active),
            ..Default::default()
        });
    }

    let chunk_size = PG_MAX_PARAMS / 4;
    for chunk in models.chunks(chunk_size) {
        rate_feed::Entity::insert_many(chunk.to_vec())
            .on_conflict(
                OnConflict::column(rate_feed::Column::Sku)
                    .update_columns([
                        rate_feed::Column::Label,
                        rate_feed::Column::Rate,
                        rate_feed::Column::Active,
                    ])
                    .to_owned(),
            )
            .exec(&txn)
            .await
            .map_err(|e| e.to_string())?;
    }
    txn.commit().await.map_err(|e| e.to_string())?;
    Ok(deltas)
}
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **6 RTTs** · **297.5M** instr · 50.32 ms · [`oxyde_adapter.py`](../../bench/adapters/oxyde_adapter.py)

```python title="bench/adapters/oxyde_adapter.py"
async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
    skus = [r.sku for r in feed]
    deltas: list[MergeDelta] = []
    to_update: list[OxFeedItem] = []
    to_insert: list[dict[str, Any]] = []
    async with atomic():
        existing = {
            item.sku: item for item in await OxFeedItem.objects.filter(sku__in=skus).all()
        }
        for row in feed:
            if (prev := existing.get(row.sku)) is not None:
                deltas.append(("UPDATE", row.sku, prev.rate, row.rate))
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
        for i in range(0, len(to_update), _BULK_UPDATE_CHUNK):
            await OxFeedItem.objects.bulk_update(
                to_update[i : i + _BULK_UPDATE_CHUNK], ["label", "rate", "active"]
            )
        if to_insert:
            await OxFeedItem.objects.bulk_create(to_insert, batch_size=_PG_MAX_PARAMS // 4)
    return deltas
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **5 RTTs** · **614.5M** instr · 72.64 ms · [`iceaxe_adapter.py`](../../bench/adapters/iceaxe_adapter.py)

```python title="bench/adapters/iceaxe_adapter.py"
async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
    assert self._conn is not None
    skus = [r.sku for r in feed]
    deltas: list[MergeDelta] = []
    to_update: list[_IxFeedItem] = []
    to_insert: list[_IxFeedItem] = []

    async with self._conn.transaction():
        existing = {
            item.sku: item
            for item in await self._conn.exec(
                select(_IxFeedItem).where(_IxFeedItem.sku.in_(skus))
            )
        }
        for row in feed:
            if (prev := existing.get(row.sku)) is not None:
                deltas.append(("UPDATE", row.sku, prev.rate, row.rate))
                prev.label = row.label
                prev.rate = row.rate
                prev.active = row.active
                to_update.append(prev)
            else:
                deltas.append(("INSERT", row.sku, None, row.rate))
                to_insert.append(
                    _IxFeedItem(sku=row.sku, label=row.label, rate=row.rate, active=row.active)
                )
        if to_update:
            await self._conn.update(to_update)
        if to_insert:
            await self._conn.insert(to_insert)

    return deltas
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **5 RTTs** · **303.8M** instr · 53.23 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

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
                        "rate_feed_id": prev.rate_feed_id,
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

**SQLModel** `0.0.50` (asyncpg) · **5 RTTs** · **321.8M** instr · 55.39 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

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
                        "rate_feed_id": prev.rate_feed_id,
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

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **6 RTTs** · **2.61B** instr · 222.2 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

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
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 11 · Binary COPY](copy-ingest.md) | [13 · ON CONFLICT DO SELECT →](get-or-create-batch.md) |
<!-- /dorm:nav -->
