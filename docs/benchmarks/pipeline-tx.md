# 1 · Multi-Statement Transaction (`pipeline_tx`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

Insert **1 booking + 3 child charges + commit** atomically inside a single database transaction. `pgdorm` fuses `BEGIN`, the parent `INSERT`, three child `INSERT`s referencing `pgd.currval()`, and `COMMIT` into **1 single wire round trip** via `tx.pipeline(commit=True)`. We benchmark **both** ad-hoc AST compilation per call and compile-once `pgd.prepare()` templates.

## Chart & metrics

![Multi-statement transaction wire RTTs chart](../assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **9.0M** (6.6M + 2.4M) | 0.31 ms | 442 B / 1.1 KiB | 3.06 ms (IQR 0.68) |
| Iceaxe | **4** | **5.4M** (2.1M + 3.4M) | 0.11 ms | 479 B / 207 B | 2.64 ms (IQR 1.04) |
| Django ORM | **4** | **6.1M** (2.4M + 3.7M) | 0.06 ms | 589 B / 220 B | 3.13 ms (IQR 1.06) |
| SQLAlchemy 2 | **4** | **6.8M** (3.8M + 3.0M) | 0.11 ms | 395 B / 201 B | 3.34 ms (IQR 0.58) |
| SQLModel | **4** | **7.4M** (4.4M + 3.0M) | 0.12 ms | 395 B / 201 B | 3.50 ms (IQR 0.31) |
| SeaORM (Rust) | **6** | **4.5M** (689k + 3.8M) | 0.06 ms | 358 B / 236 B | 1.25 ms (IQR 0.18) |
| Oxyde | **6** | **6.1M** (2.3M + 3.8M) | 0.10 ms | 545 B / 429 B | 3.01 ms (IQR 0.25) |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why RTTs dominate once you leave localhost**
>
> Every ORM above ran against local Docker, where 4 extra round trips cost under a millisecond. On a networked deployment, `RTTs × your DB ping` sets the network latency floor delta: at a **2 ms** ping, `1 RTT` adds **2 ms** while `4–6 RTTs` add **8–12 ms** before PostgreSQL executes a single byte. Keep the client-side cost in view too: on tiny sub-millisecond localhost transactions, per-call client overhead can outweigh 1–2 extra RTTs, so measure on your actual network path to confirm the crossover.
>
> Note the client CPU trade-off on `0 ms` localhost: `pgdorm`'s pure-Python pipeline execution (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->6.3M<!-- /dorm:benchval -->` ad-hoc / `<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->6.6M<!-- /dorm:benchval -->` prepared client instructions) retires more client instructions than compiled `SeaORM` or sync Django (`<!-- dorm:benchval pipeline_tx.django.instr -->2.4M<!-- /dorm:benchval -->`), yet holds **`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT** vs `<!-- dorm:benchval pipeline_tx.peers.rtts_range -->4–6<!-- /dorm:benchval -->` RTTs — winning across every contender as soon as network ping reaches `1 ms/RTT`. Hoisting [`pgd.prepare()`](../guide/prepared-queries.md) keeps SQL templates pre-compiled at import time even when `prepared_statements=False` behind PgBouncer.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code pipeline_tx -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.132.0` (psycopg[binary] (libpq)) · **1 RTT** · **6.6M** instr (`pgd.prepare()`) / **6.3M** instr (ad-hoc) · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
_PREP_BOOKING = pgd.prepare(
    lambda ref, guest, nights, total: (
        pgd.insert(CheckoutBooking)
        .values(
            CheckoutBooking(reference_code=ref, guest_name=guest, nights=nights, total_eur=total)
        )
        .returning(CheckoutBooking)
    )
)


_PREP_CHARGE = pgd.prepare(
    lambda desc, qty, price: (
        pgd.insert(CheckoutCharge)
        .values(
            CheckoutCharge(
                checkout_booking_id=pgd.currval(CheckoutBooking.checkout_booking_id),
                description=desc,
                quantity=qty,
                unit_price=price,
            )
        )
        .returning(CheckoutCharge)
    )
)


async def tx_checkout(
    self, booking: BookingInput, charges: list[ChargeInput]
) -> tuple[int, int]:
    assert self._pool is not None
    # BEGIN + INSERT booking + 3x INSERT charge (currval) + COMMIT fused into 1 RTT.
    async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_booking = pipe.add(
            pgd.insert(CheckoutBooking).values(booking, by_name=True).returning(CheckoutBooking)
        )
        bid_val = pgd.currval(CheckoutBooking.checkout_booking_id)
        charge_handles = [
            pipe.add(
                pgd.insert(CheckoutCharge)
                .values(c, by_name=True, checkout_booking_id=bid_val)
                .returning(CheckoutCharge)
            )
            for c in charges
        ]
    return h_booking.one().checkout_booking_id, len(charge_handles)


async def tx_checkout_prepared(
    self, booking: BookingInput, charges: list[ChargeInput]
) -> tuple[int, int]:
    assert self._pool is not None
    async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_booking = pipe.add(
            _PREP_BOOKING.bind(
                ref=booking.reference_code,
                guest=booking.guest_name,
                nights=booking.nights,
                total=booking.total_eur,
            )
        )
        charge_handles = [
            pipe.add(_PREP_CHARGE.bind(desc=c.description, qty=c.quantity, price=c.unit_price))
            for c in charges
        ]
    created_booking = h_booking.one()
    return created_booking.checkout_booking_id, len(charge_handles)
```

</details>

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **6 RTTs** · **689k** instr · 1.25 ms · [`scenarios/core.rs`](../../bench/rust_seaorm/src/scenarios/core.rs)

```rust title="bench/rust_seaorm/src/scenarios/core.rs"
pub async fn tx_checkout(
    db: &DatabaseConnection,
    booking: &BookingInput,
    charges: &[ChargeInput],
) -> Result<(i64, usize), String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let b = checkout_booking::ActiveModel {
        reference_code: Set(booking.reference_code.clone()),
        guest_name: Set(booking.guest_name.clone()),
        nights: Set(booking.nights),
        total_eur: Set(booking.total_eur),
        ..Default::default()
    };
    let created = checkout_booking::Entity::insert(b)
        .exec_with_returning(&txn)
        .await
        .map_err(|e| e.to_string())?;
    let charge_models: Vec<checkout_charge::ActiveModel> = charges
        .iter()
        .map(|c| checkout_charge::ActiveModel {
            checkout_booking_id: Set(created.checkout_booking_id),
            description: Set(c.description.clone()),
            quantity: Set(c.quantity),
            unit_price: Set(c.unit_price),
            ..Default::default()
        })
        .collect();
    checkout_charge::Entity::insert_many(charge_models)
        .exec(&txn)
        .await
        .map_err(|e| e.to_string())?;
    txn.commit().await.map_err(|e| e.to_string())?;
    Ok((created.checkout_booking_id, charges.len()))
}
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **6 RTTs** · **2.3M** instr · 3.01 ms · [`oxyde_adapter.py`](../../bench/adapters/oxyde_adapter.py)

```python title="bench/adapters/oxyde_adapter.py"
async def tx_checkout(
    self, booking: BookingInput, charges: list[ChargeInput]
) -> tuple[int, int]:
    async with atomic():
        bk = await OxCheckoutBooking.objects.create(
            reference_code=booking.reference_code,
            guest_name=booking.guest_name,
            nights=booking.nights,
            total_eur=booking.total_eur,
        )
        assert bk.checkout_booking_id is not None
        await OxCheckoutCharge.objects.bulk_create(
            [
                {
                    "checkout_booking_id": bk.checkout_booking_id,
                    "description": c.description,
                    "quantity": c.quantity,
                    "unit_price": c.unit_price,
                }
                for c in charges
            ]
        )
    return int(bk.checkout_booking_id), len(charges)
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **4 RTTs** · **2.1M** instr · 2.64 ms · [`iceaxe_adapter.py`](../../bench/adapters/iceaxe_adapter.py)

```python title="bench/adapters/iceaxe_adapter.py"
async def tx_checkout(
    self, booking: BookingInput, charges: list[ChargeInput]
) -> tuple[int, int]:
    assert self._conn is not None
    async with self._conn.transaction():
        bk = _IxBooking(
            reference_code=booking.reference_code,
            guest_name=booking.guest_name,
            nights=booking.nights,
            total_eur=booking.total_eur,
        )
        await self._conn.insert([bk])
        assert bk.checkout_booking_id is not None
        await self._conn.insert(
            [
                _IxCharge(
                    checkout_booking_id=bk.checkout_booking_id,
                    description=c.description,
                    quantity=c.quantity,
                    unit_price=c.unit_price,
                )
                for c in charges
            ]
        )
    return int(bk.checkout_booking_id), len(charges)
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **4 RTTs** · **3.8M** instr · 3.34 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

```python title="bench/adapters/sqlalchemy_adapter.py"
async def tx_checkout(
    self, booking: BookingInput, charges: list[ChargeInput]
) -> tuple[int, int]:
    assert self._session_factory is not None
    async with self._session_factory() as s, s.begin():
        b = _Booking(
            reference_code=booking.reference_code,
            guest_name=booking.guest_name,
            nights=booking.nights,
            total_eur=booking.total_eur,
        )
        s.add(b)
        await s.flush()
        for c in charges:
            s.add(
                _Charge(
                    checkout_booking_id=b.checkout_booking_id,
                    description=c.description,
                    quantity=c.quantity,
                    unit_price=c.unit_price,
                )
            )
    return b.checkout_booking_id, len(charges)
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **4.4M** instr · 3.50 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

```python title="bench/adapters/sqlmodel_adapter.py"
async def tx_checkout(
    self, booking: BookingInput, charges: list[ChargeInput]
) -> tuple[int, int]:
    assert self._session_factory is not None
    async with self._session_factory() as s, s.begin():
        b = _SMBooking(
            reference_code=booking.reference_code,
            guest_name=booking.guest_name,
            nights=booking.nights,
            total_eur=booking.total_eur,
        )
        s.add(b)
        await s.flush()
        assert b.checkout_booking_id is not None
        for c in charges:
            s.add(
                _SMCharge(
                    checkout_booking_id=b.checkout_booking_id,
                    description=c.description,
                    quantity=c.quantity,
                    unit_price=c.unit_price,
                )
            )
    return b.checkout_booking_id, len(charges)
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **4 RTTs** · **2.4M** instr · 3.13 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

```python title="bench/adapters/django_adapter.py"
async def tx_checkout(
    self, booking: BookingInput, charges: list[ChargeInput]
) -> tuple[int, int]:
    assert self._Booking is not None
    assert self._Charge is not None
    with transaction.atomic():
        b: Any = self._Booking.objects.create(
            reference_code=booking.reference_code,
            guest_name=booking.guest_name,
            nights=booking.nights,
            total_eur=booking.total_eur,
        )
        self._Charge.objects.bulk_create(
            [
                self._Charge(
                    checkout_booking_id=b.checkout_booking_id,
                    description=c.description,
                    quantity=c.quantity,
                    unit_price=c.unit_price,
                )
                for c in charges
            ]
        )
    return int(b.checkout_booking_id), len(charges)
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Benchmarks](index.md) | [2 · Bulk Insert →](bulk-insert.md) |
<!-- /dorm:nav -->
