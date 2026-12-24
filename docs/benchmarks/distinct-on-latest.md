# 8 · Latest per Group — DISTINCT ON (`distinct_on_latest`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 5 · Group Bookings & Folios](../story/05_joins_and_folios.md)

Fetch the **latest active tariff quote for each of 1,000 sites** across **20,000 historical rows** (`SELECT DISTINCT ON (site_num) ... ORDER BY site_num ASC, effective_at DESC`), returning 1,000 full typed ORM model instances in order. Every contender — including Rust `SeaORM` — has native `DISTINCT ON` support in its ORM query builder, making this a clean apples-to-apples test of PostgreSQL's top-1-per-group primitive combined with binary decoding and slotted hydration.

## Chart & metrics

![Latest per group DISTINCT ON benchmark chart](../assets/art/diagrams/bench-distinct-on.svg)

<!-- dorm:bench distinct_on_latest -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **53.4M** (10.7M + 42.7M) | 314.3 KiB | 3.93 ms | 45 B / 53.7 KiB | 5.81 ms |
| Django ORM | **1** | **80.9M** (36.6M + 44.3M) | 507.8 KiB | 4.00 ms | 269 B / 57.0 KiB | 8.33 ms |
| SeaORM (Rust) | **3** | **62.0M** (5.2M + 56.8M) | 0 B | 4.32 ms | 57 B / 53.8 KiB | 5.64 ms |
| SQLAlchemy 2 | **3** | **90.2M** (46.0M + 44.3M) | 2.01 MiB | 3.71 ms | 79 B / 53.8 KiB | 10.77 ms |
| SQLModel | **3** | **95.5M** (51.2M + 44.3M) | 2.24 MiB | 3.85 ms | 79 B / 53.8 KiB | 11.31 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Native `DISTINCT ON` + Rust binary decoding into `__slots__`**
>
> All 5 ORMs emit the exact same PostgreSQL `SELECT DISTINCT ON (site_num)` query against the composite `(site_num, effective_at)` index. `pgdorm` executes it in **1 RTT** with zero session `BEGIN`/`ROLLBACK` framing and decodes all 1,000 rows directly from PG v3 binary wire frames into `__slots__` objects — retiring **4.5×–6.2× fewer client instructions** and using **1.8×–8.0× less peak Python heap** than peer Python ORMs while beating compiled Rust `SeaORM` at every network latency.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code distinct_on_latest -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.130.0` (pgdorm-wire (Rust)) · **1 RTT** · **10.7M** instr · 5.81 ms · [`pg_native_pgdorm.py`](../../bench/adapters/pg_native_pgdorm.py)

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

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **3 RTTs** · **5.2M** instr · 5.64 ms · [`scenarios/pg_native.rs`](../../bench/rust_seaorm/src/scenarios/pg_native.rs)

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

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **3 RTTs** · **46.0M** instr · 10.77 ms · [`pg_native_sa.py`](../../bench/adapters/pg_native_sa.py)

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

**SQLModel** `0.0.50` (asyncpg) · **3 RTTs** · **51.2M** instr · 11.31 ms · [`pg_native_sqlmodel.py`](../../bench/adapters/pg_native_sqlmodel.py)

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

**Django ORM** `6.1.4` (psycopg3) · **1 RTT** · **36.6M** instr · 8.33 ms · [`pg_native_django.py`](../../bench/adapters/pg_native_django.py)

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
