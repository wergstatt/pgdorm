# 3 · Bulk OLTP Read & Slotted Memory (`bulk_read_oltp`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 1 · First Check-In](../story/01_hello_dorm.md)

Hydrate **10,000 typed ORM model instances** in deterministic order. No pipelining, no Arrow, no wire JSON shortcuts — pure PostgreSQL binary wire decoding straight into Python `__slots__` models (`pgdorm`) versus peer ORM hydration and identity-map/session machinery.

## Chart & metrics

![Bulk OLTP read CPU instructions and retained memory per row chart](../assets/art/diagrams/bench-oltp-read.svg)

<!-- dorm:bench bulk_read_oltp -->
| ORM | Instr | Heap/row | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 139.6M | 383 B | 3.66 MiB | 1 | 4.08 ms | 12.61 ms |
| Django ORM | 433.6M | 532 B | 5.89 MiB | 1 | 5.50 ms | 33.27 ms |
| SQLAlchemy 2 | 520.5M | 1844 B | 19.62 MiB | 3 | 4.83 ms | 43.13 ms |
| Peewee | 541.1M | 923 B | 8.89 MiB | 1 | 7.30 ms | 42.60 ms |
| SQLModel | 615.2M | 2078 B | 21.86 MiB | 3 | 7.00 ms | 48.89 ms |
| Tortoise ORM | 739.4M | 552 B | 6.40 MiB | 2 | 4.37 ms | 51.53 ms |
| Piccolo ORM | 788.2M | 535 B | 8.46 MiB | 2 | 6.63 ms | 50.41 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why some peers need 2–3 RTTs for one `SELECT`**
>
> Watching the raw PostgreSQL v3 wire caught two real-world protocol costs you never see in SQL logs:
>
> - **SQLAlchemy 2 & SQLModel (`3 RTTs`)**: `AsyncSession` implicitly issues `BEGIN` before the first `SELECT` and `ROLLBACK` on session close unless explicitly placed in `AUTOCOMMIT` mode.
> - **Tortoise & Piccolo (`2 RTTs`)**: `asyncpg`'s connection pool issues `SELECT pg_advisory_unlock_all(); CLOSE ALL; UNLISTEN *; RESET ALL;` as a second round trip on every `pool.release()`.
> - **`pgdorm` (`1 RTT`)** keeps pooled connections clean **by construction**: no raw SQL execution, no session-mutating functions in `pg.func()`, transaction-scoped `local_settings=`, and immediate discard of non-idle connections on drop — so idle checkouts never pay a `RESET ALL` round trip.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code bulk_read_oltp -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.1.0` (pgdorm-wire (Rust)) · **1 RTT** · **139.6M** instr · 12.61 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._pool is not None
    return await self._pool.all(pg.select(BenchEvent).order_by(BenchEvent.bench_event_id.asc()))
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **3 RTTs** · **520.5M** instr · 43.13 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        return (await s.scalars(select(_Event).order_by(_Event.bench_event_id))).all()
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **3 RTTs** · **615.2M** instr · 48.89 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        return (await s.exec(select(_SMEvent).order_by(col(_SMEvent.bench_event_id)))).all()
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **1 RTT** · **433.6M** instr · 33.27 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

```python title="bench/adapters/django_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    assert self._Event is not None
    return list(self._Event.objects.order_by("bench_event_id"))
```

</details>

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **2 RTTs** · **739.4M** instr · 51.53 ms · [`tortoise_adapter.py`](../../bench/adapters/tortoise_adapter.py)

```python title="bench/adapters/tortoise_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    return await _TEvent.all().order_by("bench_event_id")
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **2 RTTs** · **788.2M** instr · 50.41 ms · [`piccolo_adapter.py`](../../bench/adapters/piccolo_adapter.py)

```python title="bench/adapters/piccolo_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    return await self._Event.objects().order_by(self._Event.bench_event_id)
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **1 RTT** · **541.1M** instr · 42.60 ms · [`peewee_adapter.py`](../../bench/adapters/peewee_adapter.py)

```python title="bench/adapters/peewee_adapter.py"
async def bulk_read_events(self) -> Sequence[Any]:
    return list(_PWEvent.select().order_by(_PWEvent.bench_event_id))
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 2 · Bulk Insert](bulk-insert.md) | [4 · API JSON →](api-json.md) |
<!-- /dorm:nav -->
