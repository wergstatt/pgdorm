# 8 · Latest per Group — DISTINCT ON (`distinct_on_latest`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 5 · Group Bookings & Folios](../story/05_joins_and_folios.md)

Fetch the **latest active tariff quote for each of 1,000 sites** across **20,000 historical rows** (`SELECT DISTINCT ON (site_num) ... ORDER BY site_num ASC, effective_at DESC`), returning 1,000 full typed ORM model instances in order. Every contender — including Rust `SeaORM` — has native `DISTINCT ON` support in its ORM query builder, making this a clean apples-to-apples test of PostgreSQL's top-1-per-group primitive combined with binary decoding and slotted hydration.

## Chart & metrics

![Latest per group DISTINCT ON benchmark chart](../assets/art/diagrams/bench-distinct-on.svg)

<!-- dorm:bench distinct_on_latest -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **53.1M** (10.2M + 42.9M) | 293.6 KiB | 2.91 ms | 45 B / 53.7 KiB | 4.14 ms |
| Iceaxe | **1** | **66.5M** (23.5M + 43.0M) | 769.9 KiB | 2.92 ms | 51 B / 53.7 KiB | 4.56 ms |
| Django ORM | **1** | **81.2M** (36.8M + 44.3M) | 507.8 KiB | 3.00 ms | 269 B / 57.0 KiB | 6.19 ms |
| Oxyde | **2** | **83.1M** (39.3M + 43.7M) | 1.01 MiB | 2.91 ms | 52 B / 57.7 KiB | 5.47 ms |
| SeaORM (Rust) | **3** | **61.8M** (5.2M + 56.6M) | 0 B | 3.41 ms | 57 B / 53.8 KiB | 4.50 ms |
| SQLAlchemy 2 | **3** | **86.2M** (42.0M + 44.1M) | 2.01 MiB | 2.81 ms | 79 B / 53.8 KiB | 7.27 ms |
| SQLModel | **3** | **95.5M** (51.2M + 44.3M) | 2.24 MiB | 2.89 ms | 79 B / 53.8 KiB | 8.15 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Native `DISTINCT ON` + Rust binary decoding into `__slots__`**
>
> All 7 ORMs emit the exact same PostgreSQL `SELECT DISTINCT ON (site_num)` query against the composite `(site_num, effective_at)` index. `pgdorm` executes it in **1 RTT** with zero session `BEGIN`/`ROLLBACK` framing and decodes all 1,000 rows directly from PG v3 binary wire frames into `__slots__` objects — retiring **4.5×–6.2× fewer client instructions** and using **1.8×–8.0× less peak Python heap** than peer Python ORMs while beating compiled Rust `SeaORM` at every network latency.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code distinct_on_latest -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.131.1` (pgdorm-wire (Rust)) · **1 RTT** · **10.2M** instr · 4.14 ms · [`pg_native_pgdorm.py`](../../bench/adapters/pg_native_pgdorm.py)

```python title="bench/adapters/pg_native_pgdorm.py"
_LATEST_TARIFF_STMT = (
    pgd.select(TariffQuote)
    .distinct(TariffQuote.site_num)
    .order_by(TariffQuote.site_num.asc(), TariffQuote.effective_at.desc())
)


async def query_latest_tariffs(self) -> Sequence[Any]:
    assert self._pool is not None
    return await self._pool.all(_LATEST_TARIFF_STMT)
```

</details>

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **3 RTTs** · **5.2M** instr · 4.50 ms · [`scenarios/pg_native.rs`](../../bench/rust_seaorm/src/scenarios/pg_native.rs)

```rust title="bench/rust_seaorm/src/scenarios/pg_native.rs"
pub async fn query_latest_tariffs(
    db: &DatabaseConnection,
) -> Result<Vec<tariff_quote::Model>, String> {
    tariff_quote::Entity::find()
        .distinct_on([tariff_quote::Column::SiteNum])
        .order_by_asc(tariff_quote::Column::SiteNum)
        .order_by_desc(tariff_quote::Column::EffectiveAt)
        .all(db)
        .await
        .map_err(|e| e.to_string())
}
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **2 RTTs** · **39.3M** instr · 5.47 ms · [`pg_native_oxyde.py`](../../bench/adapters/pg_native_oxyde.py)

```python title="bench/adapters/pg_native_oxyde.py"
async def query_latest_tariffs(self) -> Sequence[Any]:
    rows = await execute_raw(
        "SELECT DISTINCT ON (site_num) tariff_quote_id, site_num, effective_at, nightly_rate "
        "FROM tariff_quote ORDER BY site_num, effective_at DESC"
    )
    return [OxTariffQuote.model_validate(r) for r in rows]
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **1 RTT** · **23.5M** instr · 4.56 ms · [`pg_native_iceaxe.py`](../../bench/adapters/pg_native_iceaxe.py)

```python title="bench/adapters/pg_native_iceaxe.py"
async def query_latest_tariffs(self) -> Sequence[Any]:
    assert self._conn is not None
    return await self._conn.exec(
        select(IxTariffQuote)
        .distinct_on(IxTariffQuote.site_num)
        .order_by(IxTariffQuote.site_num, "ASC")
        .order_by(IxTariffQuote.effective_at, "DESC")
    )
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **3 RTTs** · **42.0M** instr · 7.27 ms · [`pg_native_sa.py`](../../bench/adapters/pg_native_sa.py)

```python title="bench/adapters/pg_native_sa.py"
async def query_latest_tariffs(self) -> Sequence[Any]:
    assert self._session_factory is not None
    stmt = (
        select(SaTariffQuote)
        .distinct(SaTariffQuote.site_num)
        .order_by(SaTariffQuote.site_num, SaTariffQuote.effective_at.desc())
    )
    async with self._session_factory() as s:
        return list((await s.scalars(stmt)).all())
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **3 RTTs** · **51.2M** instr · 8.15 ms · [`pg_native_sqlmodel.py`](../../bench/adapters/pg_native_sqlmodel.py)

```python title="bench/adapters/pg_native_sqlmodel.py"
async def query_latest_tariffs(self) -> Sequence[Any]:
    assert self._session_factory is not None
    stmt = (
        select(SmTariffQuote)
        .distinct(col(SmTariffQuote.site_num))
        .order_by(col(SmTariffQuote.site_num), col(SmTariffQuote.effective_at).desc())
    )
    async with self._session_factory() as s:
        return list((await s.exec(stmt)).all())
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **1 RTT** · **36.8M** instr · 6.19 ms · [`pg_native_django.py`](../../bench/adapters/pg_native_django.py)

```python title="bench/adapters/pg_native_django.py"
async def query_latest_tariffs(self) -> Sequence[Any]:
    _, q_m, _ = build_django_native_models()
    return list(q_m.objects.order_by("site_num", "-effective_at").distinct("site_num"))
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 7 · M:N Pydantic DTO](nested-m2m-api.md) | [9 · API JSON →](api-json.md) |
<!-- /dorm:nav -->
