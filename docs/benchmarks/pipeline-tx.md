# 1 · Multi-Statement Transaction (`pipeline_tx`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

Insert **1 booking + 3 child charges + commit** atomically inside a single database transaction. `pgdorm` fuses `BEGIN`, the parent `INSERT`, three child `INSERT`s referencing `pg.currval()`, and `COMMIT` into **1 single wire round trip** via `tx.pipeline(commit=True)`. We benchmark **both** ad-hoc AST compilation per call and compile-once `pg.prepare()` templates.

## Chart & metrics

![Multi-statement transaction wire RTTs chart](../assets/art/diagrams/bench-pipeline-tx.svg)

<!-- dorm:bench pipeline_tx -->
| ORM / Path | RTTs | Instr (Client + PG) | Server ms | Sent / Recv | ms (IQR) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm (`pg.prepare()`)** | **1** | **3.1M** (996k + 2.1M) | 0.38 ms | 502 B / 495 B | 2.32 ms (IQR 1.32) |
| **pgdorm (ad-hoc AST)** | **1** | **4.6M** (2.6M + 2.0M) | 0.15 ms | 502 B / 495 B | 1.80 ms (IQR 0.14) |
| SQLDataclass | **4** | **5.1M** (1.9M + 3.2M) | 0.14 ms | 603 B / 209 B | 2.46 ms (IQR 0.44) |
| Peewee | **4** | **5.8M** (1.9M + 3.8M) | 0.14 ms | 766 B / 240 B | 3.16 ms (IQR 1.91) |
| Django ORM | **4** | **6.0M** (2.4M + 3.6M) | 0.09 ms | 589 B / 220 B | 2.72 ms (IQR 0.49) |
| SQLAlchemy 2 | **4** | **7.4M** (3.9M + 3.5M) | 0.14 ms | 395 B / 201 B | 3.80 ms (IQR 0.60) |
| SQLModel | **4** | **7.8M** (4.4M + 3.4M) | 0.16 ms | 395 B / 201 B | 3.31 ms (IQR 0.70) |
| Tortoise ORM | **5** | **5.5M** (1.7M + 3.8M) | 0.12 ms | 551 B / 322 B | 2.56 ms (IQR 0.29) |
| Piccolo ORM | **5** | **6.4M** (2.5M + 3.9M) | 0.14 ms | 467 B / 291 B | 2.66 ms (IQR 0.31) |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why RTTs dominate once you leave localhost**
>
> Every ORM above ran against local Docker, where 4 extra round trips cost under a millisecond. On a networked deployment, `RTTs × your DB ping` sets the network latency floor delta: at a **2 ms** ping, `1 RTT` adds **2 ms** while `4–5 RTTs` add **8–10 ms** before PostgreSQL executes a single byte. Keep the client-side cost in view too: on tiny sub-millisecond localhost transactions, per-call client overhead can outweigh 1–2 extra RTTs, so measure on your actual network path to confirm the crossover.
>
> Also notice the honest CPU finding: compiling four fresh ad-hoc ASTs per call (`<!-- dorm:benchval pipeline_tx.pgdorm.instr -->2.6M<!-- /dorm:benchval -->`) costs slightly more client instructions than Tortoise (`<!-- dorm:benchval pipeline_tx.tortoise.instr -->1.7M<!-- /dorm:benchval -->`) and Peewee (`<!-- dorm:benchval pipeline_tx.peewee.instr -->1.9M<!-- /dorm:benchval -->`). Pre-compiling hot statements once with [`pg.prepare()`](../guide/prepared-queries.md) cuts `pgdorm` to **`<!-- dorm:benchval pipeline_tx.prepared_variant.pgdorm.instr -->996k<!-- /dorm:benchval -->`** — fewer instructions than every peer while keeping **`<!-- dorm:benchval pipeline_tx.pgdorm.rtts -->1<!-- /dorm:benchval -->` RTT**.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code pipeline_tx -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.14.0` (pgdorm-wire (Rust)) · **1 RTT** · **996k** instr (`pg.prepare()`) / **2.6M** instr (ad-hoc) · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
_PREP_BOOKING = pg.prepare(
    lambda ref, guest, nights, total: (
        pg.insert(CheckoutBooking)
        .values(
            CheckoutBooking(reference_code=ref, guest_name=guest, nights=nights, total_eur=total)
        )
        .returning(CheckoutBooking)
    )
)


_PREP_CHARGE = pg.prepare(
    lambda desc, qty, price: (
        pg.insert(CheckoutCharge)
        .values(
            CheckoutCharge(
                checkout_booking_id=pg.currval(CheckoutBooking.checkout_booking_id),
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
            pg.insert(CheckoutBooking).values(booking, by_name=True).returning(CheckoutBooking)
        )
        bid_val = pg.currval(CheckoutBooking.checkout_booking_id)
        charge_handles = [
            pipe.add(
                pg.insert(CheckoutCharge)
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

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **4 RTTs** · **3.9M** instr · 3.80 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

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

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **4.4M** instr · 3.31 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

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

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (psycopg3 (sync)) · **4 RTTs** · **1.9M** instr · 2.46 ms · [`sqldataclass_adapter.py`](../../bench/adapters/sqldataclass_adapter.py)

```python title="bench/adapters/sqldataclass_adapter.py"
async def tx_checkout(
    self, booking: BookingInput, charges: list[ChargeInput]
) -> tuple[int, int]:
    assert self._engine is not None
    with self._engine.begin() as conn:
        bid = int(
            conn.execute(
                insert(SdBooking.__table__)
                .values(
                    reference_code=booking.reference_code,
                    guest_name=booking.guest_name,
                    nights=booking.nights,
                    total_eur=booking.total_eur,
                )
                .returning(SdBooking.__table__.c.checkout_booking_id)
            ).scalar_one()
        )
        insert_many(
            conn,
            SdCharge,
            [
                {
                    "checkout_booking_id": bid,
                    "description": c.description,
                    "quantity": c.quantity,
                    "unit_price": c.unit_price,
                }
                for c in charges
            ],
        )
    return bid, len(charges)
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **4 RTTs** · **2.4M** instr · 2.72 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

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

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **5 RTTs** · **1.7M** instr · 2.56 ms · [`tortoise_adapter.py`](../../bench/adapters/tortoise_adapter.py)

```python title="bench/adapters/tortoise_adapter.py"
async def tx_checkout(
    self, booking: BookingInput, charges: list[ChargeInput]
) -> tuple[int, int]:
    async with in_transaction():
        b = await _TBooking.create(
            reference_code=booking.reference_code,
            guest_name=booking.guest_name,
            nights=booking.nights,
            total_eur=booking.total_eur,
        )
        await _TCharge.bulk_create(
            [
                _TCharge(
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

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **5 RTTs** · **2.5M** instr · 2.66 ms · [`piccolo_adapter.py`](../../bench/adapters/piccolo_adapter.py)

```python title="bench/adapters/piccolo_adapter.py"
async def tx_checkout(
    self, booking: BookingInput, charges: list[ChargeInput]
) -> tuple[int, int]:
    assert self._engine is not None
    async with self._engine.transaction():
        inserted = await self._Booking.insert(
            self._Booking(
                reference_code=booking.reference_code,
                guest_name=booking.guest_name,
                nights=booking.nights,
                total_eur=booking.total_eur,
            )
        ).returning(self._Booking.checkout_booking_id)
        bid = int(inserted[0]["checkout_booking_id"])
        await self._Charge.insert(
            *[
                self._Charge(
                    checkout_booking_id=bid,
                    description=c.description,
                    quantity=c.quantity,
                    unit_price=c.unit_price,
                )
                for c in charges
            ]
        )
    return bid, len(charges)
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **4 RTTs** · **1.9M** instr · 3.16 ms · [`peewee_adapter.py`](../../bench/adapters/peewee_adapter.py)

```python title="bench/adapters/peewee_adapter.py"
async def tx_checkout(
    self, booking: BookingInput, charges: list[ChargeInput]
) -> tuple[int, int]:
    assert self._db is not None
    with self._db.atomic():
        b = _PWBooking.create(
            reference_code=booking.reference_code,
            guest_name=booking.guest_name,
            nights=booking.nights,
            total_eur=booking.total_eur,
        )
        _PWCharge.insert_many(
            [
                {
                    "checkout_booking": b.checkout_booking_id,
                    "description": c.description,
                    "quantity": c.quantity,
                    "unit_price": c.unit_price,
                }
                for c in charges
            ]
        ).execute()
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
