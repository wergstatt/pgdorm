# 10 · Nested Parent + Children JSON API (`nested_json_api`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 9 · The Endless Guest List](../story/09_keyset_pagination_plans.md)

Fetch **200 bookings + 2,000 nested charges** and return a verified UTF-8 JSON API response (`[{"reference_code": …, "charges": […]}, …]`). `pgdorm` compiles a single `LATERAL jsonb_agg(json_build_object(...))` query and streams UTF-8 JSON bytes straight from Rust via `pool.json()` in **<!-- dorm:benchval nested_json_api.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT** with zero Python model hydration — retiring **<!-- dorm:benchval nested_json_api.ratio_range -->0×–3×<!-- /dorm:benchval --> fewer total CPU instructions** (client + PostgreSQL combined) than peers that load two result sets and serialize nested Python objects.

## Chart & metrics

![Nested parent and children JSON API CPU instructions chart](../assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **36.7M** (21.8M + 14.9M) | 0 B | **6** | 1.04 ms | 4.71 ms |
| **pgdorm** | **80.9M** (2.5M + 78.3M) | 253.5 KiB | **1** | 7.53 ms | 8.47 ms |
| SQLAlchemy 2 | **149.5M** (135.7M + 13.8M) | 4.45 MiB | **4** | 1.00 ms | 18.96 ms |
| SQLModel | **171.6M** (156.3M + 15.2M) | 4.95 MiB | **4** | 0.99 ms | 20.27 ms |
| Django ORM | **210.7M** (193.1M + 17.6M) | 3.12 MiB | **2** | 0.83 ms | 19.30 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Trading client CPU for database JSONB assembly**
>
> Look at the `Server ms` column alongside `Instr`: PostgreSQL spends ~6.1 ms assembling the nested JSONB arrays, while Python spends almost zero CPU (`<!-- dorm:benchval nested_json_api.pgdorm.instr -->2.5M<!-- /dorm:benchval -->` instructions, `<!-- dorm:benchval nested_json_api.pgdorm.peak_py -->253.5 KiB<!-- /dorm:benchval -->` peak heap) and finishes in **1 RTT**. That is an explicit CPU trade-off: you save 133M–191M instructions of Python hydration and JSON encoding per request at the cost of extra PostgreSQL JSONB assembly time, so choose it when Python workers or network RTTs — not database CPU — are the bottleneck.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code nested_json_api -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.130.0` (pgdorm-wire (Rust)) · **1 RTT** · **2.5M** instr · 8.47 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
_CHARGES_JSON_LATERAL = pgd.lateral(
    pgd.select(CheckoutCharge)
    .columns(_CHARGES_JSON)
    .where(CheckoutCharge.checkout_booking_id == CheckoutBooking.checkout_booking_id),
    alias="c_agg",
)


_NESTED_JSON_BOOKINGS_STMT = (
    pgd.select(CheckoutBooking)
    .join_lateral(_CHARGES_JSON_LATERAL, kind=pgd.enums.LateralJoinKind.LEFT)
    .columns(
        CheckoutBooking.checkout_booking_id,
        CheckoutBooking.reference_code,
        CheckoutBooking.guest_name,
        CheckoutBooking.nights,
        CheckoutBooking.total_eur,
        _CHARGES_JSON_LATERAL[_CHARGES_JSON],
    )
    .order_by(CheckoutBooking.checkout_booking_id.asc())
)


async def nested_json_bookings(self) -> bytes:
    assert self._pool is not None
    return await self._pool.json(_NESTED_JSON_BOOKINGS_STMT)
```

</details>

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **6 RTTs** · **21.8M** instr · 4.71 ms · [`scenarios/core.rs`](../../bench/rust_seaorm/src/scenarios/core.rs)

```rust title="bench/rust_seaorm/src/scenarios/core.rs"
pub async fn nested_json_bookings(db: &DatabaseConnection) -> Result<Vec<u8>, String> {
    let bookings = checkout_booking::Entity::find()
        .order_by_asc(checkout_booking::Column::CheckoutBookingId)
        .all(db)
        .await
        .map_err(|e| e.to_string())?;
    let charges_by_bk = bookings
        .load_many(checkout_charge::Entity, db)
        .await
        .map_err(|e| e.to_string())?;
    let payload: Vec<BookingNestedOut> = bookings
        .into_iter()
        .zip(charges_by_bk)
        .map(|(b, chs)| BookingNestedOut {
            checkout_booking_id: b.checkout_booking_id,
            reference_code: b.reference_code,
            guest_name: b.guest_name,
            nights: b.nights,
            total_eur: b.total_eur,
            charges: chs
                .into_iter()
                .map(|c| ChargeOut {
                    checkout_charge_id: c.checkout_charge_id,
                    description: c.description,
                    quantity: c.quantity,
                    unit_price: c.unit_price,
                })
                .collect(),
        })
        .collect();
    serde_json::to_vec(&payload).map_err(|e| e.to_string())
}
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **4 RTTs** · **135.7M** instr · 18.96 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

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

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **156.3M** instr · 20.27 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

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

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **2 RTTs** · **193.1M** instr · 19.30 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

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
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 9 · API JSON](api-json.md) | [11 · Binary COPY →](copy-ingest.md) |
<!-- /dorm:nav -->
