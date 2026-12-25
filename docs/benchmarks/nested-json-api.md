# 10 · Nested Parent + Children JSON API (`nested_json_api`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 9 · The Endless Guest List](../story/09_keyset_pagination_plans.md)

Fetch **200 bookings + 2,000 nested charges** and return a verified UTF-8 JSON API response (`[{"reference_code": …, "charges": […]}, …]`). `pgdorm` executes declarative `Select.include().into()` (decorrelated materialized CTE + native binary columnar `array_agg`) and streams UTF-8 JSON bytes straight from Rust via `pool.json()` in **<!-- dorm:benchval nested_json_api.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT** with zero Python model hydration — retiring **<!-- dorm:benchval nested_json_api.ratio_range -->1×–8×<!-- /dorm:benchval --> fewer total CPU instructions** (client + PostgreSQL combined) than every peer, including native compiled Rust `SeaORM`.

## Chart & metrics

![Nested parent and children JSON API CPU instructions chart](../assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **27.5M** (7.1M + 20.4M) | 245.9 KiB | **1** | 1.93 ms | 3.31 ms |
| SeaORM (Rust) | **36.6M** (21.8M + 14.8M) | 0 B | **6** | 0.78 ms | 3.38 ms |
| Iceaxe | **80.2M** (66.6M + 13.6M) | 2.82 MiB | **2** | 0.85 ms | 5.98 ms |
| Oxyde | **107.2M** (94.3M + 12.8M) | 3.35 MiB | **4** | 0.63 ms | 8.57 ms |
| SQLAlchemy 2 | **150.1M** (135.7M + 14.4M) | 4.45 MiB | **4** | 0.76 ms | 13.53 ms |
| SQLModel | **170.1M** (155.9M + 14.2M) | 4.95 MiB | **4** | 0.71 ms | 14.90 ms |
| Django ORM | **208.1M** (193.4M + 14.7M) | 3.12 MiB | **2** | 0.69 ms | 15.10 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Best practice: Binary columnar `Select.include().into()` + `pool.json()` over `LATERAL jsonb_agg`**
>
> Hand-rolled `LATERAL jsonb_agg(json_object(...))` offloads JSON construction to PostgreSQL, which burns ~78M server instructions constructing, key-sorting, and re-serializing JSONB inside the database. Passing declarative `Select.include(...).into(Dto)` directly to `pool.json()` (default `JsonMode.CLIENT`) keeps the exact same **1 RTT** and tiny Python heap (`<!-- dorm:benchval nested_json_api.pgdorm.peak_py -->245.9 KiB<!-- /dorm:benchval -->`), while transferring compact binary `array_agg` columns and streaming UTF-8 JSON directly in Rust — cutting PostgreSQL CPU nearly **3.8×** (`~20.4M` PG instructions) and making `pgdorm` fastest on both total CPU and wall time across all 7 ORMs.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code nested_json_api -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.131.1` (pgdorm-wire (Rust)) · **1 RTT** · **7.1M** instr · 3.31 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
class _ChargeJsonOut:
    checkout_charge_id: int
    description: str
    quantity: int
    unit_price: Decimal


class _BookingNestedOut:
    checkout_booking_id: int
    reference_code: str
    guest_name: str
    nights: int
    total_eur: Decimal
    charges: list[_ChargeJsonOut]


_BOOKINGS_WITH_CHARGES_STMT = (
    pgd.select(CheckoutBooking)
    .include(
        CheckoutCharge,
        alias="charges",
        order_by=(CheckoutCharge.checkout_charge_id.asc(),),
    )
    .order_by(CheckoutBooking.checkout_booking_id.asc())
)


_NESTED_JSON_BOOKINGS_STMT = _BOOKINGS_WITH_CHARGES_STMT.into(_BookingNestedOut)


async def nested_json_bookings(self) -> bytes:
    assert self._pool is not None
    return await self._pool.json(_NESTED_JSON_BOOKINGS_STMT)
```

</details>

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **6 RTTs** · **21.8M** instr · 3.38 ms · [`scenarios/core.rs`](../../bench/rust_seaorm/src/scenarios/core.rs)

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

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **4 RTTs** · **94.3M** instr · 8.57 ms · [`oxyde_adapter.py`](../../bench/adapters/oxyde_adapter.py)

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

**Iceaxe** `0.18.0` (asyncpg + Cython) · **2 RTTs** · **66.6M** instr · 5.98 ms · [`iceaxe_adapter.py`](../../bench/adapters/iceaxe_adapter.py)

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

**SQLAlchemy 2** `2.1.10` (asyncpg) · **4 RTTs** · **135.7M** instr · 13.53 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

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

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **155.9M** instr · 14.90 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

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

**Django ORM** `6.1.4` (psycopg3) · **2 RTTs** · **193.4M** instr · 15.10 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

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
