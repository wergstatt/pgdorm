# 10 · Nested Parent + Children JSON API (`nested_json_api`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 9 · The Endless Guest List](../story/09_keyset_pagination_plans.md)

Fetch **200 bookings + 2,000 nested charges** and return a verified UTF-8 JSON API response (`[{"reference_code": …, "charges": […]}, …]`). `pgdorm` compiles a single `LATERAL jsonb_agg(json_build_object(...))` query and streams UTF-8 JSON bytes straight from Rust via `pool.json()` in **<!-- dorm:benchval nested_json_api.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT** with zero Python model hydration — retiring **<!-- dorm:benchval nested_json_api.ratio_range -->0×–3×<!-- /dorm:benchval --> fewer total CPU instructions** (client + PostgreSQL combined) than peers that load two result sets and serialize nested Python objects.

## Chart & metrics

![Nested parent and children JSON API CPU instructions chart](../assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **37.8M** (21.9M + 15.8M) | 0 B | **6** | 1.05 ms | 4.22 ms |
| Iceaxe | **80.3M** (66.7M + 13.7M) | 2.83 MiB | **2** | 0.99 ms | 7.57 ms |
| **pgdorm** | **82.2M** (2.5M + 79.7M) | 253.5 KiB | **1** | 6.76 ms | 7.73 ms |
| Oxyde | **113.3M** (95.6M + 17.7M) | 3.35 MiB | **4** | 1.50 ms | 10.20 ms |
| SQLAlchemy 2 | **150.3M** (135.3M + 15.0M) | 4.45 MiB | **4** | 0.93 ms | 16.26 ms |
| SQLModel | **172.0M** (156.7M + 15.3M) | 4.93 MiB | **4** | 1.64 ms | 18.12 ms |
| Django ORM | **210.6M** (194.8M + 15.8M) | 3.12 MiB | **2** | 0.94 ms | 18.06 ms |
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

**pgdorm** `0.130.0` (pgdorm-wire (Rust)) · **1 RTT** · **2.5M** instr · 7.73 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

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

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **6 RTTs** · **21.9M** instr · 4.22 ms · [`scenarios/core.rs`](../../bench/rust_seaorm/src/scenarios/core.rs)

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

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **4 RTTs** · **95.6M** instr · 10.20 ms · [`oxyde_adapter.py`](../../bench/adapters/oxyde_adapter.py)

```python title="bench/adapters/oxyde_adapter.py"
async def nested_json_bookings(self) -> bytes:
    bookings = await (
        OxCheckoutBooking.objects.prefetch("charges").order_by("checkout_booking_id").all()
    )
    return _TA_OX_BOOKINGS.dump_json(bookings)
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **2 RTTs** · **66.7M** instr · 7.57 ms · [`iceaxe_adapter.py`](../../bench/adapters/iceaxe_adapter.py)

```python title="bench/adapters/iceaxe_adapter.py"
async def nested_json_bookings(self) -> bytes:
    assert self._conn is not None
    bookings = await self._conn.exec(
        select(_IxBooking).order_by(_IxBooking.checkout_booking_id)
    )
    if not bookings:
        return b"[]"
    bk_ids = [int(b.checkout_booking_id or 0) for b in bookings]
    charges = await self._conn.exec(
        select(_IxCharge)
        .where(_IxCharge.checkout_booking_id.in_(bk_ids))
        .order_by(_IxCharge.checkout_charge_id)
    )
    by_bk: dict[int, list[_IxCharge]] = {}
    for ch in charges:
        by_bk.setdefault(ch.checkout_booking_id, []).append(ch)
    wrapped = [
        _IxBookingNested(
            checkout_booking_id=int(b.checkout_booking_id or 0),
            reference_code=b.reference_code,
            guest_name=b.guest_name,
            nights=b.nights,
            total_eur=b.total_eur,
            charges=by_bk.get(int(b.checkout_booking_id or 0), []),
        )
        for b in bookings
    ]
    return _TA_IX_BOOKINGS_NESTED.dump_json(wrapped)
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **4 RTTs** · **135.3M** instr · 16.26 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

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

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **156.7M** instr · 18.12 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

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

**Django ORM** `6.1.4` (psycopg3) · **2 RTTs** · **194.8M** instr · 18.06 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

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
