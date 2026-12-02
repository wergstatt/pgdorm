# 6 · PostgreSQL ↔ Polars Bridge (`arrow_polars`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 16 · The Polar Bears Arrive](../story/16_arrow_polars_analytics.md)

Export **50,000 rows** from PostgreSQL into a `polars.DataFrame`, and ingest **50,000 rows** from Polars back into PostgreSQL. `pgdorm` decodes and encodes PostgreSQL `COPY BINARY` into columnar Arrow arrays inside Rust (skipping Python row objects), then hands the resulting Apache Arrow `RecordBatch`es to Polars zero-copy via `__arrow_c_stream__`.

## Chart & metrics

![PostgreSQL to Polars export and ingest CPU instructions chart](../assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Exp Instr (C + PG) | Exp Peak Py | Exp RTTs | Ing Instr (C + PG) | Ing Peak Py | Ing RTTs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **540.2M** (226.2M + 314.0M) | 8.7 KiB | 1 | **965.9M** (254.2M + 711.7M) | 7.0 KiB | 2 |
| Django ORM | **1.88B** (1.53B + 353.1M) | 31.44 MiB | 1 | **12.82B** (11.36B + 1.46B) | 43.35 MiB | 3 |
| Piccolo ORM | **2.12B** (1.84B + 281.8M) | 32.22 MiB | 2 | **23.54B** (19.67B + 3.87B) | 34.56 MiB | 12 |
| SQLDataclass | **2.26B** (1.90B + 359.6M) | 18.75 MiB | 3 | **12.61B** (6.61B + 6.00B) | 26.88 MiB | 7 |
| Peewee | **2.33B** (2.01B + 316.9M) | 26.63 MiB | 1 | **14.60B** (12.83B + 1.78B) | 41.88 MiB | 7 |
| SQLAlchemy 2 | **2.63B** (2.35B + 284.2M) | 31.16 MiB | 3 | **7.66B** (4.93B + 2.73B) | 31.41 MiB | 7 |
| Tortoise ORM | **2.71B** (2.40B + 312.3M) | 32.70 MiB | 2 | **11.04B** (7.84B + 3.19B) | 30.05 MiB | 4 |
| SQLModel | **5.99B** (5.69B + 304.7M) | 110.61 MiB | 3 | **7.72B** (4.97B + 2.75B) | 31.41 MiB | 7 |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why Polars ingest is <!-- dorm:benchval arrow_polars.ingest.ratio_range -->8×–24×<!-- /dorm:benchval --> fewer CPU instructions**
>
> Peer ORMs must convert 50,000 columnar Polars rows into 50,000 Python `dict`s or model instances, encode each parameter, and ship chunked multi-row `INSERT`s across the wire. `pgdorm`'s `copy_from_arrow()` reads the Arrow C Stream buffers directly inside Rust and streams binary `COPY FROM STDIN (FORMAT binary)` straight into PostgreSQL — peaking at **<!-- dorm:benchval arrow_polars.ingest.pgdorm.peak_py -->7.0 KiB<!-- /dorm:benchval -->** of Python heap instead of <!-- dorm:benchval arrow_polars.ingest.peers.peak_py_range -->26.88 MiB–43.35 MiB<!-- /dorm:benchval -->. (Arrow buffers and the temporary `COPY` decode buffer live in compact native Rust memory outside Python `tracemalloc`.)

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code arrow_polars -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.8.0` (pgdorm-wire (Rust)) · Export **226.2M** (1 RTT) · Ingest **254.2M** (2 RTTs) · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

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

**SQLAlchemy 2** `2.1.9` (asyncpg) · Export **2.35B** (3 RTT) · Ingest **4.93B** (7 RTTs) · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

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
    chunk_size = PG_MAX_PARAMS // 5
    async with self._session_factory() as s, s.begin():
        for i in range(0, len(dicts), chunk_size):
            await s.execute(insert(_Event), dicts[i : i + chunk_size])
    return df.height
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · Export **5.69B** (3 RTT) · Ingest **4.97B** (7 RTTs) · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        rows = (await s.exec(select(_SMEvent).order_by(col(_SMEvent.bench_event_id)))).all()
    return pl.DataFrame([r.model_dump() for r in rows])


async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
    assert self._session_factory is not None
    dicts = df.to_dicts()
    chunk_size = PG_MAX_PARAMS // 5
    async with self._session_factory() as s, s.begin():
        for i in range(0, len(dicts), chunk_size):
            await s.execute(insert(_SMEvent), dicts[i : i + chunk_size])
    return df.height
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (psycopg3 (sync)) · Export **1.90B** (3 RTT) · Ingest **6.61B** (7 RTTs) · [`sqldataclass_adapter.py`](../../bench/adapters/sqldataclass_adapter.py)

```python title="bench/adapters/sqldataclass_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    assert self._engine is not None
    with self._engine.connect() as conn:
        rows = load_all(
            conn,
            select(SdEvent.__table__).order_by(SdEvent.__table__.c.bench_event_id),
            SdEvent,
        )
    return pl.DataFrame(
        {
            "category": [r.category for r in rows],
            "code": pl.Series([r.code for r in rows], dtype=pl.Int32),
            "amount": pl.Series([r.amount for r in rows], dtype=pl.Decimal(12, 2)),
            "active": [r.active for r in rows],
            "recorded_at": pl.Series(
                [r.recorded_at for r in rows], dtype=pl.Datetime("us", "UTC")
            ),
        }
    )


async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
    assert self._engine is not None
    payload = df.to_dicts()
    chunk = max(1, _PG_MAX_PARAMS // 5)
    with self._engine.begin() as conn:
        for i in range(0, len(payload), chunk):
            insert_many(conn, SdEvent, payload[i : i + chunk])
    return df.height
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · Export **1.53B** (1 RTT) · Ingest **11.36B** (3 RTTs) · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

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

**Tortoise ORM** `1.1.9` (asyncpg) · Export **2.40B** (2 RTT) · Ingest **7.84B** (4 RTTs) · [`tortoise_adapter.py`](../../bench/adapters/tortoise_adapter.py)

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

**Piccolo ORM** `1.39.0` (asyncpg) · Export **1.84B** (2 RTT) · Ingest **19.67B** (12 RTTs) · [`piccolo_adapter.py`](../../bench/adapters/piccolo_adapter.py)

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

**Peewee** `4.5.3` (psycopg3) · Export **2.01B** (1 RTT) · Ingest **12.83B** (7 RTTs) · [`peewee_adapter.py`](../../bench/adapters/peewee_adapter.py)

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
