# 5 · Parent + Children Graph Load (`split_load`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 5 · Group Bookings & Folios](../story/05_joins_and_folios.md)

Load **200 bookings + 2,000 charges** (10 charges per booking) without N+1 queries or Cartesian row duplication. `pgdorm` uses `pool.split_load()` (`= ANY($1)`, **2 RTTs**) against `selectinload()` (SQLAlchemy/SQLModel), `prefetch_related()` (Django/Tortoise), `prefetch()` (Peewee), and Piccolo's idiomatic 2-query `is_in()` load.

## Chart & metrics

![Parent and children graph load CPU instructions and RTTs chart](../assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **51.6M** (38.4M + 13.2M) | 2 | 1006.1 KiB | 0.86 ms | 5.69 ms |
| SQLDataclass | **82.3M** (65.0M + 17.3M) | 4 | 816.1 KiB | 0.82 ms | 7.84 ms |
| SQLAlchemy 2 | **135.9M** (121.3M + 14.6M) | 4 | 4.38 MiB | 0.76 ms | 12.70 ms |
| Tortoise ORM | **141.5M** (126.5M + 14.9M) | 4 | 1.09 MiB | 1.28 ms | 11.17 ms |
| Peewee | **142.2M** (126.7M + 15.5M) | 2 | 1.92 MiB | 1.43 ms | 11.29 ms |
| SQLModel | **156.8M** (142.1M + 14.6M) | 4 | 4.92 MiB | 0.80 ms | 15.33 ms |
| Django ORM | **180.9M** (165.4M + 15.4M) | 2 | 2.21 MiB | 0.82 ms | 12.60 ms |
| Piccolo ORM | **187.3M** (172.7M + 14.6M) | 4 | 1.32 MiB | 0.73 ms | 13.00 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Constant SQL shape on the second query too**
>
> Unlike `IN ($1, $2, ..., $200)`, `pool.split_load()` passes all parent IDs as a single typed array (`WHERE checkout_booking_id = ANY($1)`), keeping the child query's prepared statement identical whether you load 1 parent or 2,000 parents — and avoiding the extra `BEGIN`/`ROLLBACK` or `RESET ALL` round trips seen in 4-RTT peers.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code split_load -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.10.0` (pgdorm-wire (Rust)) · **2 RTTs** · **38.4M** instr · 5.69 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
_CHARGES_REL = pg.SplitRelation(
    name="charges",
    child_table=CheckoutCharge,
    child_fk=CheckoutCharge.checkout_booking_id,
    parent_key=CheckoutBooking.checkout_booking_id,
    order_by=(CheckoutCharge.checkout_charge_id.asc(),),
)


async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    assert self._pool is not None
    res = await self._pool.split_load(
        pg.select(CheckoutBooking).order_by(CheckoutBooking.checkout_booking_id.asc()),
        relations=(_CHARGES_REL,),
    )
    return [
        (b.reference_code, len(res.for_parent(_CHARGES_REL, b.checkout_booking_id)))
        for b in res.parents
    ]
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **4 RTTs** · **121.3M** instr · 12.70 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        bookings = (
            await s.scalars(
                select(_Booking)
                .options(selectinload(_Booking.charges))
                .order_by(_Booking.checkout_booking_id)
            )
        ).all()
    return [(b.reference_code, len(b.charges)) for b in bookings]
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **142.1M** instr · 15.33 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        bookings = (
            await s.exec(
                select(_SMBooking)
                .options(selectinload(_SMBooking.charges))  # type: ignore[arg-type]
                .order_by(col(_SMBooking.checkout_booking_id))
            )
        ).all()
    return [(b.reference_code, len(b.charges)) for b in bookings]
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (psycopg3 (sync)) · **4 RTTs** · **65.0M** instr · 7.84 ms · [`sqldataclass_adapter.py`](../../bench/adapters/sqldataclass_adapter.py)

```python title="bench/adapters/sqldataclass_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    assert self._engine is not None
    with self._engine.connect() as conn:
        bookings = SdBooking.load_all(conn, order_by=SdBooking.__table__.c.checkout_booking_id)
    return [(b.reference_code, len(b.charges)) for b in bookings]
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **2 RTTs** · **165.4M** instr · 12.60 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

```python title="bench/adapters/django_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    assert self._Booking is not None
    bookings: Any = list(
        self._Booking.objects.prefetch_related("charges").order_by("checkout_booking_id")
    )
    return [(b.reference_code, len(list(b.charges.all()))) for b in bookings]
```

</details>

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **4 RTTs** · **126.5M** instr · 11.17 ms · [`tortoise_adapter.py`](../../bench/adapters/tortoise_adapter.py)

```python title="bench/adapters/tortoise_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    bookings = await _TBooking.all().prefetch_related("charges").order_by("checkout_booking_id")
    return [(b.reference_code, len(b.charges)) for b in bookings]
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **4 RTTs** · **172.7M** instr · 13.00 ms · [`piccolo_adapter.py`](../../bench/adapters/piccolo_adapter.py)

```python title="bench/adapters/piccolo_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    # Piccolo's idiomatic 2-query reverse-FK load (select parents, then children is_in).
    bookings = await self._Booking.objects().order_by(self._Booking.checkout_booking_id)
    ids = [b.checkout_booking_id for b in bookings]
    charges = await self._Charge.objects().where(self._Charge.checkout_booking_id.is_in(ids))
    by_booking: dict[int, list[Any]] = defaultdict(list)
    for ch in charges:
        by_booking[ch.checkout_booking_id].append(ch)
    return [(b.reference_code, len(by_booking[b.checkout_booking_id])) for b in bookings]
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **2 RTTs** · **126.7M** instr · 11.29 ms · [`peewee_adapter.py`](../../bench/adapters/peewee_adapter.py)

```python title="bench/adapters/peewee_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    bookings = pw.prefetch(
        _PWBooking.select().order_by(_PWBooking.checkout_booking_id),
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
| [← 3 · OLTP Read](bulk-read-oltp.md) | [11 · Deep Stay Graph →](deep-join-graph.md) |
<!-- /dorm:nav -->
