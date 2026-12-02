# 12 · Single-Row Ad-Hoc Point Lookups (`point_lookup`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

Fetch **50 single rows sequentially by primary key** using fresh, un-prepared queries (`pg.select(StayGuest).where(StayGuest.stay_guest_id == gid)`), without batching into `= ANY($1)` and without pre-compiling.

This is one of the most common everyday ORM loops — and an **honest trade-off** where lightweight peers can match or beat ad-hoc `pgdorm` on 0 ms localhost: every un-prepared `pgdorm` call builds a fresh typed Python AST and crosses the PyO3 boundary to compile deterministic Rust IR, SQL, and a ShapeHash. Pre-compiling the hot lookup once with `pg.prepare()` removes that per-call AST compilation cost entirely (shown alongside as `pgdorm (pg.prepare())`).

## Chart & metrics

![Single-row ad-hoc point lookups total CPU instructions chart](../assets/art/diagrams/bench-point-lookup.svg)

<!-- dorm:bench point_lookup -->
| ORM | Instr (Client + PG) | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: |
| **pgdorm (`pg.prepare()`)** | **48.7M** (18.9M + 29.8M) | 50 | 0.74 ms | 19.29 ms |
| SQLDataclass | **62.7M** (29.9M + 32.9M) | 54 | 0.70 ms | 23.90 ms |
| SQLAlchemy 2 | **69.3M** (37.4M + 31.8M) | 52 | 0.73 ms | 24.34 ms |
| **pgdorm (ad-hoc)** | **69.4M** (38.8M + 30.6M) | 50 | 0.80 ms | 23.26 ms |
| SQLModel | **70.4M** (38.5M + 31.8M) | 52 | 0.69 ms | 26.22 ms |
| Peewee | **74.1M** (39.9M + 34.2M) | 50 | 0.67 ms | 20.80 ms |
| Django ORM | **76.8M** (42.3M + 34.5M) | 50 | 0.71 ms | 23.38 ms |
| Piccolo ORM | **111.0M** (52.0M + 59.0M) | 100 | 0.94 ms | 40.88 ms |
| Tortoise ORM | **114.9M** (56.2M + 58.7M) | 100 | 0.98 ms | 39.88 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: When to reach for `pg.prepare()` (or `in_any()`)**
>
> - **Single-row hot endpoints**: hoist `GET_GUEST = pg.prepare(pg.select(StayGuest).where(StayGuest.stay_guest_id == pg.param("gid", int)))` to module scope once and bind `GET_GUEST.bind(gid=gid)` at request time — cutting client CPU instructions roughly in half while keeping 100% static typing.
> - **Loops over known IDs**: whenever you already have a list of IDs, `StayGuest.stay_guest_id.in_any(ids)` collapses 50 sequential RTTs into **1 RTT** with a single constant `= ANY($1)` prepared shape.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code point_lookup -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.10.0` (pgdorm-wire (Rust)) · **50 RTTs** · **38.8M** instr · 23.26 ms · [`pgdorm_adapter.py`](../../bench/adapters/stay_pgdorm.py)

```python title="bench/adapters/stay_pgdorm.py"
_PREP_STAY_GUEST = pg.prepare(
    pg.select(StayGuest).where(StayGuest.stay_guest_id == pg.param("gid", int))
)


async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    assert self._pool is not None
    out: list[str] = []
    for gid in ids:
        row = await self._pool.one(pg.select(StayGuest).where(StayGuest.stay_guest_id == gid))
        out.append(row.name)
    return out


async def point_lookup_guests_prepared(self, ids: list[int]) -> list[str]:
    assert self._pool is not None
    out: list[str] = []
    for gid in ids:
        row = await self._pool.one(_PREP_STAY_GUEST.bind(gid=gid))
        out.append(row.name)
    return out
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **52 RTTs** · **37.4M** instr · 24.34 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/stay_sa.py)

```python title="bench/adapters/stay_sa.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    assert self._session_factory is not None
    out: list[str] = []
    async with self._session_factory() as s:
        for gid in ids:
            row = await s.get(SaStayGuest, gid)
            assert row is not None
            out.append(row.name)
    return out
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **52 RTTs** · **38.5M** instr · 26.22 ms · [`sqlmodel_adapter.py`](../../bench/adapters/stay_sqlmodel.py)

```python title="bench/adapters/stay_sqlmodel.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    assert self._session_factory is not None
    out: list[str] = []
    async with self._session_factory() as s:
        for gid in ids:
            row = await s.get(SmStayGuest, gid)
            assert row is not None
            out.append(row.name)
    return out
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (psycopg3 (sync)) · **54 RTTs** · **29.9M** instr · 23.90 ms · [`sqldataclass_adapter.py`](../../bench/adapters/stay_sqldataclass.py)

```python title="bench/adapters/stay_sqldataclass.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    assert self._engine is not None
    tbl = SdStayGuest.__table__
    out: list[str] = []
    with self._engine.connect() as conn:
        for gid in ids:
            rows = SdStayGuest.load_all(conn, where=tbl.c.stay_guest_id == gid)
            out.append(rows[0].name)
    return out
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **50 RTTs** · **42.3M** instr · 23.38 ms · [`django_adapter.py`](../../bench/adapters/stay_django.py)

```python title="bench/adapters/stay_django.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    _, _, _, _, guest_m, _, _, _ = build_django_stay_models()
    return [guest_m.objects.get(pk=gid).name for gid in ids]
```

</details>

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **100 RTTs** · **56.2M** instr · 39.88 ms · [`tortoise_adapter.py`](../../bench/adapters/stay_tortoise.py)

```python title="bench/adapters/stay_tortoise.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    out: list[str] = []
    for gid in ids:
        row = await TStayGuest.get(stay_guest_id=gid)
        out.append(row.name)
    return out
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **100 RTTs** · **52.0M** instr · 40.88 ms · [`piccolo_adapter.py`](../../bench/adapters/stay_piccolo.py)

```python title="bench/adapters/stay_piccolo.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    _, _, _, _, guest_t, _, _, _ = self._stay_tables
    out: list[str] = []
    for gid in ids:
        row = await guest_t.objects().where(guest_t.stay_guest_id == gid).first()
        assert row is not None
        out.append(str(row.name))
    return out
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **50 RTTs** · **39.9M** instr · 20.80 ms · [`peewee_adapter.py`](../../bench/adapters/stay_peewee.py)

```python title="bench/adapters/stay_peewee.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    _, _, _, _, guest_m, _, _, _ = self._stay_models
    return [str(guest_m.get_by_id(gid).name) for gid in ids]
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 11 · Deep Stay Graph](deep-join-graph.md) | [13 · Identity Map Reads →](identity-map-read.md) |
<!-- /dorm:nav -->
