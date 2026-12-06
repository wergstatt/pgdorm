# 2 · Bulk Insert & Plan Hygiene (`bulk_insert`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 3 · The 01:00 Herd](../story/03_bulk_insert_and_upsert.md)

Insert **5,000 rows** with mixed types (`TEXT`, `INT4`, `NUMERIC(12,2)`, `BOOLEAN`, `TIMESTAMPTZ`), then audit distinct SQL shapes sent across **5 varying batch sizes** (`10, 37, 100, 250, 500`) and **5 varying `IN` / `= ANY($1)` list lengths** (`3, 17, 50, 120, 300`). `pgdorm` compiles `insert_many()` to `UNNEST(...) WITH ORDINALITY` and `in_any()` to `= ANY($1)` so PostgreSQL parses, plans, and caches one prepared statement regardless of cardinality.

## Chart & metrics

![Bulk insert CPU instructions and SQL plan shapes chart](../assets/art/diagrams/bench-bulk-insert.svg)

<!-- dorm:bench bulk_insert -->
| ORM | Instr (Client + PG) | RTTs | Server ms | Sent | Ins / IN Shapes | ms (med) |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: |
| **pgdorm** | **249.2M** (125.4M + 123.8M) | 1 | 7.83 ms | 264.3 KiB | 1 / 1 | 19.91 ms |
| SQLAlchemy 2 | **676.0M** (393.8M + 282.2M) | 3 | 11.27 ms | 528.0 KiB | 1 / 5 | 48.04 ms |
| SQLModel | **702.0M** (389.9M + 312.1M) | 3 | 11.06 ms | 528.0 KiB | 1 / 5 | 47.47 ms |
| Tortoise ORM | **1.01B** (684.1M + 329.5M) | 4 | 12.90 ms | 523.2 KiB | 1 / 5 | 71.55 ms |
| SQLDataclass | **1.14B** (559.6M + 584.0M) | 3 | 26.30 ms | 459.1 KiB | 1 / 5 | 75.41 ms |
| Django ORM | **1.21B** (1.05B + 158.4M) | 3 | 10.97 ms | 253.2 KiB | 5 / 5 | 82.92 ms |
| Peewee | **1.53B** (1.16B + 371.4M) | 3 | 9.18 ms | 565.6 KiB | 5 / 5 | 115.0 ms |
| Piccolo ORM | **2.26B** (1.87B + 392.3M) | 4 | 9.51 ms | 522.3 KiB | 5 / 5 | 156.3 ms |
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

**pgdorm** `0.94.0` (pgdorm-wire (Rust)) · **1 RTT** · **125.4M** instr · 19.91 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    assert self._pool is not None
    return await self._pool.execute(pg.insert_many(DoorEvent, rows, by_name=True))


async def in_lookup_events(self, codes: list[int]) -> int:
    assert self._pool is not None
    rows = await self._pool.all(pg.select(DoorEvent).where(DoorEvent.code.in_any(codes)))
    return len(rows)
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **3 RTTs** · **393.8M** instr · 48.04 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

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

**SQLModel** `0.0.50` (asyncpg) · **3 RTTs** · **389.9M** instr · 47.47 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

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

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (psycopg3 (sync)) · **3 RTTs** · **559.6M** instr · 75.41 ms · [`sqldataclass_adapter.py`](../../bench/adapters/sqldataclass_adapter.py)

```python title="bench/adapters/sqldataclass_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    assert self._engine is not None
    payload = event_dicts(rows)
    chunk = max(1, _PG_MAX_PARAMS // 5)
    with self._engine.begin() as conn:
        for i in range(0, len(payload), chunk):
            insert_many(conn, SdEvent, payload[i : i + chunk])
    return len(rows)


async def in_lookup_events(self, codes: list[int]) -> int:
    assert self._engine is not None
    with self._engine.connect() as conn:
        return int(
            conn.execute(
                select(func.count())
                .select_from(SdEvent.__table__)
                .where(SdEvent.__table__.c.code.in_(codes))
            ).scalar_one()
        )
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **3 RTTs** · **1.05B** instr · 82.92 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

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

**Tortoise ORM** `1.1.9` (asyncpg) · **4 RTTs** · **684.1M** instr · 71.55 ms · [`tortoise_adapter.py`](../../bench/adapters/tortoise_adapter.py)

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

**Piccolo ORM** `1.39.0` (asyncpg) · **4 RTTs** · **1.87B** instr · 156.3 ms · [`piccolo_adapter.py`](../../bench/adapters/piccolo_adapter.py)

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

**Peewee** `4.5.3` (psycopg3) · **3 RTTs** · **1.16B** instr · 115.0 ms · [`peewee_adapter.py`](../../bench/adapters/peewee_adapter.py)

```python title="bench/adapters/peewee_adapter.py"
async def bulk_insert_events(self, rows: list[EventInput]) -> int:
    assert self._db is not None
    dicts = event_dicts(rows)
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
