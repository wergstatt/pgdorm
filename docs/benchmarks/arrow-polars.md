# 6 · PostgreSQL ↔ Polars Bridge (`arrow_polars`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 16 · The Polar Bears Arrive](../story/16_arrow_polars_analytics.md)

Export **20,000 rows** from PostgreSQL into a `polars.DataFrame`, and ingest **20,000 rows** from Polars back into PostgreSQL. `pgdorm` decodes and encodes PostgreSQL `COPY BINARY` into columnar Arrow arrays inside Rust (skipping Python row objects), then hands the resulting Apache Arrow `RecordBatch`es to Polars zero-copy via `__arrow_c_stream__`.

## Chart & metrics

![PostgreSQL to Polars export and ingest CPU instructions chart](../assets/art/diagrams/bench-arrow-polars.svg)

<!-- dorm:bench arrow_polars -->
| ORM | Exp Instr (C + PG) | Exp Peak Py | Exp RTTs | Ing Instr (C + PG) | Ing Peak Py | Ing RTTs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **217.6M** (92.3M + 125.3M) | 538.0 KiB | 1 | **396.1M** (103.3M + 292.7M) | 535.8 KiB | 2 |
| Django ORM | **749.3M** (609.0M + 140.3M) | 12.56 MiB | 1 | **5.12B** (4.53B + 586.3M) | 17.45 MiB | 3 |
| Piccolo ORM | **862.2M** (738.8M + 123.3M) | 12.77 MiB | 2 | **9.46B** (7.90B + 1.56B) | 20.26 MiB | 7 |
| SQLDataclass | **898.8M** (757.6M + 141.2M) | 7.47 MiB | 3 | **4.93B** (2.70B + 2.23B) | 14.21 MiB | 4 |
| Peewee | **936.6M** (803.8M + 132.8M) | 10.64 MiB | 1 | **5.92B** (5.11B + 810.7M) | 29.18 MiB | 4 |
| SQLAlchemy 2 | **1.06B** (941.9M + 117.3M) | 12.62 MiB | 3 | **3.05B** (1.95B + 1.10B) | 18.73 MiB | 4 |
| Tortoise ORM | **1.09B** (961.7M + 124.8M) | 13.29 MiB | 2 | **4.40B** (3.12B + 1.28B) | 12.32 MiB | 4 |
| SQLModel | **2.22B** (2.10B + 119.3M) | 44.50 MiB | 3 | **3.04B** (1.94B + 1.10B) | 18.73 MiB | 4 |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why Polars ingest is <!-- dorm:benchval arrow_polars.ingest.ratio_range -->8×–24×<!-- /dorm:benchval --> fewer CPU instructions**
>
> Peer ORMs must convert 20,000 columnar Polars rows into 20,000 Python `dict`s or model instances, encode each parameter, and ship chunked multi-row `INSERT`s across the wire. `pgdorm`'s `copy_from_arrow()` reads the Arrow C Stream buffers directly inside Rust and streams binary `COPY FROM STDIN (FORMAT binary)` straight into PostgreSQL — peaking at **<!-- dorm:benchval arrow_polars.ingest.pgdorm.peak_py -->535.8 KiB<!-- /dorm:benchval -->** of Python heap instead of <!-- dorm:benchval arrow_polars.ingest.peers.peak_py_range -->12.32 MiB–29.18 MiB<!-- /dorm:benchval -->. (Arrow buffers and the temporary `COPY` decode buffer live in compact native Rust memory outside Python `tracemalloc`.)
>
> **Install footprint:** `pgdorm`'s Arrow C Stream bridge (`copy_to_arrow()` / `copy_from_arrow()`) is built into the `1.95 MiB` base wheel and hands batches straight to Polars via `__arrow_c_stream__` — no `pyarrow` install is needed for Polars-only pipelines. If you also want `pyarrow.Table` objects via the optional `pgdorm[arrow]` extra, `pyarrow` adds `+35.60 MiB` wheel / `+124.23 MiB` unpacked. See [Package & Wheel Footprint](package-footprint.md).

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code arrow_polars -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.96.0` (pgdorm-wire (Rust)) · Export **92.3M** (1 RTT) · Ingest **103.3M** (2 RTTs) · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    assert self._pool is not None
    stream = await self._pool.copy_to_arrow(
        pg.select(DoorEvent).order_by(DoorEvent.door_event_id.asc())
    )
    return pl.DataFrame(stream)


async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
    assert self._pool is not None
    return await self._pool.copy_from_arrow(DoorEvent, df)
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · Export **941.9M** (3 RTT) · Ingest **1.95B** (4 RTTs) · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        rows = (
            (
                await s.execute(
                    select(
                        _Event.door_event_id,
                        _Event.category,
                        _Event.code,
                        _Event.amount,
                        _Event.active,
                        _Event.recorded_at,
                    ).order_by(_Event.door_event_id)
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

**SQLModel** `0.0.50` (asyncpg) · Export **2.10B** (3 RTT) · Ingest **1.94B** (4 RTTs) · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        rows = (await s.exec(select(_SMEvent).order_by(col(_SMEvent.door_event_id)))).all()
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

**SQLDataclass** `0.4.3` (psycopg3 (sync)) · Export **757.6M** (3 RTT) · Ingest **2.70B** (4 RTTs) · [`sqldataclass_adapter.py`](../../bench/adapters/sqldataclass_adapter.py)

```python title="bench/adapters/sqldataclass_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    assert self._engine is not None
    with self._engine.connect() as conn:
        rows = load_all(
            conn,
            select(SdEvent.__table__).order_by(SdEvent.__table__.c.door_event_id),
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

**Django ORM** `6.1.3` (psycopg3) · Export **609.0M** (1 RTT) · Ingest **4.53B** (3 RTTs) · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

```python title="bench/adapters/django_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    assert self._Event is not None
    rows = list(
        self._Event.objects.order_by("door_event_id").values(
            "door_event_id", "category", "code", "amount", "active", "recorded_at"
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

**Tortoise ORM** `1.1.9` (asyncpg) · Export **961.7M** (2 RTT) · Ingest **3.12B** (4 RTTs) · [`tortoise_adapter.py`](../../bench/adapters/tortoise_adapter.py)

```python title="bench/adapters/tortoise_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    rows = (
        await _TEvent.all()
        .order_by("door_event_id")
        .values("door_event_id", "category", "code", "amount", "active", "recorded_at")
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

**Piccolo ORM** `1.39.0` (asyncpg) · Export **738.8M** (2 RTT) · Ingest **7.90B** (7 RTTs) · [`piccolo_adapter.py`](../../bench/adapters/piccolo_adapter.py)

```python title="bench/adapters/piccolo_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    rows = await self._Event.select(
        self._Event.door_event_id,
        self._Event.category,
        self._Event.code,
        self._Event.amount,
        self._Event.active,
        self._Event.recorded_at,
    ).order_by(self._Event.door_event_id)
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

**Peewee** `4.5.3` (psycopg3) · Export **803.8M** (1 RTT) · Ingest **5.11B** (4 RTTs) · [`peewee_adapter.py`](../../bench/adapters/peewee_adapter.py)

```python title="bench/adapters/peewee_adapter.py"
async def export_events_to_polars(self) -> pl.DataFrame:
    rows = list(_PWEvent.select().order_by(_PWEvent.door_event_id).dicts())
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
| [← 8 · Multi-Tenant RLS](rls-tenant-query.md) | [10 · Reverse ETL DuckDB →](reverse-etl-duckdb.md) |
<!-- /dorm:nav -->
