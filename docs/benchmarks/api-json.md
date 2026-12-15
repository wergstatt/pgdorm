# 4 · API JSON Endpoint (`api_json`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 18 · The Booking Desk API](../story/18_web_api_and_telemetry.md)

Query **2,000 rows** and return a verified UTF-8 JSON byte payload ready for an HTTP response. We measure **both** `pgdorm`'s zero-hydration `pool.json()` (Rust encodes PostgreSQL binary wire tuples straight into UTF-8 JSON bytes) **and** `pgdorm` hydrating `__slots__` models + Pydantic `TypeAdapter.dump_json()` so you can compare apples-to-apples hydration alongside the zero-hydration path.

## Chart & metrics

![API JSON endpoint CPU instructions chart](../assets/art/diagrams/bench-api-json.svg)

<!-- dorm:bench api_json -->
| ORM / Path | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **18.8M** (6.1M + 12.6M) | 259.2 KiB | 1 | 1.02 ms | 2.17 ms |
| Django ORM | **96.4M** (81.2M + 15.2M) | 1.77 MiB | 1 | 1.27 ms | 6.93 ms |
| SQLAlchemy 2 | **134.7M** (120.8M + 13.9M) | 3.97 MiB | 3 | 1.85 ms | 12.10 ms |
| SQLModel | **160.8M** (146.6M + 14.2M) | 4.43 MiB | 3 | 1.05 ms | 14.48 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Skipping Python object allocation for read-only HTTP responses**
>
> Read-only REST endpoints spend most of their CPU hydrating ORM objects only to serialize them to JSON and immediately throw every Python object away. `pool.json()` keeps the exact same typed `pg.select(...)` query AST and binary wire decode, but writes UTF-8 JSON directly inside Rust (`<!-- dorm:benchval api_json.pgdorm.peak_py -->259.2 KiB<!-- /dorm:benchval -->` peak Python heap).
>
> **Install footprint:** both `pool.json()` and `pool.json(mode="server")` are built into the `2.48 MiB` base `pgdorm` wheel with zero third-party dependencies. The `pool.all() + Pydantic` comparison path requires the optional `pgdorm[pydantic]` extra (`+2.56 MiB` wheel / `+6.83 MiB` unpacked across `pydantic` and `pydantic-core` — zero extra cost if your application already depends on Pydantic or FastAPI). See [Package & Wheel Footprint](package-footprint.md).

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code api_json -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.117.0` (pgdorm-wire (Rust)) · **1 RTT** · **6.1M** instr (`pool.json()`) / **57.4M** instr (OLTP+Pydantic) · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
_TA_EVENTS = TypeAdapter(list[DoorEvent])


async def api_json_events(self, limit: int) -> bytes:
    assert self._pool is not None
    return await self._pool.json(
        pg.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()).limit(limit)
    )


async def api_json_server(self, limit: int) -> bytes:
    assert self._pool is not None
    return await self._pool.json(
        pg.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()).limit(limit),
        mode=pg.enums.JsonMode.SERVER,
    )


async def api_json_events_pydantic(self, limit: int) -> bytes:
    assert self._pool is not None
    rows = await self._pool.all(
        pg.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()).limit(limit)
    )
    return _TA_EVENTS.dump_json(rows)
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **3 RTTs** · **120.8M** instr · 12.10 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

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

**SQLModel** `0.0.50` (asyncpg) · **3 RTTs** · **146.6M** instr · 14.48 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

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

**Django ORM** `6.1.4` (psycopg3) · **1 RTT** · **81.2M** instr · 6.93 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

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
| [← 9 · Deep Stay Graph](deep-join-graph.md) | [8 · Nested JSON API →](nested-json-api.md) |
<!-- /dorm:nav -->
