# 3 · Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 1 · First Check-In](../story/01_hello_dorm.md)

Hydrate **5,000 typed ORM model instances** in deterministic order. No pipelining, no wire JSON shortcuts — pure PostgreSQL binary wire decoding straight into Python `__slots__` models (`pgdorm`) versus peer ORM hydration and identity-map/session machinery.

## Chart & metrics

![Bulk OLTP read CPU instructions and retained memory per row chart](../assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **62.3M** (30.9M + 31.3M) | 0 B | 0 B | 3 | 2.92 ms | 5.20 ms |
| **pgdorm** | **73.5M** (44.9M + 28.7M) | 380 B | 1.82 MiB | 1 | 2.02 ms | 5.13 ms |
| Django ORM | **231.1M** (195.4M + 35.7M) | 549 B | 2.94 MiB | 1 | 2.44 ms | 14.97 ms |
| SQLAlchemy 2 | **261.5M** (230.2M + 31.4M) | 1880 B | 9.83 MiB | 3 | 3.12 ms | 18.45 ms |
| SQLModel | **309.3M** (277.7M + 31.6M) | 2118 B | 10.97 MiB | 3 | 3.34 ms | 22.27 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why some peers need 3 RTTs for one `SELECT`**
>
> Watching the raw PostgreSQL v3 wire caught a real-world protocol cost you never see in SQL logs:
>
> - **SQLAlchemy 2 & SQLModel (`3 RTTs`)**: `AsyncSession` implicitly issues `BEGIN` before the first `SELECT` and `ROLLBACK` on session close unless explicitly placed in `AUTOCOMMIT` mode.
> - **`pgdorm` (`1 RTT`)** keeps pooled connections clean **by construction**: no raw SQL execution, no session-mutating functions in `pg.func()`, transaction-scoped `local_settings=`, and immediate discard of non-idle connections on drop — so idle checkouts never pay an extra `BEGIN`/`ROLLBACK` or `RESET ALL` round trip.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code bulk_read_oltp -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.125.0` (pgdorm-wire (Rust)) · **1 RTT** · **44.9M** instr · 5.13 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._pool is not None
    return await self._pool.all(pg.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()))
```

</details>

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **3 RTTs** · **30.9M** instr · 5.20 ms · [`scenarios/core.rs`](../../bench/rust_seaorm/src/scenarios/core.rs)

```rust title="bench/rust_seaorm/src/scenarios/core.rs"
pub async fn bulk_read_events(db: &DatabaseConnection) -> Result<Vec<door_event::Model>, String> {
    door_event::Entity::find()
        .order_by_asc(door_event::Column::DoorEventId)
        .all(db)
        .await
        .map_err(|e| e.to_string())
}
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **3 RTTs** · **230.2M** instr · 18.45 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        return (await s.scalars(select(_Event).order_by(_Event.door_event_id))).all()
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **3 RTTs** · **277.7M** instr · 22.27 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        return (await s.exec(select(_SMEvent).order_by(col(_SMEvent.door_event_id)))).all()
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **1 RTT** · **195.4M** instr · 14.97 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

```python title="bench/adapters/django_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._Event is not None
    return list(self._Event.objects.order_by("door_event_id"))
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 2 · Bulk Insert](bulk-insert.md) | [5 · Split Load →](split-load.md) |
<!-- /dorm:nav -->
