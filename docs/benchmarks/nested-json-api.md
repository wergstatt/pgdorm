# 9 · Nested Parent + Children JSON API (`nested_json_api`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 9 · The Endless Guest List](../story/09_keyset_pagination_plans.md)

Fetch **200 bookings + 2,000 nested charges** and return a verified UTF-8 JSON API response (`[{"reference_code": …, "charges": […]}, …]`). `pgdorm` pushes nested JSONB construction into PostgreSQL via `pg.lateral_jsonb()` and streams UTF-8 JSON bytes straight out of Rust via `pool.json()` in **<!-- dorm:benchval nested_json_api.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT** with zero Python model hydration — retiring **<!-- dorm:benchval nested_json_api.ratio_range -->1×–3×<!-- /dorm:benchval --> fewer client CPU instructions** than peers that load two result sets and serialize nested Python objects.

## Chart & metrics

![Nested parent and children JSON API CPU instructions chart](../assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| Piccolo ORM | **79.0M** (63.7M + 15.3M) | 1.55 MiB | **4** | 0.87 ms | 6.88 ms |
| **pgdorm** | **88.1M** (2.3M + 85.9M) | 246.6 KiB | **1** | 6.38 ms | 7.06 ms |
| SQLDataclass | **97.2M** (79.8M + 17.4M) | 971.1 KiB | **4** | 1.33 ms | 9.28 ms |
| SQLAlchemy 2 | **149.8M** (135.3M + 14.5M) | 4.45 MiB | **4** | 2.06 ms | 15.36 ms |
| Tortoise ORM | **168.0M** (153.2M + 14.8M) | 2.05 MiB | **4** | 0.83 ms | 12.66 ms |
| SQLModel | **170.6M** (156.3M + 14.3M) | 4.92 MiB | **4** | 0.77 ms | 16.11 ms |
| Peewee | **178.2M** (162.0M + 16.2M) | 2.83 MiB | **2** | 1.04 ms | 13.30 ms |
| Django ORM | **222.0M** (192.9M + 29.0M) | 3.10 MiB | **2** | 0.77 ms | 14.53 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Trading client CPU for database JSONB assembly**
>
> Look at the `Server ms` column alongside `Instr`: PostgreSQL spends ~6.6 ms assembling the nested JSONB arrays, while Python spends almost zero CPU (`<!-- dorm:benchval nested_json_api.pgdorm.instr -->2.3M<!-- /dorm:benchval -->` instructions, `<!-- dorm:benchval nested_json_api.pgdorm.peak_py -->246.6 KiB<!-- /dorm:benchval -->` peak heap) and finishes in **1 RTT**. That is an explicit CPU trade-off: you save 64M–194M instructions of Python hydration and JSON encoding per request at the cost of extra PostgreSQL JSONB assembly time, so choose it when Python workers or network RTTs — not database CPU — are the bottleneck.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code nested_json_api -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.10.0` (pgdorm-wire (Rust)) · **1 RTT** · **2.3M** instr · 7.06 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
_NESTED_BOOKINGS_STMT = pg.lateral_jsonb(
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
    return await self._pool.json(_NESTED_BOOKINGS_STMT)
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **4 RTTs** · **135.3M** instr · 15.36 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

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

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **156.3M** instr · 16.11 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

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

**SQLDataclass** `0.4.3` (psycopg3 (sync)) · **4 RTTs** · **79.8M** instr · 9.28 ms · [`sqldataclass_adapter.py`](../../bench/adapters/sqldataclass_adapter.py)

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

**Django ORM** `6.1.3` (psycopg3) · **2 RTTs** · **192.9M** instr · 14.53 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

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

**Tortoise ORM** `1.1.9` (asyncpg) · **4 RTTs** · **153.2M** instr · 12.66 ms · [`tortoise_adapter.py`](../../bench/adapters/tortoise_adapter.py)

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

**Piccolo ORM** `1.39.0` (asyncpg) · **4 RTTs** · **63.7M** instr · 6.88 ms · [`piccolo_adapter.py`](../../bench/adapters/piccolo_adapter.py)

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

**Peewee** `4.5.3` (psycopg3) · **2 RTTs** · **162.0M** instr · 13.30 ms · [`peewee_adapter.py`](../../bench/adapters/peewee_adapter.py)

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
