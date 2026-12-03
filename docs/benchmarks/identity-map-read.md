# 13 · Repeated-PK Service Lookups (`identity_map_read`)

[← All benchmarks](index.md) · **Related field note:** [Field Note 1 · Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)

Run **three independent service helpers** (e.g., auth check, pricing tier, and audit banner) inside **one request transaction**, where each helper looks up the same **30 guests by primary key** (`90` logical PK lookups total).

This is a **genuine, everyday architectural trade-off where Identity Map ORMs outshine `pgdorm`**:

- **Identity Map ORMs** (SQLAlchemy 2 and SQLModel using `AsyncSession.get()`) query PostgreSQL on pass 1 (`30` rows), retain the loaded instances in the session's Identity Map, and serve passes 2 and 3 straight from RAM in **0 extra round trips**.
- **Stateless ORMs** (`pgdorm`, Django, Tortoise, Piccolo, Peewee, SQLDataclass) intentionally keep **no** hidden session cache. Naive service layers that repeatedly query by PK hit PostgreSQL all **90 times**.

## Chart & metrics

![Repeated-PK service lookups total CPU instructions chart](../assets/art/diagrams/bench-identity-map.svg)

<!-- dorm:bench identity_map_read -->
| ORM | Instr (Client + PG) | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: |
| SQLAlchemy 2 | **46.3M** (26.8M + 19.5M) | 32 | 0.45 ms | 16.74 ms |
| SQLModel | **47.7M** (27.6M + 20.1M) | 32 | 0.48 ms | 18.15 ms |
| SQLDataclass | **109.9M** (53.2M + 56.7M) | 94 | 1.13 ms | 37.02 ms |
| Piccolo ORM | **119.6M** (64.5M + 55.1M) | 93 | 1.08 ms | 36.64 ms |
| **pgdorm** | **125.8M** (70.0M + 55.8M) | 91 | 1.45 ms | 40.50 ms |
| Peewee | **125.9M** (72.2M + 53.7M) | 92 | 1.09 ms | 39.80 ms |
| Tortoise ORM | **128.0M** (72.8M + 55.2M) | 93 | 1.12 ms | 37.78 ms |
| Django ORM | **139.4M** (76.5M + 62.9M) | 92 | 1.25 ms | 43.88 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why `pgdorm` stays stateless — and the idiomatic pattern**
>
> `pgdorm` omits an Identity Map on purpose so queries never return stale cached rows after concurrent updates or `RETURNING` mutations, and memory never balloons across long-lived loops ([Field Note 1](../story/field_notes_uow_and_identity_map.md)). When multiple service helpers need the same entities in a single request, fetch them once at the request boundary (e.g., `pg.select(Guest).where(Guest.guest_id.in_any(ids))` in **1 RTT**) and pass the immutable slotted models down explicitly.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code identity_map_read -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.10.0` (pgdorm-wire (Rust)) · **91 RTTs** · **70.0M** instr · 40.50 ms · [`pgdorm_adapter.py`](../../bench/adapters/stay_pgdorm.py)

```python title="bench/adapters/stay_pgdorm.py"
async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
    assert self._pool is not None
    out: list[str] = []
    async with self._pool.transaction() as tx:
        for _layer in range(3):
            for gid in ids:
                row = await tx.one(pg.select(Guest).where(Guest.guest_id == gid))
                out.append(f"{row.first_name} {row.last_name}")
    return out
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **32 RTTs** · **26.8M** instr · 16.74 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/stay_sa.py)

```python title="bench/adapters/stay_sa.py"
async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
    assert self._session_factory is not None
    out: list[str] = []
    kept: list[SaGuest] = []
    async with self._session_factory() as s:
        for _layer in range(3):
            for gid in ids:
                row = await s.get(SaGuest, gid)
                assert row is not None
                kept.append(row)
                out.append(f"{row.first_name} {row.last_name}")
    return out
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **32 RTTs** · **27.6M** instr · 18.15 ms · [`sqlmodel_adapter.py`](../../bench/adapters/stay_sqlmodel.py)

```python title="bench/adapters/stay_sqlmodel.py"
async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
    assert self._session_factory is not None
    out: list[str] = []
    kept: list[SmGuest] = []
    async with self._session_factory() as s:
        for _layer in range(3):
            for gid in ids:
                row = await s.get(SmGuest, gid)
                assert row is not None
                kept.append(row)
                out.append(f"{row.first_name} {row.last_name}")
    return out
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (psycopg3 (sync)) · **94 RTTs** · **53.2M** instr · 37.02 ms · [`sqldataclass_adapter.py`](../../bench/adapters/stay_sqldataclass.py)

```python title="bench/adapters/stay_sqldataclass.py"
async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
    assert self._engine is not None
    tbl = SdGuest.__table__
    out: list[str] = []
    with self._engine.connect() as conn:
        for _layer in range(3):
            for gid in ids:
                rows = SdGuest.load_all(conn, where=tbl.c.guest_id == gid)
                out.append(f"{rows[0].first_name} {rows[0].last_name}")
    return out
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **92 RTTs** · **76.5M** instr · 43.88 ms · [`django_adapter.py`](../../bench/adapters/stay_django.py)

```python title="bench/adapters/stay_django.py"
async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
    _, _, _, guest_m, _, _, _, _ = build_django_stay_models()
    out: list[str] = []
    with transaction.atomic():
        for _layer in range(3):
            for gid in ids:
                g = guest_m.objects.get(pk=gid)
                out.append(f"{g.first_name} {g.last_name}")
    return out
```

</details>

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **93 RTTs** · **72.8M** instr · 37.78 ms · [`tortoise_adapter.py`](../../bench/adapters/stay_tortoise.py)

```python title="bench/adapters/stay_tortoise.py"
async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
    out: list[str] = []
    async with in_transaction():
        for _layer in range(3):
            for gid in ids:
                row = await TGuest.get(guest_id=gid)
                out.append(f"{row.first_name} {row.last_name}")
    return out
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **93 RTTs** · **64.5M** instr · 36.64 ms · [`piccolo_adapter.py`](../../bench/adapters/stay_piccolo.py)

```python title="bench/adapters/stay_piccolo.py"
async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
    _, _, _, guest_t, _, _, _, _ = self._stay_tables
    out: list[str] = []
    async with guest_t._meta.db.transaction():
        for _layer in range(3):
            for gid in ids:
                row = await guest_t.objects().where(guest_t.guest_id == gid).first()
                assert row is not None
                out.append(f"{row.first_name} {row.last_name}")
    return out
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **92 RTTs** · **72.2M** instr · 39.80 ms · [`peewee_adapter.py`](../../bench/adapters/stay_peewee.py)

```python title="bench/adapters/stay_peewee.py"
async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
    assert self._db is not None
    _, _, _, guest_m, _, _, _, _ = self._stay_models
    out: list[str] = []
    with self._db.atomic():
        for _layer in range(3):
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
| [← 12 · Single-Row Lookup](point-lookup.md) | [Where pgdorm Does Not Win →](trade-offs.md) |
<!-- /dorm:nav -->
