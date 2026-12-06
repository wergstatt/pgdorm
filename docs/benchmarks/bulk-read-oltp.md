# 3 · Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 1 · First Check-In](../story/01_hello_dorm.md)

Hydrate **5,000 typed ORM model instances** in deterministic order. No pipelining, no Arrow, no wire JSON shortcuts — pure PostgreSQL binary wire decoding straight into Python `__slots__` models (`pgdorm`) versus peer ORM hydration and identity-map/session machinery.

## Chart & metrics

![Bulk OLTP read CPU instructions and retained memory per row chart](../assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **83.6M** (54.2M + 29.4M) | 380 B | 1.82 MiB | 1 | 2.15 ms | 6.62 ms |
| SQLDataclass | **165.9M** (130.1M + 35.9M) | 361 B | 1.73 MiB | 3 | 2.53 ms | 12.15 ms |
| Django ORM | **249.8M** (214.4M + 35.4M) | 549 B | 2.94 MiB | 1 | 3.74 ms | 17.51 ms |
| SQLAlchemy 2 | **291.0M** (260.9M + 30.1M) | 1914 B | 9.84 MiB | 3 | 3.28 ms | 22.73 ms |
| Peewee | **303.0M** (269.9M + 33.1M) | 921 B | 4.43 MiB | 1 | 2.49 ms | 20.59 ms |
| SQLModel | **337.9M** (307.4M + 30.5M) | 2113 B | 10.94 MiB | 3 | 1.93 ms | 25.88 ms |
| Tortoise ORM | **396.3M** (364.5M + 31.8M) | 570 B | 3.09 MiB | 2 | 2.19 ms | 25.88 ms |
| Piccolo ORM | **421.8M** (391.2M + 30.6M) | 558 B | 4.14 MiB | 2 | 2.17 ms | 24.80 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why some peers need 2–3 RTTs for one `SELECT`**
>
> Watching the raw PostgreSQL v3 wire caught two real-world protocol costs you never see in SQL logs:
>
> - **SQLAlchemy 2 & SQLModel (`3 RTTs`)**: `AsyncSession` implicitly issues `BEGIN` before the first `SELECT` and `ROLLBACK` on session close unless explicitly placed in `AUTOCOMMIT` mode.
> - **Tortoise & Piccolo (`2 RTTs`)**: `asyncpg`'s connection pool issues `SELECT pg_advisory_unlock_all(); CLOSE ALL; UNLISTEN *; RESET ALL;` as a second round trip on every connection `release()`.
> - **`pgdorm` (`1 RTT`)** keeps pooled connections clean **by construction**: no raw SQL execution, no session-mutating functions in `pg.func()`, transaction-scoped `local_settings=`, and immediate discard of non-idle connections on drop — so idle checkouts never pay a `RESET ALL` round trip.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code bulk_read_oltp -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.94.0` (pgdorm-wire (Rust)) · **1 RTT** · **54.2M** instr · 6.62 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._pool is not None
    return await self._pool.all(pg.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()))
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **3 RTTs** · **260.9M** instr · 22.73 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        return (await s.scalars(select(_Event).order_by(_Event.door_event_id))).all()
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **3 RTTs** · **307.4M** instr · 25.88 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        return (await s.exec(select(_SMEvent).order_by(col(_SMEvent.door_event_id)))).all()
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (psycopg3 (sync)) · **3 RTTs** · **130.1M** instr · 12.15 ms · [`sqldataclass_adapter.py`](../../bench/adapters/sqldataclass_adapter.py)

```python title="bench/adapters/sqldataclass_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._engine is not None
    with self._engine.connect() as conn:
        return load_all(
            conn,
            select(SdEvent.__table__).order_by(SdEvent.__table__.c.door_event_id),
            SdEvent,
        )
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **1 RTT** · **214.4M** instr · 17.51 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

```python title="bench/adapters/django_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._Event is not None
    return list(self._Event.objects.order_by("door_event_id"))
```

</details>

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **2 RTTs** · **364.5M** instr · 25.88 ms · [`tortoise_adapter.py`](../../bench/adapters/tortoise_adapter.py)

```python title="bench/adapters/tortoise_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    return await _TEvent.all().order_by("door_event_id")
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **2 RTTs** · **391.2M** instr · 24.80 ms · [`piccolo_adapter.py`](../../bench/adapters/piccolo_adapter.py)

```python title="bench/adapters/piccolo_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    return await self._Event.objects().order_by(self._Event.door_event_id)
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **1 RTT** · **269.9M** instr · 20.59 ms · [`peewee_adapter.py`](../../bench/adapters/peewee_adapter.py)

```python title="bench/adapters/peewee_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    return list(_PWEvent.select().order_by(_PWEvent.door_event_id))
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 2 · Bulk Insert](bulk-insert.md) | [5 · Split Load →](split-load.md) |
<!-- /dorm:nav -->
