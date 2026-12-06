# 9 · Nested Parent + Children JSON API (`nested_json_api`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 9 · The Endless Guest List](../story/09_keyset_pagination_plans.md)

Fetch **200 bookings + 2,000 nested charges** and return a verified UTF-8 JSON API response (`[{"reference_code": …, "charges": […]}, …]`). `pgdorm` pushes nested JSON construction into PostgreSQL via `pg.lateral_json()` (`json_agg(json_build_object(...))`) and streams UTF-8 JSON bytes straight out of Rust via `pool.json()` in **<!-- dorm:benchval nested_json_api.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT** with zero Python model hydration — retiring **<!-- dorm:benchval nested_json_api.ratio_range -->4×–11×<!-- /dorm:benchval --> fewer client CPU instructions** than peers that load two result sets and serialize nested Python objects.

## Chart & metrics

![Nested parent and children JSON API CPU instructions chart](../assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **19.9M** (8.2M + 11.6M) | 768.8 KiB | **1** | 0.73 ms | 2.13 ms |
| Piccolo ORM | **79.9M** (63.9M + 16.0M) | 1.54 MiB | **4** | 1.37 ms | 6.91 ms |
| SQLDataclass | **97.1M** (79.8M + 17.3M) | 983.4 KiB | **4** | 0.78 ms | 8.64 ms |
| SQLAlchemy 2 | **150.1M** (135.6M + 14.4M) | 4.42 MiB | **4** | 1.67 ms | 15.51 ms |
| Tortoise ORM | **168.9M** (154.5M + 14.4M) | 2.07 MiB | **4** | 0.81 ms | 12.80 ms |
| SQLModel | **170.7M** (156.5M + 14.2M) | 4.95 MiB | **4** | 0.77 ms | 15.05 ms |
| Peewee | **178.3M** (161.9M + 16.4M) | 2.85 MiB | **2** | 1.12 ms | 12.84 ms |
| Django ORM | **211.9M** (193.0M + 18.9M) | 3.12 MiB | **2** | 0.83 ms | 14.87 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Trading client CPU for database JSONB assembly**
>
> Look at the `Server ms` column alongside `Instr`: PostgreSQL spends ~6.6 ms assembling the nested JSONB arrays, while Python spends almost zero CPU (`<!-- dorm:benchval nested_json_api.pgdorm.instr -->8.2M<!-- /dorm:benchval -->` instructions, `<!-- dorm:benchval nested_json_api.pgdorm.peak_py -->768.8 KiB<!-- /dorm:benchval -->` peak heap) and finishes in **1 RTT**. That is an explicit CPU trade-off: you save 64M–194M instructions of Python hydration and JSON encoding per request at the cost of extra PostgreSQL JSONB assembly time, so choose it when Python workers or network RTTs — not database CPU — are the bottleneck.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code nested_json_api -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.96.0` (pgdorm-wire (Rust)) · **1 RTT** · **8.2M** instr · 2.13 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
_NESTED_BOOKINGS_STMT = pg.lateral_json(
    CheckoutBooking,
    CheckoutCharge,
    on=(CheckoutBooking.checkout_booking_id, CheckoutCharge.checkout_booking_id),
    fields=[
        CheckoutCharge.checkout_charge_id,
        CheckoutCharge.description,
        CheckoutCharge.quantity,
        CheckoutCharge.unit_price,
    ],
    alias="charges",
    parent_cols=(
        CheckoutBooking.checkout_booking_id,
        CheckoutBooking.reference_code,
        CheckoutBooking.guest_name,
        CheckoutBooking.nights,
        CheckoutBooking.total_eur,
    ),
    child_order_by=(CheckoutCharge.checkout_charge_id.asc(),),
).order_by(CheckoutBooking.checkout_booking_id.asc())


async def nested_json_bookings(self) -> bytes:
    assert self._pool is not None
    return await self._pool.nested_json(
        _NESTED_PARENTS_STMT,
        _NESTED_CHILDREN_STMT,
        on=(CheckoutBooking.checkout_booking_id, CheckoutCharge.checkout_booking_id),
        alias="charges",
    )
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **4 RTTs** · **135.6M** instr · 15.51 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def nested_json_bookings(self) -> bytes:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        bookings = (
            await s.scalars(
                select(_Booking)
                .options(selectinload(_Booking.charges))
                .order_by(_Booking.checkout_booking_id)
            )
        ).all()
    return TA_BOOKINGS_NESTED.dump_json(bookings)
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **156.5M** instr · 15.05 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def nested_json_bookings(self) -> bytes:
    assert self._session_factory is not None
    async with self._session_factory() as s:
        bookings = (
            await s.exec(
                select(_SMBooking)
                .options(selectinload(_SMBooking.charges))  # type: ignore[arg-type]
                .order_by(col(_SMBooking.checkout_booking_id))
            )
        ).all()
    return TA_BOOKINGS_NESTED.dump_json(bookings)
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (psycopg3 (sync)) · **4 RTTs** · **79.8M** instr · 8.64 ms · [`sqldataclass_adapter.py`](../../bench/adapters/sqldataclass_adapter.py)

```python title="bench/adapters/sqldataclass_adapter.py"
async def nested_json_bookings(self) -> bytes:
    assert self._engine is not None
    with self._engine.connect() as conn:
        bookings = SdBooking.load_all(conn, order_by=SdBooking.__table__.c.checkout_booking_id)
    return _BOOKING_LIST_ADAPTER.dump_json(bookings)
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **2 RTTs** · **193.0M** instr · 14.87 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

```python title="bench/adapters/django_adapter.py"
async def nested_json_bookings(self) -> bytes:
    assert self._Booking is not None
    bookings: Any = list(
        self._Booking.objects.prefetch_related("charges").order_by("checkout_booking_id")
    )
    payload = [
        {
            "checkout_booking_id": b.checkout_booking_id,
            "reference_code": b.reference_code,
            "guest_name": b.guest_name,
            "nights": b.nights,
            "total_eur": b.total_eur,
            "charges": [
                {
                    "checkout_charge_id": c.checkout_charge_id,
                    "description": c.description,
                    "quantity": c.quantity,
                    "unit_price": c.unit_price,
                }
                for c in b.charges.all()
            ],
        }
        for b in bookings
    ]
    return json.dumps(payload, default=json_default).encode("utf-8")
```

</details>

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **4 RTTs** · **154.5M** instr · 12.80 ms · [`tortoise_adapter.py`](../../bench/adapters/tortoise_adapter.py)

```python title="bench/adapters/tortoise_adapter.py"
async def nested_json_bookings(self) -> bytes:
    bookings = await _TBooking.all().prefetch_related("charges").order_by("checkout_booking_id")
    payload = [
        {
            "checkout_booking_id": b.checkout_booking_id,
            "reference_code": b.reference_code,
            "guest_name": b.guest_name,
            "nights": b.nights,
            "total_eur": b.total_eur,
            "charges": [
                {
                    "checkout_charge_id": c.checkout_charge_id,
                    "description": c.description,
                    "quantity": c.quantity,
                    "unit_price": c.unit_price,
                }
                for c in b.charges
            ],
        }
        for b in bookings
    ]
    return json.dumps(payload, default=json_default).encode("utf-8")
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **4 RTTs** · **63.9M** instr · 6.91 ms · [`piccolo_adapter.py`](../../bench/adapters/piccolo_adapter.py)

```python title="bench/adapters/piccolo_adapter.py"
async def nested_json_bookings(self) -> bytes:
    bookings = await self._Booking.select(
        self._Booking.checkout_booking_id,
        self._Booking.reference_code,
        self._Booking.guest_name,
        self._Booking.nights,
        self._Booking.total_eur,
    ).order_by(self._Booking.checkout_booking_id)
    ids = [b["checkout_booking_id"] for b in bookings]
    charges = (
        await self._Charge.select(
            self._Charge.checkout_charge_id,
            self._Charge.checkout_booking_id,
            self._Charge.description,
            self._Charge.quantity,
            self._Charge.unit_price,
        )
        .where(self._Charge.checkout_booking_id.is_in(ids))
        .order_by(self._Charge.checkout_charge_id)
    )
    by_booking: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for ch in charges:
        bid = ch.pop("checkout_booking_id")
        by_booking[bid].append(ch)
    for b in bookings:
        b["charges"] = by_booking[b["checkout_booking_id"]]
    return json.dumps(bookings, default=json_default).encode("utf-8")
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **2 RTTs** · **161.9M** instr · 12.84 ms · [`peewee_adapter.py`](../../bench/adapters/peewee_adapter.py)

```python title="bench/adapters/peewee_adapter.py"
async def nested_json_bookings(self) -> bytes:
    bookings = pw.prefetch(
        _PWBooking.select().order_by(_PWBooking.checkout_booking_id),
        _PWCharge.select().order_by(_PWCharge.checkout_charge_id),
    )
    payload = [
        {
            "checkout_booking_id": b.checkout_booking_id,
            "reference_code": b.reference_code,
            "guest_name": b.guest_name,
            "nights": b.nights,
            "total_eur": b.total_eur,
            "charges": [
                {
                    "checkout_charge_id": c.checkout_charge_id,
                    "description": c.description,
                    "quantity": c.quantity,
                    "unit_price": c.unit_price,
                }
                for c in b.charges
            ],
        }
        for b in bookings
    ]
    return json.dumps(payload, default=json_default).encode("utf-8")
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 4 · API JSON](api-json.md) | [7 · Nightly Merge →](staging-merge.md) |
<!-- /dorm:nav -->
