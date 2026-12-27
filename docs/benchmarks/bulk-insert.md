# 2 · Bulk Insert & Plan Hygiene (`bulk_insert`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Insert **5,000 rows** with mixed types (`TEXT`, `INT4`, `NUMERIC(12,2)`, `BOOLEAN`, `TIMESTAMPTZ`), then audit distinct SQL shapes sent across **5 varying batch sizes** (`10, 37, 100, 250, 500`) and **5 varying `IN` / `= ANY($1)` list lengths** (`3, 17, 50, 120, 300`). `pgdorm` compiles `insert_many()` to `UNNEST(...) WITH ORDINALITY` and `in_any()` to `= ANY($1)` so PostgreSQL parses, plans, and caches one prepared statement regardless of cardinality.

## Chart & metrics

![Bulk insert CPU instructions and SQL plan shapes chart](../assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| SeaORM (Rust) | **260.7M** (66.0M + 194.7M) | 5 | 8.96 ms | 264.3 KiB | 5 / 5 | 20.16 ms |
| **pgdorm** | **602.7M** (462.0M + 140.7M) | 1 | 6.99 ms | 253.0 KiB | 1 / 1 | 41.74 ms |
| SQLAlchemy 2 | **673.3M** (394.6M + 278.7M) | 3 | 11.45 ms | 528.0 KiB | 1 / 5 | 49.39 ms |
| SQLModel | **675.2M** (396.7M + 278.5M) | 3 | 11.18 ms | 528.0 KiB | 1 / 5 | 48.80 ms |
| Oxyde | **980.7M** (793.7M + 186.9M) | 4 | 9.08 ms | 283.8 KiB | 5 / 5 | 69.11 ms |
| Django ORM | **1.21B** (1.05B + 156.9M) | 3 | 8.51 ms | 253.2 KiB | 5 / 5 | 80.04 ms |
| Iceaxe | **2.12B** (1.78B + 337.5M) | 3 | 12.66 ms | 523.1 KiB | 1 / 1 | 143.6 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why `1` SQL shape protects prepared statements and plan caches**
>
> Multi-row `VALUES ($1..$5), ($6..$10), ...` and variable-length `WHERE code IN ($1, ..., $N)` emit a different SQL text for every distinct batch or list length — forcing auto-preparing drivers to parse and cache a separate prepared statement per length, splitting query logs, and creating separate `pg_stat_statements` entries for multi-row inserts. (Django 6.1+ also uses `UNNEST` on PostgreSQL under the hood, though its client-side parameter binding still produces 5 distinct wire shapes here.) With binary `UNNEST` and `= ANY($1)` parameters, `pgdorm` guarantees **1 insert shape** and **1 lookup shape** at the protocol level across every batch and list size.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code bulk_insert -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.132.0` (psycopg[binary] (libpq)) · **1 RTT** · **462.0M** instr · 41.74 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    assert self._pool is not None
    return await self._pool.execute(pgd.insert_many(DoorEvent, rows, by_name=True))


async def in_lookup_events(self, codes: list[int]) -> int:
    assert self._pool is not None
    rows = await self._pool.all(pgd.select(DoorEvent).where(DoorEvent.code.in_any(codes)))
    return len(rows)
```

</details>

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **5 RTTs** · **66.0M** instr · 20.16 ms · [`scenarios/core.rs`](../../bench/rust_seaorm/src/scenarios/core.rs)

```rust title="bench/rust_seaorm/src/scenarios/core.rs"
pub async fn bulk_insert_events(
    db: &DatabaseConnection,
    rows: &[EventInput],
) -> Result<usize, String> {
    let chunk_size = PG_MAX_PARAMS / 5;
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    for chunk in rows.chunks(chunk_size) {
        let models: Vec<door_event::ActiveModel> = chunk
            .iter()
            .map(|r| door_event::ActiveModel {
                category: Set(r.category.clone()),
                code: Set(r.code),
                amount: Set(r.amount),
                active: Set(r.active),
                recorded_at: Set(r.recorded_at),
                ..Default::default()
            })
            .collect();
        door_event::Entity::insert_many(models)
            .exec(&txn)
            .await
            .map_err(|e| e.to_string())?;
    }
    txn.commit().await.map_err(|e| e.to_string())?;
    Ok(rows.len())
}

pub async fn in_lookup_events(db: &DatabaseConnection, codes: &[i32]) -> Result<usize, String> {
    let rows = door_event::Entity::find()
        .filter(door_event::Column::Code.is_in(codes.iter().copied()))
        .all(db)
        .await
        .map_err(|e| e.to_string())?;
    Ok(rows.len())
}
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **4 RTTs** · **793.7M** instr · 69.11 ms · [`oxyde_adapter.py`](../../bench/adapters/oxyde_adapter.py)

```python title="bench/adapters/oxyde_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    async with atomic():
        await OxEvent.objects.bulk_create(
            event_dicts(rows),
            batch_size=_PG_MAX_PARAMS // 5,
        )
    return len(rows)


async def in_lookup_events(self, codes: list[int]) -> int:
    rows = await OxEvent.objects.filter(code__in=codes).all()
    return len(rows)
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **3 RTTs** · **1.78B** instr · 143.6 ms · [`iceaxe_adapter.py`](../../bench/adapters/iceaxe_adapter.py)

```python title="bench/adapters/iceaxe_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    assert self._conn is not None
    objs = [
        _IxEvent(
            category=r.category,
            code=r.code,
            amount=r.amount,
            active=r.active,
            recorded_at=r.recorded_at,
        )
        for r in rows
    ]
    await self._conn.insert(objs)
    return len(rows)


async def in_lookup_events(self, codes: list[int]) -> int:
    assert self._conn is not None
    rows = await self._conn.exec(select(_IxEvent).where(_IxEvent.code.in_(codes)))
    return len(rows)
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **3 RTTs** · **394.6M** instr · 49.39 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    assert self._session_factory is not None
    dicts = event_dicts(rows)
    chunk_size = PG_MAX_PARAMS // 5
    async with self._session_factory() as s, s.begin():
        for i in range(0, len(dicts), chunk_size):
            await s.execute(insert(_Event), dicts[i : i + chunk_size])
    return len(rows)


async def in_lookup_events(self, codes: list[int]) -> int:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        rows = (await s.scalars(select(_Event).where(_Event.code.in_(codes)))).all()
    return len(rows)
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **3 RTTs** · **396.7M** instr · 48.80 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    assert self._session_factory is not None
    dicts = event_dicts(rows)
    chunk_size = PG_MAX_PARAMS // 5
    async with self._session_factory() as s, s.begin():
        for i in range(0, len(dicts), chunk_size):
            await s.execute(insert(_SMEvent), dicts[i : i + chunk_size])
    return len(rows)


async def in_lookup_events(self, codes: list[int]) -> int:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        rows = (await s.exec(select(_SMEvent).where(col(_SMEvent.code).in_(codes)))).all()
    return len(rows)
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **3 RTTs** · **1.05B** instr · 80.04 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

```python title="bench/adapters/django_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    assert self._Event is not None
    objs = [
        self._Event(
            category=r.category,
            code=r.code,
            amount=r.amount,
            active=r.active,
            recorded_at=r.recorded_at,
        )
        for r in rows
    ]
    with transaction.atomic():
        self._Event.objects.bulk_create(objs)
    return len(rows)


async def in_lookup_events(self, codes: list[int]) -> int:
    assert self._Event is not None
    return len(list(self._Event.objects.filter(code__in=codes)))
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 1 · Multi-Stmt Tx](pipeline-tx.md) | [3 · OLTP Read →](bulk-read-oltp.md) |
<!-- /dorm:nav -->
