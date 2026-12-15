# 3 · Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 1 · First Check-In](../story/01_hello_dorm.md)

Hydrate **5,000 typed ORM model instances** in deterministic order. No pipelining, no wire JSON shortcuts — pure PostgreSQL binary wire decoding straight into Python `__slots__` models (`pgdorm`) versus peer ORM hydration and identity-map/session machinery.

## Chart & metrics

![Bulk OLTP read CPU instructions and retained memory per row chart](../assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr (Client + PG) | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **72.6M** (43.7M + 28.9M) | 380 B | 1.82 MiB | 1 | 1.96 ms | 4.98 ms |
| Django ORM | **230.7M** (196.0M + 34.7M) | 549 B | 2.94 MiB | 1 | 2.46 ms | 14.86 ms |
| SQLAlchemy 2 | **260.3M** (230.8M + 29.5M) | 1868 B | 9.77 MiB | 3 | 2.10 ms | 20.16 ms |
| SQLModel | **307.9M** (277.6M + 30.3M) | 2106 B | 10.91 MiB | 3 | 2.06 ms | 23.11 ms |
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

**pgdorm** `0.117.0` (pgdorm-wire (Rust)) · **1 RTT** · **43.7M** instr · 4.98 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._pool is not None
    return await self._pool.all(pg.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()))
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **3 RTTs** · **230.8M** instr · 20.16 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        return (await s.scalars(select(_Event).order_by(_Event.door_event_id))).all()
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **3 RTTs** · **277.6M** instr · 23.11 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        return (await s.exec(select(_SMEvent).order_by(col(_SMEvent.door_event_id)))).all()
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **1 RTT** · **196.0M** instr · 14.86 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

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
