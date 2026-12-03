# 12 · Single-Row Ad-Hoc Point Lookups (`point_lookup`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

Fetch **1 single row by primary key** using a fresh, un-prepared query (`pg.select(Guest).where(Guest.guest_id == gid)`), without pre-compiling.

This is the simplest everyday ORM query — and an **honest trade-off** where lightweight peers can match or beat ad-hoc `pgdorm` on client CPU: every un-prepared `pgdorm` call builds a fresh typed Python AST and crosses the PyO3 boundary to compile deterministic Rust IR, SQL, and a ShapeHash. Pre-compiling the hot lookup once with `pg.prepare()` removes that per-call AST compilation cost entirely (shown alongside as `pgdorm (pg.prepare())`).

## Chart & metrics

![Single-row ad-hoc point lookups total CPU instructions chart](../assets/art/diagrams/bench-point-lookup.svg)

<!-- dorm:bench point_lookup -->
| ORM | Instr (Client + PG) | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: |
| **pgdorm (`pg.prepare()`)** | **982k** (388k + 594k) | 1 | 0.08 ms | 1.04 ms |
| **pgdorm (ad-hoc)** | **1.5M** (836k + 697k) | 1 | 0.07 ms | 1.32 ms |
| Peewee | **1.7M** (927k + 816k) | 1 | 0.02 ms | 0.88 ms |
| Django ORM | **1.8M** (942k + 812k) | 1 | 0.02 ms | 0.97 ms |
| Tortoise ORM | **2.5M** (1.2M + 1.3M) | 2 | 0.04 ms | 1.21 ms |
| SQLDataclass | **2.9M** (917k + 2.0M) | 3 | 0.04 ms | 1.66 ms |
| Piccolo ORM | **3.3M** (1.1M + 2.1M) | 2 | 0.03 ms | 1.39 ms |
| SQLAlchemy 2 | **3.3M** (1.6M + 1.7M) | 3 | 0.04 ms | 1.90 ms |
| SQLModel | **3.6M** (1.6M + 2.0M) | 3 | 0.06 ms | 2.57 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: When to reach for `pg.prepare()` (or `in_any()`)**
>
> - **Single-row hot endpoints**: hoist `GET_GUEST = pg.prepare(pg.select(Guest).where(Guest.guest_id == pg.param("gid", int)))` to module scope once and bind `GET_GUEST.bind(gid=gid)` at request time — cutting client CPU instructions roughly in half while keeping 100% static typing (see the [Prepared Queries Guide](../guide/prepared-queries.md)).
> - **Loops over known IDs**: whenever you already have a list of IDs, `Guest.guest_id.in_any(ids)` collapses 50 sequential RTTs into **1 RTT** with a single constant `= ANY($1)` prepared shape.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code point_lookup -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.13.0` (pgdorm-wire (Rust)) · **1 RTT** · **836k** instr · 1.32 ms · [`pgdorm_adapter.py`](../../bench/adapters/stay_pgdorm.py)

```python title="bench/adapters/stay_pgdorm.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    assert self._pool is not None
    out: list[str] = []
    for gid in ids:
        row = await self._pool.one(pg.select(Guest).where(Guest.guest_id == gid))
        out.append(f"{row.first_name} {row.last_name}")
    return out


async def point_lookup_guests_prepared(self, ids: list[int]) -> list[str]:
    assert self._pool is not None
    out: list[str] = []
    for gid in ids:
        row = await self._pool.one(_PREP_GUEST.bind(gid=gid))
        out.append(f"{row.first_name} {row.last_name}")
    return out
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **3 RTTs** · **1.6M** instr · 1.90 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/stay_sa.py)

```python title="bench/adapters/stay_sa.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    assert self._session_factory is not None
    out: list[str] = []
    async with self._session_factory() as s:
        for gid in ids:
            row = await s.get(SaGuest, gid)
            assert row is not None
            out.append(f"{row.first_name} {row.last_name}")
    return out
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **3 RTTs** · **1.6M** instr · 2.57 ms · [`sqlmodel_adapter.py`](../../bench/adapters/stay_sqlmodel.py)

```python title="bench/adapters/stay_sqlmodel.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    assert self._session_factory is not None
    out: list[str] = []
    async with self._session_factory() as s:
        for gid in ids:
            row = await s.get(SmGuest, gid)
            assert row is not None
            out.append(f"{row.first_name} {row.last_name}")
    return out
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (psycopg3 (sync)) · **3 RTTs** · **917k** instr · 1.66 ms · [`sqldataclass_adapter.py`](../../bench/adapters/stay_sqldataclass.py)

```python title="bench/adapters/stay_sqldataclass.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    assert self._engine is not None
    tbl = SdGuest.__table__
    out: list[str] = []
    with self._engine.connect() as conn:
        for gid in ids:
            rows = SdGuest.load_all(conn, where=tbl.c.guest_id == gid)
            out.append(f"{rows[0].first_name} {rows[0].last_name}")
    return out
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **1 RTT** · **942k** instr · 0.97 ms · [`django_adapter.py`](../../bench/adapters/stay_django.py)

```python title="bench/adapters/stay_django.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    _, _, _, guest_m, _, _, _, _ = build_django_stay_models()
    out: list[str] = []
    for gid in ids:
        g = guest_m.objects.get(pk=gid)
        out.append(f"{g.first_name} {g.last_name}")
    return out
```

</details>

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **2 RTTs** · **1.2M** instr · 1.21 ms · [`tortoise_adapter.py`](../../bench/adapters/stay_tortoise.py)

```python title="bench/adapters/stay_tortoise.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    out: list[str] = []
    for gid in ids:
        row = await TGuest.get(guest_id=gid)
        out.append(f"{row.first_name} {row.last_name}")
    return out
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **2 RTTs** · **1.1M** instr · 1.39 ms · [`piccolo_adapter.py`](../../bench/adapters/stay_piccolo.py)

```python title="bench/adapters/stay_piccolo.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    _, _, _, guest_t, _, _, _, _ = self._stay_tables
    out: list[str] = []
    for gid in ids:
        row = await guest_t.objects().where(guest_t.guest_id == gid).first()
        assert row is not None
        out.append(f"{row.first_name} {row.last_name}")
    return out
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **1 RTT** · **927k** instr · 0.88 ms · [`peewee_adapter.py`](../../bench/adapters/stay_peewee.py)

```python title="bench/adapters/stay_peewee.py"
async def point_lookup_guests(self, ids: list[int]) -> list[str]:
    _, _, _, guest_m, _, _, _, _ = self._stay_models
    out: list[str] = []
    for gid in ids:
        g = guest_m.get_by_id(gid)
        out.append(f"{g.first_name} {g.last_name}")
    return out
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 15 · Escalation Chain](workflow-escalation.md) | [13 · Identity Map Reads →](identity-map-read.md) |
<!-- /dorm:nav -->
