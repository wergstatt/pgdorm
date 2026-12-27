# 9 · API JSON Endpoint (`api_json`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 18 · The Booking Desk API](../story/18_web_api_and_telemetry.md)

Query **2,000 rows** and return a verified UTF-8 JSON byte payload ready for an HTTP response. We measure **both** `pgdorm`'s zero-hydration `pool.json()` (defaulting to `JsonMode.SERVER` decorrelated CTE JSON aggregation inside PostgreSQL, with `JsonMode.CLIENT` available as explicit opt-in) **and** `pgdorm` hydrating `__slots__` models + Pydantic `TypeAdapter.dump_json()` so you can compare apples-to-apples hydration alongside the zero-hydration path.

## Chart & metrics

![API JSON endpoint CPU instructions chart](../assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **32.9M** (1.7M + 31.1M) | 269.9 KiB | 1 | 3.97 ms | 6.13 ms |
| SeaORM (Rust) | **35.0M** (20.6M + 14.5M) | 0 B | 3 | 1.01 ms | 2.88 ms |
| Iceaxe | **91.4M** (77.9M + 13.5M) | 2.55 MiB | 1 | 1.49 ms | 6.19 ms |
| Django ORM | **97.0M** (81.5M + 15.5M) | 1.77 MiB | 1 | 1.21 ms | 6.92 ms |
| Oxyde | **109.2M** (95.1M + 14.1M) | 3.47 MiB | 2 | 1.04 ms | 7.50 ms |
| SQLAlchemy 2 | **136.0M** (121.6M + 14.3M) | 3.97 MiB | 3 | 1.44 ms | 10.65 ms |
| SQLModel | **168.8M** (154.3M + 14.4M) | 4.43 MiB | 3 | 0.96 ms | 14.10 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Skipping Python object allocation for read-only HTTP responses**
>
> Read-only REST endpoints spend most of their CPU hydrating ORM objects only to serialize them to JSON and immediately throw every Python object away. `pool.json()` keeps the exact same typed `pgd.select(...)` query AST and aggregates UTF-8 JSON directly inside PostgreSQL (`JsonMode.SERVER` default, `<!-- dorm:benchval api_json.pgdorm.peak_py -->269.9 KiB<!-- /dorm:benchval -->` peak Python heap).
>
> **Install footprint:** both `pool.json()` (`JsonMode.SERVER` default) and `pool.json(mode=pgd.enums.JsonMode.CLIENT)` are built into the universal pure-Python `py3-none-any` `pgdorm` wheel with zero third-party dependencies. The `pool.all() + Pydantic` comparison path requires the optional `pgdorm[pydantic]` extra (`+2.56 MiB` wheel / `+6.83 MiB` unpacked across `pydantic` and `pydantic-core` — zero extra cost if your application already depends on Pydantic or FastAPI). See [Package & Wheel Footprint](package-footprint.md).

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code api_json -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.132.0` (psycopg[binary] (libpq)) · **1 RTT** · **1.7M** instr (`pool.json()`) / **103.3M** instr (OLTP+Pydantic) · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
_TA_EVENTS = TypeAdapter(list[DoorEvent])


async def api_json_events(self, limit: int) -> bytes:
    assert self._pool is not None
    return await self._pool.json(
        pgd.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()).limit(limit)
    )


async def api_json_server(self, limit: int) -> bytes:
    assert self._pool is not None
    return await self._pool.json(
        pgd.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()).limit(limit),
        mode=pgd.enums.JsonMode.SERVER,
    )


async def api_json_events_pydantic(self, limit: int) -> bytes:
    assert self._pool is not None
    rows = await self._pool.all(
        pgd.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()).limit(limit)
    )
    return _TA_EVENTS.dump_json(rows)
```

</details>

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **3 RTTs** · **20.6M** instr · 2.88 ms · [`scenarios/core.rs`](../../bench/rust_seaorm/src/scenarios/core.rs)

```rust title="bench/rust_seaorm/src/scenarios/core.rs"
pub async fn api_json_events(db: &DatabaseConnection, limit: u64) -> Result<Vec<u8>, String> {
    let rows = door_event::Entity::find()
        .order_by_asc(door_event::Column::DoorEventId)
        .limit(limit)
        .all(db)
        .await
        .map_err(|e| e.to_string())?;
    serde_json::to_vec(&rows).map_err(|e| e.to_string())
}
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **2 RTTs** · **95.1M** instr · 7.50 ms · [`oxyde_adapter.py`](../../bench/adapters/oxyde_adapter.py)

```python title="bench/adapters/oxyde_adapter.py"
async def api_json_events(self, limit: int) -> bytes:
    rows = await OxEvent.objects.order_by("door_event_id").limit(limit).all()
    return _TA_OX_EVENTS.dump_json(rows)
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **1 RTT** · **77.9M** instr · 6.19 ms · [`iceaxe_adapter.py`](../../bench/adapters/iceaxe_adapter.py)

```python title="bench/adapters/iceaxe_adapter.py"
async def api_json_events(self, limit: int) -> bytes:
    assert self._conn is not None
    rows = await self._conn.exec(select(_IxEvent).order_by(_IxEvent.door_event_id).limit(limit))
    return _TA_IX_EVENTS.dump_json(rows)
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **3 RTTs** · **121.6M** instr · 10.65 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def api_json_events(self, limit: int) -> bytes:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        rows = (
            await s.scalars(select(_Event).order_by(_Event.door_event_id).limit(limit))
        ).all()
    return _TA_EVENTS.dump_json(rows)
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **3 RTTs** · **154.3M** instr · 14.10 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def api_json_events(self, limit: int) -> bytes:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        rows = (
            await s.exec(select(_SMEvent).order_by(col(_SMEvent.door_event_id)).limit(limit))
        ).all()
    return _TA_SM_EVENTS.dump_json(rows)
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **1 RTT** · **81.5M** instr · 6.92 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

```python title="bench/adapters/django_adapter.py"
async def api_json_events(self, limit: int) -> bytes:
    assert self._Event is not None
    rows = list(
        self._Event.objects.order_by("door_event_id").values(
            "door_event_id", "category", "code", "amount", "active", "recorded_at"
        )[:limit]
    )
    return json.dumps(rows, default=json_default).encode("utf-8")
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 8 · DISTINCT ON Latest](distinct-on-latest.md) | [10 · Nested JSON API →](nested-json-api.md) |
<!-- /dorm:nav -->
