# 12 · Nightly Feed Merge (`staging_merge`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 13 · The Nightly Feed](../story/13_staging_and_merge_import.md)

Synchronize a **2,000-row partner feed** (1,000 rate updates + 1,000 new SKUs) against 2,000 existing rows, returning the exact audit delta `(action, sku, old_rate, new_rate)` for every touched row. `pgdorm` fuses `BEGIN`, `CREATE TEMP TABLE (ON COMMIT DROP)`, `UNNEST`, index creation, `ANALYZE`, `MERGE … RETURNING merge_action(), sku, old.rate, new.rate`, and `COMMIT` into **1 single round trip**. Peer ORMs run their idiomatic transactional select → diff → bulk update/upsert/insert workflow.

## Chart & metrics

![Nightly feed merge CPU instructions and RTTs chart](../assets/art/diagrams/bench-staging-merge.svg)

<!-- dorm:bench staging_merge -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **219.9M** (54.7M + 165.2M) | 892.3 KiB | 15.57 ms | 127.9 KiB / 107.8 KiB | 26.18 ms |
| SeaORM (Rust) | **8** | **291.6M** (43.7M + 247.9M) | 0 B | 31.86 ms | 263.9 KiB / 149.6 KiB | 43.81 ms |
| SQLAlchemy 2 | **5** | **532.9M** (303.4M + 229.5M) | 3.94 MiB | 20.19 ms | 259.7 KiB / 112.3 KiB | 68.38 ms |
| SQLModel | **5** | **547.3M** (317.1M + 230.2M) | 4.15 MiB | 20.41 ms | 259.7 KiB / 112.3 KiB | 71.95 ms |
| Django ORM | **6** | **2.89B** (2.60B + 285.2M) | 7.91 MiB | 23.60 ms | 262.0 KiB / 82.0 KiB | 286.6 ms |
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

**pgdorm** `0.130.0` (pgdorm-wire (Rust)) · **1 RTT** · **54.7M** instr · 26.18 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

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

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **8 RTTs** · **43.7M** instr · 43.81 ms · [`scenarios/core.rs`](../../bench/rust_seaorm/src/scenarios/core.rs)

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

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **5 RTTs** · **303.4M** instr · 68.38 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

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

**SQLModel** `0.0.50` (asyncpg) · **5 RTTs** · **317.1M** instr · 71.95 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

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

**Django ORM** `6.1.4` (psycopg3) · **6 RTTs** · **2.60B** instr · 286.6 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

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
