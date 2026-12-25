# 11 · Native Binary COPY Ingest (`copy_ingest`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Ingest **20,000 typed event rows** into `door_event`. `pgdorm` streams PostgreSQL's native binary `COPY FROM STDIN (FORMAT binary)` protocol directly from Rust via a single line: `await pool.copy_in(DoorEvent, rows, by_name=True)`. Peer ORMs must serialize parameters into chunked multi-row `INSERT` batches (`<= 65,535` bind parameters per statement), paying SQL parsing, planning, and dictionary allocation overhead on both client and server.

## Chart & metrics

![Native binary COPY ingest benchmark chart](../assets/art/diagrams/bench-copy-ingest.svg)

<!-- dorm:bench copy_ingest -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **2** | **745.1M** (457.4M + 287.7M) | 1004.4 KiB | 20.48 ms | 1.07 MiB / 40 B | 50.05 ms |
| Django ORM | **3** | **4.80B** (4.23B + 575.2M) | 12.70 MiB | 33.52 ms | 1.00 MiB / 332.1 KiB | 323.3 ms |
| SQLModel | **4** | **2.62B** (1.56B + 1.07B) | 14.00 MiB | 41.53 ms | 2.08 MiB / 410.2 KiB | 178.4 ms |
| SQLAlchemy 2 | **4** | **2.64B** (1.56B + 1.08B) | 13.99 MiB | 42.10 ms | 2.08 MiB / 410.2 KiB | 180.7 ms |
| Oxyde | **5** | **3.91B** (3.17B + 740.4M) | 33.75 MiB | 38.71 ms | 1.11 MiB / 371.2 KiB | 269.9 ms |
| SeaORM (Rust) | **6** | **973.5M** (262.5M + 711.0M) | 0 B | 32.96 ms | 1.03 MiB / 371.2 KiB | 75.66 ms |
| Iceaxe | **6** | **8.44B** (7.11B + 1.33B) | 25.08 MiB | 47.63 ms | 2.06 MiB / 781.3 KiB | 561.9 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why binary `COPY` beats even compiled Rust multi-row `INSERT`**
>
> PostgreSQL's binary `COPY` path bypasses the SQL parser, planner, and parameter-binding machinery entirely. Streaming binary `PGCOPY` frames straight from `pgdorm-wire` cuts PostgreSQL server CPU **2.0×–3.9×** versus every peer (including Rust `SeaORM`), shrinks Python peak heap by **>12×**, and reduces wire bytes to the smallest payload in the suite — all in **one line of Python**.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code copy_ingest -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.131.0` (pgdorm-wire (Rust)) · **2 RTTs** · **457.4M** instr · 50.05 ms · [`pg_native_pgdorm.py`](../../bench/adapters/pg_native_pgdorm.py)

```python title="bench/adapters/pg_native_pgdorm.py"
async def copy_ingest_events(self, rows: list[EventInput]) -> int:
    from bench.adapters.pgdorm_adapter import DoorEvent

    assert self._pool is not None
    return await self._pool.copy_in(DoorEvent, rows, by_name=True)
```

</details>

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **6 RTTs** · **262.5M** instr · 75.66 ms · [`scenarios/core.rs`](../../bench/rust_seaorm/src/scenarios/core.rs)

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
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **5 RTTs** · **3.17B** instr · 269.9 ms · [`oxyde_adapter.py`](../../bench/adapters/oxyde_adapter.py)

```python title="bench/adapters/oxyde_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    async with atomic():
        await OxEvent.objects.bulk_create(
            event_dicts(rows),
            batch_size=_PG_MAX_PARAMS // 5,
        )
    return len(rows)
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **6 RTTs** · **7.11B** instr · 561.9 ms · [`iceaxe_adapter.py`](../../bench/adapters/iceaxe_adapter.py)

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
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **4 RTTs** · **1.56B** instr · 180.7 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    assert self._session_factory is not None
    dicts = event_dicts(rows)
    chunk_size = PG_MAX_PARAMS // 5
    async with self._session_factory() as s, s.begin():
        for i in range(0, len(dicts), chunk_size):
            await s.execute(insert(_Event), dicts[i : i + chunk_size])
    return len(rows)
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **1.56B** instr · 178.4 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    assert self._session_factory is not None
    dicts = event_dicts(rows)
    chunk_size = PG_MAX_PARAMS // 5
    async with self._session_factory() as s, s.begin():
        for i in range(0, len(dicts), chunk_size):
            await s.execute(insert(_SMEvent), dicts[i : i + chunk_size])
    return len(rows)
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **3 RTTs** · **4.23B** instr · 323.3 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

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
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 10 · Nested JSON API](nested-json-api.md) | [12 · Nightly Merge →](staging-merge.md) |
<!-- /dorm:nav -->
