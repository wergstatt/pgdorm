# 15 · Rich PostgreSQL Types Codec (`rich_types_codec`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 4 · A Mammoth at the Kiosk](../story/04_column_types_and_ddl.md)

Write **1,000 structured audit envelopes** containing native PostgreSQL **`UUID`**, **`TEXT[]` arrays**, **`TIMESTAMPTZ`**, and **`JSONB`** columns, then read back and validate all matching envelopes (`source = 'desk' AND severity >= 3`) into **typed Pydantic `EnvelopePayload` models** (`isinstance(row.payload, EnvelopePayload)` asserted on every iteration across all 7 ORMs).

## Chart & metrics

![Rich PostgreSQL types codec benchmark chart](../assets/art/diagrams/bench-rich-types.svg)

<!-- dorm:bench rich_types_codec -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **3** | **230.0M** (164.0M + 65.9M) | 877.3 KiB | 9.61 ms | 192.0 KiB / 41.5 KiB | 16.69 ms |
| Django ORM | **4** | **576.4M** (467.1M + 109.3M) | 2.87 MiB | 3.49 ms | 223.8 KiB / 56.9 KiB | 46.36 ms |
| Iceaxe | **4** | **592.8M** (484.1M + 108.6M) | 1.88 MiB | 4.80 ms | 243.6 KiB / 80.2 KiB | 44.92 ms |
| SQLDataclass | **6** | **235.0M** (136.5M + 98.5M) | 1.20 MiB | 4.67 ms | 244.6 KiB / 61.9 KiB | 21.51 ms |
| SQLAlchemy 2 | **6** | **253.1M** (154.0M + 99.1M) | 1.85 MiB | 4.24 ms | 244.6 KiB / 61.9 KiB | 22.97 ms |
| SQLModel | **6** | **254.8M** (156.2M + 98.5M) | 1.85 MiB | 4.19 ms | 244.6 KiB / 61.9 KiB | 22.83 ms |
| Oxyde | **6** | **369.9M** (280.3M + 89.6M) | 2.82 MiB | 4.07 ms | 185.0 KiB / 60.7 KiB | 30.10 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Binary `COPY` + zero-boilerplate typed `JSONB` hydration**
>
> In `pgdorm`, declaring `payload: Col[EnvelopePayload] = pgd.jsonb()` alongside `trace_id: Col[UUID]` and `tags: Col[list[str]]` requires zero custom `TypeDecorator`, custom `JSONField`, or post-query validation loop: `pool.copy_in()` streams native binary `UUID`, `TEXT[]`, `TIMESTAMPTZ`, and `JSONB` frames directly into PostgreSQL, and `pool.all()` decodes binary `JSONB` straight through `pydantic-core` into `EnvelopePayload` instances on lightweight `__slots__` rows.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code rich_types_codec -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.133.0` (psycopg[binary] (libpq)) · **3 RTTs** · **164.0M** instr · 16.69 ms · [`pg_native_pgdorm.py`](../../bench/adapters/pg_native_pgdorm.py)

```python title="bench/adapters/pg_native_pgdorm.py"
class AuditEnvelope(pgd.Table, schema="bench_pgdorm"):
    audit_envelope_id: Col[int] = pgd.pk()
    trace_id: Col[UUID]
    source: Col[str]
    severity: Col[pgd.Int4]
    tags: Col[list[str]]
    payload: Col[EnvelopePayload] = pgd.jsonb()
    created_at: Col[datetime]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Index(cls.source, cls.severity),)


async def rich_types_roundtrip(self, rows: list[AuditEnvelopeInput]) -> Sequence[Any]:
    assert self._pool is not None
    await self._pool.copy_in(AuditEnvelope, rows, by_name=True)
    return await self._pool.all(
        pgd.select(AuditEnvelope)
        .where((AuditEnvelope.source == "desk") & (AuditEnvelope.severity >= 3))
        .order_by(AuditEnvelope.audit_envelope_id.asc())
    )
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (asyncpg) · **6 RTTs** · **136.5M** instr · 21.51 ms · [`pg_native_sqldataclass.py`](../../bench/adapters/pg_native_sqldataclass.py)

```python title="bench/adapters/pg_native_sqldataclass.py"
async def rich_types_roundtrip(self, rows: list[AuditEnvelopeInput]) -> Sequence[Any]:
    assert self._engine is not None
    ta = SdcAuditEnvelope.__table__
    dicts = [
        {
            "trace_id": r.trace_id,
            "source": r.source,
            "severity": r.severity,
            "tags": r.tags,
            "payload": r.payload,
            "created_at": r.created_at,
        }
        for r in rows
    ]
    async with self._engine.begin() as conn:
        await conn.execute(insert(ta), dicts)
    async with self._engine.connect() as conn:
        res = await conn.execute(
            select(ta)
            .where(ta.c.source == "desk", ta.c.severity >= 3)
            .order_by(ta.c.audit_envelope_id)
        )
        return [SdcAuditEnvelope(**dict(r)) for r in res.mappings()]
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **6 RTTs** · **280.3M** instr · 30.10 ms · [`pg_native_oxyde.py`](../../bench/adapters/pg_native_oxyde.py)

```python title="bench/adapters/pg_native_oxyde.py"
async def rich_types_roundtrip(self, rows: list[AuditEnvelopeInput]) -> Sequence[Any]:
    objs = [
        OxAuditEnvelope(
            trace_id=r.trace_id,
            source=r.source,
            severity=r.severity,
            tags=r.tags,
            payload=r.payload,
            created_at=r.created_at,
        )
        for r in rows
    ]
    async with atomic():
        await OxAuditEnvelope.objects.bulk_create(objs, batch_size=_PG_MAX_PARAMS // 6)
    out = await (
        OxAuditEnvelope.objects.filter(source="desk", severity__gte=3)
        .order_by("audit_envelope_id")
        .all()
    )
    for row in out:
        if not isinstance(row.payload, EnvelopePayload):
            row.payload = EnvelopePayload.model_validate(row.payload)
    return out
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **4 RTTs** · **484.1M** instr · 44.92 ms · [`pg_native_iceaxe.py`](../../bench/adapters/pg_native_iceaxe.py)

```python title="bench/adapters/pg_native_iceaxe.py"
async def rich_types_roundtrip(self, rows: list[AuditEnvelopeInput]) -> Sequence[Any]:
    assert self._conn is not None
    objs = [
        IxAuditEnvelope(
            trace_id=r.trace_id,
            source=r.source,
            severity=r.severity,
            tags=r.tags,
            payload=r.payload,
            created_at=r.created_at,
        )
        for r in rows
    ]
    async with self._conn.transaction():
        await self._conn.insert(objs)
    out = await self._conn.exec(
        select(IxAuditEnvelope)
        .where(and_(IxAuditEnvelope.source == "desk", IxAuditEnvelope.severity >= 3))
        .order_by(IxAuditEnvelope.audit_envelope_id, "ASC")
    )
    for row in out:
        if not isinstance(row.payload, EnvelopePayload):
            row.payload = EnvelopePayload.model_validate(row.payload)
    return out
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **6 RTTs** · **154.0M** instr · 22.97 ms · [`pg_native_sa.py`](../../bench/adapters/pg_native_sa.py)

```python title="bench/adapters/pg_native_sa.py"
async def rich_types_roundtrip(self, rows: list[AuditEnvelopeInput]) -> Sequence[Any]:
    assert self._session_factory is not None
    dicts = [
        {
            "trace_id": r.trace_id,
            "source": r.source,
            "severity": r.severity,
            "tags": r.tags,
            "payload": r.payload,
            "created_at": r.created_at,
        }
        for r in rows
    ]
    async with self._session_factory() as s, s.begin():
        await s.execute(insert(SaAuditEnvelope), dicts)
    async with self._session_factory() as s:
        return list(
            (
                await s.scalars(
                    select(SaAuditEnvelope)
                    .where(SaAuditEnvelope.source == "desk", SaAuditEnvelope.severity >= 3)
                    .order_by(SaAuditEnvelope.audit_envelope_id)
                )
            ).all()
        )
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **6 RTTs** · **156.2M** instr · 22.83 ms · [`pg_native_sqlmodel.py`](../../bench/adapters/pg_native_sqlmodel.py)

```python title="bench/adapters/pg_native_sqlmodel.py"
async def rich_types_roundtrip(self, rows: list[AuditEnvelopeInput]) -> Sequence[Any]:
    assert self._session_factory is not None
    dicts = [
        {
            "trace_id": r.trace_id,
            "source": r.source,
            "severity": r.severity,
            "tags": r.tags,
            "payload": r.payload,
            "created_at": r.created_at,
        }
        for r in rows
    ]
    async with self._session_factory() as s, s.begin():
        await s.execute(insert(SmAuditEnvelope), dicts)
    async with self._session_factory() as s:
        return list(
            (
                await s.exec(
                    select(SmAuditEnvelope)
                    .where(
                        col(SmAuditEnvelope.source) == "desk",
                        col(SmAuditEnvelope.severity) >= 3,
                    )
                    .order_by(col(SmAuditEnvelope.audit_envelope_id))
                )
            ).all()
        )
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **4 RTTs** · **467.1M** instr · 46.36 ms · [`pg_native_django.py`](../../bench/adapters/pg_native_django.py)

```python title="bench/adapters/pg_native_django.py"
async def rich_types_roundtrip(self, rows: list[AuditEnvelopeInput]) -> Sequence[Any]:
    _, _, _, env_m = build_django_native_models()
    objs = [
        env_m(
            trace_id=r.trace_id,
            source=r.source,
            severity=r.severity,
            tags=r.tags,
            payload=r.payload,
            created_at=r.created_at,
        )
        for r in rows
    ]
    with transaction.atomic():
        env_m.objects.bulk_create(objs, batch_size=1000)
    return list(
        env_m.objects.filter(source="desk", severity__gte=3).order_by("audit_envelope_id")
    )
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 14 · Multi-Tenant RLS](rls-tenant-query.md) | [16 · Job Queue Claim →](work-queue-claim.md) |
<!-- /dorm:nav -->
