# 5 · Parent + Children Graph Load (`split_load`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 5 · Group Bookings & Folios](../story/05_joins_and_folios.md)

Load **200 bookings + 2,000 charges** (10 charges per booking) without N+1 queries or Cartesian row duplication. `pgdorm` uses `pool.split_load()` (`= ANY($1)`, **2 RTTs**) against `selectinload()` (SQLAlchemy/SQLModel), `prefetch_related()` (Django/Tortoise), `prefetch()` (Peewee), and Piccolo's idiomatic 2-query `is_in()` load.

## Chart & metrics

![Parent and children graph load CPU instructions and RTTs chart](../assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | 50.0M | 2 | 1006.7 KiB | 0.81 ms | 5.35 ms |
| SQLAlchemy 2 | 121.3M | 4 | 4.38 MiB | 1.08 ms | 13.90 ms |
| Tortoise ORM | 126.8M | 4 | 1.12 MiB | 0.83 ms | 11.03 ms |
| Peewee | 127.0M | 2 | 1.93 MiB | 1.40 ms | 11.08 ms |
| SQLModel | 142.5M | 4 | 4.92 MiB | 1.77 ms | 15.82 ms |
| Django ORM | 166.1M | 2 | 2.21 MiB | 0.95 ms | 12.91 ms |
| Piccolo ORM | 173.1M | 4 | 1.37 MiB | 1.28 ms | 13.60 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Constant SQL shape on the second query too**
>
> Unlike `IN ($1, $2, ..., $200)`, `pool.split_load()` passes all parent IDs as a single typed array (`WHERE bench_booking_id = ANY($1)`), keeping the child query's prepared statement identical whether you load 1 parent or 2,000 parents — and avoiding the extra `BEGIN`/`ROLLBACK` or `RESET ALL` round trips seen in 4-RTT peers.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code split_load -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.1.0` (pgdorm-wire (Rust)) · **2 RTTs** · **50.0M** instr · 5.35 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
_CHARGES_REL = pg.SplitRelation(
    name="charges",
    child_table=BenchCharge,
    child_fk=BenchCharge.bench_booking_id,
    parent_key=BenchBooking.bench_booking_id,
    order_by=(BenchCharge.bench_charge_id.asc(),),
)


async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    assert self._pool is not None
    res = await self._pool.split_load(
        pg.select(BenchBooking).order_by(BenchBooking.bench_booking_id.asc()),
        relations=(_CHARGES_REL,),
    )
    return [
        (b.reference_code, len(res.for_parent(_CHARGES_REL, b.bench_booking_id)))
        for b in res.parents
    ]
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **4 RTTs** · **121.3M** instr · 13.90 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        bookings = (
            await s.scalars(
                select(_Booking)
                .options(selectinload(_Booking.charges))
                .order_by(_Booking.bench_booking_id)
            )
        ).all()
    return [(b.reference_code, len(b.charges)) for b in bookings]
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **142.5M** instr · 15.82 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        bookings = (
            await s.exec(
                select(_SMBooking)
                .options(selectinload(_SMBooking.charges))  # type: ignore[arg-type]
                .order_by(col(_SMBooking.bench_booking_id))
            )
        ).all()
    return [(b.reference_code, len(b.charges)) for b in bookings]
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **2 RTTs** · **166.1M** instr · 12.91 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

```python title="bench/adapters/django_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    assert self._Booking is not None
    bookings: Any = list(
        self._Booking.objects.prefetch_related("charges").order_by("bench_booking_id")
    )
    return [(b.reference_code, len(list(b.charges.all()))) for b in bookings]
```

</details>

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **4 RTTs** · **126.8M** instr · 11.03 ms · [`tortoise_adapter.py`](../../bench/adapters/tortoise_adapter.py)

```python title="bench/adapters/tortoise_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    bookings = await _TBooking.all().prefetch_related("charges").order_by("bench_booking_id")
    return [(b.reference_code, len(b.charges)) for b in bookings]
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **4 RTTs** · **173.1M** instr · 13.60 ms · [`piccolo_adapter.py`](../../bench/adapters/piccolo_adapter.py)

```python title="bench/adapters/piccolo_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    # Piccolo's idiomatic 2-query reverse-FK load (select parents, then children is_in).
    bookings = await self._Booking.objects().order_by(self._Booking.bench_booking_id)
    ids = [b.bench_booking_id for b in bookings]
    charges = await self._Charge.objects().where(self._Charge.bench_booking_id.is_in(ids))
    by_booking: dict[int, list[Any]] = defaultdict(list)
    for ch in charges:
        by_booking[ch.bench_booking_id].append(ch)
    return [(b.reference_code, len(by_booking[b.bench_booking_id])) for b in bookings]
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **2 RTTs** · **127.0M** instr · 11.08 ms · [`peewee_adapter.py`](../../bench/adapters/peewee_adapter.py)

```python title="bench/adapters/peewee_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    bookings = pw.prefetch(
        _PWBooking.select().order_by(_PWBooking.bench_booking_id),
        _PWCharge.select(),
    )
    return [(b.reference_code, len(b.charges)) for b in bookings]
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 4 · API JSON](api-json.md) | [6 · PG ↔ Polars →](arrow-polars.md) |
<!-- /dorm:nav -->
