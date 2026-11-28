# 6 · PostgreSQL ↔ Polars Bridge (`arrow_polars`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 16 · The Polar Bears Arrive](../story/16_arrow_polars_analytics.md)

Export **50,000 rows** from PostgreSQL into a `polars.DataFrame`, and ingest **50,000 rows** from Polars back into PostgreSQL. `pgdorm` decodes and encodes PostgreSQL `COPY BINARY` into columnar Arrow arrays inside Rust (skipping Python row objects), then hands the resulting Apache Arrow `RecordBatch`es to Polars zero-copy via `__arrow_c_stream__`.

## Chart & metrics

![PostgreSQL to Polars export and ingest CPU instructions chart](../assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Exp Instr | Exp Peak Py | Exp RTTs | Ing Instr | Ing Peak Py | Ing RTTs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 249.0M | 8.3 KiB | 1 | 254.8M | 7.0 KiB | 2 |
| Django ORM | 1.53B | 31.44 MiB | 1 | 11.35B | 43.35 MiB | 3 |
| Piccolo ORM | 1.84B | 32.18 MiB | 2 | 19.72B | 34.56 MiB | 12 |
| Peewee | 2.01B | 26.63 MiB | 1 | 12.78B | 41.88 MiB | 7 |
| SQLAlchemy 2 | 2.34B | 31.19 MiB | 3 | 4.92B | 31.41 MiB | 7 |
| Tortoise ORM | 2.41B | 32.73 MiB | 2 | 7.82B | 30.08 MiB | 4 |
| SQLModel | 5.67B | 110.59 MiB | 3 | 4.93B | 31.41 MiB | 7 |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why Polars ingest is <!-- dorm:benchval arrow_polars.ingest.ratio_range -->19×–77×<!-- /dorm:benchval --> fewer CPU instructions**
>
> Peer ORMs must convert 50,000 columnar Polars rows into 50,000 Python `dict`s or model instances, encode each parameter, and ship chunked multi-row `INSERT`s across the wire. `pgdorm`'s `copy_from_arrow()` reads the Arrow C Stream buffers directly inside Rust and streams binary `COPY FROM STDIN (FORMAT binary)` straight into PostgreSQL — peaking at **<!-- dorm:benchval arrow_polars.ingest.pgdorm.peak_py -->7.0 KiB<!-- /dorm:benchval -->** of Python heap instead of <!-- dorm:benchval arrow_polars.ingest.peers.peak_py_range -->30.08 MiB–43.35 MiB<!-- /dorm:benchval -->. (Arrow buffers and the temporary `COPY` decode buffer live in compact native Rust memory outside Python `tracemalloc`.)

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code arrow_polars -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.1.0` (pgdorm-wire (Rust)) · Export **249.0M** (1 RTT) · Ingest **254.8M** (2 RTTs) · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    assert self._pool is not None
    stream = await self._pool.copy_to_arrow(
        pg.select(BenchEvent).order_by(BenchEvent.bench_event_id.asc())
    )
    return pl.DataFrame(stream)


async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
    assert self._pool is not None
    return await self._pool.copy_from_arrow(BenchEvent, df)
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · Export **2.34B** (3 RTT) · Ingest **4.92B** (7 RTTs) · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        rows = (
            (
                await s.execute(
                    select(
                        _Event.bench_event_id,
                        _Event.category,
                        _Event.code,
                        _Event.amount,
                        _Event.active,
                        _Event.recorded_at,
                    ).order_by(_Event.bench_event_id)
                )
            )
            .mappings()
            .all()
        )
    return pl.DataFrame(rows)


async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
    assert self._session_factory is not None
    dicts = df.to_dicts()
    chunk_size = _PG_MAX_PARAMS // 5
    async with self._session_factory() as s, s.begin():
        for i in range(0, len(dicts), chunk_size):
            await s.execute(insert(_Event), dicts[i : i + chunk_size])
    return df.height
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · Export **5.67B** (3 RTT) · Ingest **4.93B** (7 RTTs) · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        rows = (await s.exec(select(_SMEvent).order_by(col(_SMEvent.bench_event_id)))).all()
    return pl.DataFrame([r.model_dump() for r in rows])


async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
    assert self._session_factory is not None
    dicts = df.to_dicts()
    chunk_size = _PG_MAX_PARAMS // 5
    async with self._session_factory() as s, s.begin():
        for i in range(0, len(dicts), chunk_size):
            await s.execute(insert(_SMEvent), dicts[i : i + chunk_size])
    return df.height
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · Export **1.53B** (1 RTT) · Ingest **11.35B** (3 RTTs) · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

```python title="bench/adapters/django_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    assert self._Event is not None
    rows = list(
        self._Event.objects.order_by("bench_event_id").values(
            "bench_event_id", "category", "code", "amount", "active", "recorded_at"
        )
    )
    return pl.DataFrame(rows)


async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
    assert self._Event is not None
    objs = [self._Event(**row) for row in df.iter_rows(named=True)]
    with transaction.atomic():
        self._Event.objects.bulk_create(objs)
    return df.height
```

</details>

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · Export **2.41B** (2 RTT) · Ingest **7.82B** (4 RTTs) · [`tortoise_adapter.py`](../../bench/adapters/tortoise_adapter.py)

```python title="bench/adapters/tortoise_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    rows = (
        await _TEvent.all()
        .order_by("bench_event_id")
        .values("bench_event_id", "category", "code", "amount", "active", "recorded_at")
    )
    return pl.DataFrame(rows)


async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
    objs = [_TEvent(**row) for row in df.iter_rows(named=True)]
    async with in_transaction():
        await _TEvent.bulk_create(objs)
    return df.height
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · Export **1.84B** (2 RTT) · Ingest **19.72B** (12 RTTs) · [`piccolo_adapter.py`](../../bench/adapters/piccolo_adapter.py)

```python title="bench/adapters/piccolo_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    rows = await self._Event.select(
        self._Event.bench_event_id,
        self._Event.category,
        self._Event.code,
        self._Event.amount,
        self._Event.active,
        self._Event.recorded_at,
    ).order_by(self._Event.bench_event_id)
    return pl.DataFrame(rows)


async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
    assert self._engine is not None
    objs = [self._Event(**row) for row in df.iter_rows(named=True)]
    async with self._engine.transaction():
        # 6,000 rows * 5 cols = 30,000 params (< asyncpg's 32,767 int16 parameter limit).
        for i in range(0, len(objs), 6_000):
            await self._Event.insert(*objs[i : i + 6_000])
    return df.height
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · Export **2.01B** (1 RTT) · Ingest **12.78B** (7 RTTs) · [`peewee_adapter.py`](../../bench/adapters/peewee_adapter.py)

```python title="bench/adapters/peewee_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    rows = list(_PWEvent.select().order_by(_PWEvent.bench_event_id).dicts())
    return pl.DataFrame(rows)


async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
    assert self._db is not None
    dicts = df.to_dicts()
    with self._db.atomic():
        for batch in pw.chunked(dicts, 10_000):
            _PWEvent.insert_many(batch).execute()
    return df.height
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 5 · Split Load](split-load.md) | [7 · Nightly Merge →](staging-merge.md) |
<!-- /dorm:nav -->
