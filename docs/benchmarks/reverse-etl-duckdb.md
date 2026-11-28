# 10 · Reverse ETL via DuckDB (`reverse_etl_duckdb`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 17 · ETL, Lakehouse & Reverse ETL](../story/17_arrow_duckdb_lakehouse.md)

Extract **20,000 events** from PostgreSQL into an in-process **DuckDB** analytical query (`GROUP BY` into 200 SKU/category summary buckets) and write the curated summaries **back into PostgreSQL** (updating 100 existing buckets and inserting 100 new buckets, returning verified totals). `pgdorm` streams `COPY BINARY` straight into Arrow C Stream → DuckDB → `COPY BINARY` into `pg_temp` → `MERGE … RETURNING` without materializing 20,000 Python row dicts.

## Chart & metrics

![Reverse ETL via DuckDB CPU instructions chart](../assets/art/diagrams/bench-reverse-etl.svg)

<!-- dorm:bench reverse_etl_duckdb -->
| ORM | Instr | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 250.5M | 82.5 KiB | 5 | 21.82 ms | 32.11 ms |
| Django ORM | 794.9M | 12.56 MiB | 5 | 17.52 ms | 78.52 ms |
| Piccolo ORM | 952.4M | 12.79 MiB | 6 | 10.79 ms | 74.72 ms |
| Peewee | 997.4M | 10.64 MiB | 4 | 10.91 ms | 83.68 ms |
| Tortoise ORM | 1.15B | 13.29 MiB | 7 | 14.87 ms | 95.37 ms |
| SQLAlchemy 2 | 1.24B | 12.63 MiB | 6 | 16.47 ms | 106.5 ms |
| SQLModel | 2.38B | 44.49 MiB | 6 | 15.84 ms | 188.9 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Zero-CSV, zero-dict lakehouse round trips**
>
> Because both `pgdorm` and DuckDB speak the Arrow C Stream interface natively, 20,000 rows flow from PostgreSQL `COPY BINARY` into DuckDB and the 200 aggregated buckets flow right back into a `pg_temp` staging table with only **<!-- dorm:benchval reverse_etl_duckdb.pgdorm.peak_py -->82.5 KiB<!-- /dorm:benchval -->** of peak Python heap (compared to 10–44 MiB for row/dict ORM loops). Notice the honest RTT trade-off: `pgdorm` takes **5 RTTs** (`copy_to_arrow` + `tx.stage` + 2-RTT `COPY FROM STDIN` + `MERGE … RETURNING`) versus Peewee's **4 RTTs** (`INSERT … ON CONFLICT`), trading 1 extra RTT and slightly higher server-side staging time for **3.2×–9.5× lower client CPU** and near-zero Python GC pressure.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code reverse_etl_duckdb -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.1.0` (pgdorm-wire (Rust)) · **5 RTTs** · **250.5M** instr · 32.11 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
_MERGE_SUMMARY_STMT = (
    pg.merge(BenchSkuSummary)
    .using(BenchSummaryStage)
    .on(BenchSkuSummary.bucket_key)
    .when_matched_update(
        event_count=BenchSummaryStage.event_count,
        total_amount=BenchSummaryStage.total_amount,
        avg_amount=BenchSummaryStage.avg_amount,
    )
    .when_not_matched_insert(
        bucket_key=BenchSummaryStage.bucket_key,
        event_count=BenchSummaryStage.event_count,
        total_amount=BenchSummaryStage.total_amount,
        avg_amount=BenchSummaryStage.avg_amount,
    )
    .returning(
        BenchSkuSummary.bucket_key,
        BenchSkuSummary.event_count,
        BenchSkuSummary.total_amount,
    )
)


async def reverse_etl_duckdb(self, buckets_per_cat: int) -> list[SummaryRow]:
    assert self._pool is not None
    pg_stream = await self._pool.copy_to_arrow(
        pg.select(BenchEvent).order_by(BenchEvent.bench_event_id.asc())
    )
    events_arrow = pa.table(pg_stream)
    con = duckdb.connect()
    try:
        events_rel = con.from_arrow(events_arrow)
        _ = events_rel
        curated = con.sql(reverse_etl_duckdb_sql(buckets_per_cat))
        async with self._pool.transaction() as tx:
            await tx.stage(BenchSummaryStage, [], analyze=False)
            await tx.copy_from_arrow(BenchSummaryStage, curated)
            async with tx.pipeline(commit=True) as pipe:
                h_merged = pipe.add(_MERGE_SUMMARY_STMT)
        return [(str(k), int(cnt), Decimal(tot)) for k, cnt, tot in h_merged.all()]
    finally:
        con.close()
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **6 RTTs** · **1.24B** instr · 106.5 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def reverse_etl_duckdb(self, buckets_per_cat: int) -> list[SummaryRow]:
    assert self._session_factory is not None
    events_df = await self.export_events_to_polars()
    con = duckdb.connect()
    try:
        events_rel = con.from_arrow(events_df.to_arrow())
        _ = events_rel
        dicts = con.sql(reverse_etl_duckdb_sql(buckets_per_cat)).pl().to_dicts()
    finally:
        con.close()
    stmt = pg_insert(_SkuSummary).values(dicts)
    upsert = stmt.on_conflict_do_update(
        index_elements=[_SkuSummary.bucket_key],
        set_={
            "event_count": stmt.excluded.event_count,
            "total_amount": stmt.excluded.total_amount,
            "avg_amount": stmt.excluded.avg_amount,
        },
    ).returning(_SkuSummary.bucket_key, _SkuSummary.event_count, _SkuSummary.total_amount)
    async with self._session_factory() as s, s.begin():
        rows = (await s.execute(upsert)).all()
    return [(str(k), int(cnt), Decimal(tot)) for k, cnt, tot in rows]
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **6 RTTs** · **2.38B** instr · 188.9 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def reverse_etl_duckdb(self, buckets_per_cat: int) -> list[SummaryRow]:
    assert self._session_factory is not None
    events_df = await self.export_events_to_polars()
    con = duckdb.connect()
    try:
        events_rel = con.from_arrow(events_df.to_arrow())
        _ = events_rel
        dicts = con.sql(reverse_etl_duckdb_sql(buckets_per_cat)).pl().to_dicts()
    finally:
        con.close()
    stmt = pg_insert(_SMSkuSummary).values(dicts)
    upsert = stmt.on_conflict_do_update(
        index_elements=[col(_SMSkuSummary.bucket_key)],
        set_={
            "event_count": stmt.excluded.event_count,
            "total_amount": stmt.excluded.total_amount,
            "avg_amount": stmt.excluded.avg_amount,
        },
    ).returning(
        col(_SMSkuSummary.bucket_key),
        col(_SMSkuSummary.event_count),
        col(_SMSkuSummary.total_amount),
    )
    async with self._session_factory() as s, s.begin():
        rows = (await s.execute(upsert)).all()
    return [(str(k), int(cnt), Decimal(tot)) for k, cnt, tot in rows]
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **5 RTTs** · **794.9M** instr · 78.52 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

```python title="bench/adapters/django_adapter.py"
async def reverse_etl_duckdb(self, buckets_per_cat: int) -> list[SummaryRow]:
    assert self._SkuSummary is not None
    events_df = await self.export_events_to_polars()
    con = duckdb.connect()
    try:
        events_rel = con.from_arrow(events_df.to_arrow())
        _ = events_rel
        dicts = con.sql(reverse_etl_duckdb_sql(buckets_per_cat)).pl().to_dicts()
    finally:
        con.close()
    objs = [self._SkuSummary(**d) for d in dicts]
    with transaction.atomic():
        self._SkuSummary.objects.bulk_create(
            objs,
            update_conflicts=True,
            unique_fields=["bucket_key"],
            update_fields=["event_count", "total_amount", "avg_amount"],
        )
        rows = list(
            self._SkuSummary.objects.order_by("bucket_key").values_list(
                "bucket_key", "event_count", "total_amount"
            )
        )
    return [(str(k), int(cnt), Decimal(tot)) for k, cnt, tot in rows]
```

</details>

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **7 RTTs** · **1.15B** instr · 95.37 ms · [`tortoise_adapter.py`](../../bench/adapters/tortoise_adapter.py)

```python title="bench/adapters/tortoise_adapter.py"
async def reverse_etl_duckdb(self, buckets_per_cat: int) -> list[SummaryRow]:
    events_df = await self.export_events_to_polars()
    con = duckdb.connect()
    try:
        events_rel = con.from_arrow(events_df.to_arrow())
        _ = events_rel
        dicts = con.sql(reverse_etl_duckdb_sql(buckets_per_cat)).pl().to_dicts()
    finally:
        con.close()
    objs = [_TSkuSummary(**d) for d in dicts]
    async with in_transaction() as conn:
        await _TSkuSummary.bulk_create(
            objs,
            on_conflict=["bucket_key"],
            update_fields=["event_count", "total_amount", "avg_amount"],
            using_db=conn,
        )
        rows = (
            await _TSkuSummary.all()
            .using_db(conn)
            .order_by("bucket_key")
            .values_list("bucket_key", "event_count", "total_amount")
        )
    return [(str(k), int(cnt), Decimal(tot)) for k, cnt, tot in rows]
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **6 RTTs** · **952.4M** instr · 74.72 ms · [`piccolo_adapter.py`](../../bench/adapters/piccolo_adapter.py)

```python title="bench/adapters/piccolo_adapter.py"
async def reverse_etl_duckdb(self, buckets_per_cat: int) -> list[SummaryRow]:
    assert self._engine is not None
    events_df = await self.export_events_to_polars()
    con = duckdb.connect()
    try:
        events_rel = con.from_arrow(events_df.to_arrow())
        _ = events_rel
        dicts = con.sql(reverse_etl_duckdb_sql(buckets_per_cat)).pl().to_dicts()
    finally:
        con.close()
    objs = [self._SkuSummary(**d) for d in dicts]
    async with self._engine.transaction():
        rows = (
            await self._SkuSummary.insert(*objs)
            .on_conflict(
                target=self._SkuSummary.bucket_key,
                action="DO UPDATE",
                values=[
                    self._SkuSummary.event_count,
                    self._SkuSummary.total_amount,
                    self._SkuSummary.avg_amount,
                ],
            )
            .returning(
                self._SkuSummary.bucket_key,
                self._SkuSummary.event_count,
                self._SkuSummary.total_amount,
            )
        )
    return [
        (str(r["bucket_key"]), int(r["event_count"]), Decimal(r["total_amount"])) for r in rows
    ]
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **4 RTTs** · **997.4M** instr · 83.68 ms · [`peewee_adapter.py`](../../bench/adapters/peewee_adapter.py)

```python title="bench/adapters/peewee_adapter.py"
async def reverse_etl_duckdb(self, buckets_per_cat: int) -> list[SummaryRow]:
    assert self._db is not None
    events_df = await self.export_events_to_polars()
    con = duckdb.connect()
    try:
        events_rel = con.from_arrow(events_df.to_arrow())
        _ = events_rel
        dicts = con.sql(reverse_etl_duckdb_sql(buckets_per_cat)).pl().to_dicts()
    finally:
        con.close()
    with self._db.atomic():
        rows = list(
            _PWSkuSummary.insert_many(dicts)
            .on_conflict(
                conflict_target=[_PWSkuSummary.bucket_key],
                preserve=[
                    _PWSkuSummary.event_count,
                    _PWSkuSummary.total_amount,
                    _PWSkuSummary.avg_amount,
                ],
            )
            .returning(
                _PWSkuSummary.bucket_key,
                _PWSkuSummary.event_count,
                _PWSkuSummary.total_amount,
            )
            .tuples()
            .execute()
        )
    return [(str(k), int(cnt), Decimal(tot)) for k, cnt, tot in rows]
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 9 · Nested JSON API](nested-json-api.md) | [Assimilation →](../assimilation/index.md) |
<!-- /dorm:nav -->
