# 11 · Repeated-PK Service Lookups (`identity_map_read`)

[← All benchmarks](index.md) · **Related field note:** [Field Note 1 · Unit of Work & Identity Map](../story/field_notes_uow_and_identity_map.md)

Run **three independent service helpers** (e.g., auth check, pricing tier, and audit banner) inside **one request transaction**, where each helper looks up the same **30 guests by primary key** (`90` logical PK lookups total).

This is a **genuine, everyday architectural trade-off where Identity Map ORMs outshine `pgdorm`**:

- **Identity Map ORMs** (SQLAlchemy 2 and SQLModel using `AsyncSession.get()`) query PostgreSQL on pass 1 (`30` rows), retain the loaded instances in the session's Identity Map, and serve passes 2 and 3 straight from RAM in **0 extra round trips**.
- **Stateless ORMs** (`pgdorm`, Django ORM) intentionally keep **no** hidden session cache. Naive service layers that repeatedly query by PK hit PostgreSQL all **90 times**.

## Chart & metrics

![Repeated-PK service lookups total CPU instructions chart](../assets/art/diagrams/bench-identity-map.svg)

<!-- dorm:bench identity_map_read -->
| ORM | Instr (Client + PG) | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: |
| SQLAlchemy 2 | **46.3M** (27.3M + 19.0M) | 32 | 0.38 ms | 14.88 ms |
| SQLModel | **46.9M** (27.7M + 19.1M) | 32 | 0.40 ms | 16.43 ms |
| **pgdorm** | **99.0M** (53.4M + 45.6M) | 91 | 1.15 ms | 28.43 ms |
| Django ORM | **142.7M** (79.6M + 63.1M) | 92 | 1.14 ms | 40.03 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why `pgdorm` stays stateless — and the idiomatic pattern**
>
> `pgdorm` omits an Identity Map on purpose so queries never return stale cached rows after concurrent updates or `RETURNING` mutations, and memory never balloons across long-lived loops ([Field Note 1](../story/field_notes_uow_and_identity_map.md)). When multiple service helpers need the same entities in a single request, fetch them once at the request boundary (e.g., `pg.select(Guest).where(Guest.guest_id.in_any(ids))` in **1 RTT**) and pass the immutable slotted models down explicitly.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code identity_map_read -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.117.0` (pgdorm-wire (Rust)) · **91 RTTs** · **53.4M** instr · 28.43 ms · [`pgdorm_adapter.py`](../../bench/adapters/stay_pgdorm.py)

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

**SQLAlchemy 2** `2.1.10` (asyncpg) · **32 RTTs** · **27.3M** instr · 14.88 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/stay_sa.py)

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

**SQLModel** `0.0.50` (asyncpg) · **32 RTTs** · **27.7M** instr · 16.43 ms · [`sqlmodel_adapter.py`](../../bench/adapters/stay_sqlmodel.py)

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

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **92 RTTs** · **79.6M** instr · 40.03 ms · [`django_adapter.py`](../../bench/adapters/stay_django.py)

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
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 10 · Single-Row Lookup](point-lookup.md) | [Where pgdorm Does Not Win →](trade-offs.md) |
<!-- /dorm:nav -->
