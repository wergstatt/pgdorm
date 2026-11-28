# 2 · Bulk Insert & Plan Hygiene (`bulk_insert`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Insert **10,000 rows** with mixed types (`TEXT`, `INT4`, `NUMERIC(12,2)`, `BOOLEAN`, `TIMESTAMPTZ`), then audit distinct SQL shapes sent across **5 varying batch sizes** (`10, 37, 100, 250, 500`) and **5 varying `IN` / `= ANY($1)` list lengths** (`3, 17, 50, 120, 300`). `pgdorm` compiles `insert_many()` to `UNNEST(...) WITH ORDINALITY` and `in_any()` to `= ANY($1)` so PostgreSQL parses, plans, and caches one prepared statement regardless of cardinality.

## Chart & metrics

![Bulk insert CPU instructions and SQL plan shapes chart](../assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | 650.5M | 1 | 15.44 ms | 528.5 KiB | 1 / 1 | 60.58 ms |
| SQLAlchemy 2 | 779.3M | 3 | 22.13 ms | 1.03 MiB | 1 / 5 | 89.27 ms |
| SQLModel | 781.0M | 3 | 22.45 ms | 1.03 MiB | 1 / 5 | 90.42 ms |
| Tortoise ORM | 1.38B | 4 | 25.64 ms | 1.02 MiB | 1 / 5 | 140.1 ms |
| Django ORM | 2.10B | 3 | 18.72 ms | 507.2 KiB | 5 / 5 | 159.5 ms |
| Peewee | 2.33B | 3 | 20.30 ms | 1.12 MiB | 5 / 5 | 199.0 ms |
| Piccolo ORM | 3.73B | 5 | 19.80 ms | 1.02 MiB | 5 / 5 | 359.2 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why `1` SQL shape protects prepared statements and plan caches**
>
> Multi-row `VALUES ($1..$5), ($6..$10), ...` and variable-length `WHERE code IN ($1, ..., $N)` emit a different SQL text for every distinct batch or list length — forcing auto-preparing drivers to parse and cache a separate prepared statement per length, splitting query logs, and creating separate `pg_stat_statements` entries for multi-row inserts. (Django 6.1+ also uses `UNNEST` on PostgreSQL under the hood, though its client-side parameter binding still produces 5 distinct wire shapes here.) With binary `UNNEST` and `= ANY($1)` parameters, `pgdorm` guarantees **1 insert shape** and **1 lookup shape** at the protocol level across every batch and list size.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code bulk_insert -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.1.0` (pgdorm-wire (Rust)) · **1 RTT** · **650.5M** instr · 60.58 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    assert self._pool is not None
    models = [
        BenchEvent(
            category=r.category,
            code=r.code,
            amount=r.amount,
            active=r.active,
            recorded_at=r.recorded_at,
        )
        for r in rows
    ]
    return await self._pool.execute(pg.insert_many(BenchEvent, models))


async def in_lookup_events(self, codes: list[int]) -> int:
    assert self._pool is not None
    rows = await self._pool.all(pg.select(BenchEvent).where(BenchEvent.code.in_any(codes)))
    return len(rows)
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **3 RTTs** · **779.3M** instr · 89.27 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    assert self._session_factory is not None
    dicts = [
        {
            "category": r.category,
            "code": r.code,
            "amount": r.amount,
            "active": r.active,
            "recorded_at": r.recorded_at,
        }
        for r in rows
    ]
    chunk_size = _PG_MAX_PARAMS // 5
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

**SQLModel** `0.0.50` (asyncpg) · **3 RTTs** · **781.0M** instr · 90.42 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    assert self._session_factory is not None
    dicts = [
        {
            "category": r.category,
            "code": r.code,
            "amount": r.amount,
            "active": r.active,
            "recorded_at": r.recorded_at,
        }
        for r in rows
    ]
    chunk_size = _PG_MAX_PARAMS // 5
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

**Django ORM** `6.1.3` (psycopg3) · **3 RTTs** · **2.10B** instr · 159.5 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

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

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **4 RTTs** · **1.38B** instr · 140.1 ms · [`tortoise_adapter.py`](../../bench/adapters/tortoise_adapter.py)

```python title="bench/adapters/tortoise_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    objs = [
        _TEvent(
            category=r.category,
            code=r.code,
            amount=r.amount,
            active=r.active,
            recorded_at=r.recorded_at,
        )
        for r in rows
    ]
    async with in_transaction():
        await _TEvent.bulk_create(objs)
    return len(rows)


async def in_lookup_events(self, codes: list[int]) -> int:
    rows = await _TEvent.filter(code__in=codes)
    return len(rows)
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **5 RTTs** · **3.73B** instr · 359.2 ms · [`piccolo_adapter.py`](../../bench/adapters/piccolo_adapter.py)

```python title="bench/adapters/piccolo_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    assert self._engine is not None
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
    async with self._engine.transaction():
        for i in range(0, len(objs), 6_000):
            await self._Event.insert(*objs[i : i + 6_000])
    return len(rows)


async def in_lookup_events(self, codes: list[int]) -> int:
    rows = await self._Event.objects().where(self._Event.code.is_in(codes))
    return len(rows)
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **3 RTTs** · **2.33B** instr · 199.0 ms · [`peewee_adapter.py`](../../bench/adapters/peewee_adapter.py)

```python title="bench/adapters/peewee_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    assert self._db is not None
    dicts = [
        {
            "category": r.category,
            "code": r.code,
            "amount": r.amount,
            "active": r.active,
            "recorded_at": r.recorded_at,
        }
        for r in rows
    ]
    with self._db.atomic():
        # 10k rows * 5 cols = 50,000 params (< 65,535 PG wire parameter limit).
        for batch in pw.chunked(dicts, 10_000):
            _PWEvent.insert_many(batch).execute()
    return len(rows)


async def in_lookup_events(self, codes: list[int]) -> int:
    return len(list(_PWEvent.select().where(_PWEvent.code.in_(codes))))
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 1 · Multi-Stmt Tx](pipeline-tx.md) | [3 · OLTP Read →](bulk-read-oltp.md) |
<!-- /dorm:nav -->
