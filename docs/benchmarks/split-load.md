# 5 · Parent + Children Graph Load (`split_load`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 5 · Group Bookings & Folios](../story/05_joins_and_folios.md)

Load **200 bookings + 2,000 charges** (10 charges per booking) without N+1 queries or Cartesian row duplication. `pgdorm` uses `Select.include().into(...)` (decorrelated materialized CTE + single-probe `= ANY (ARRAY (...))` + native binary columnar `array_agg(...)`, **1 RTT**) against `selectinload()` (SQLAlchemy/SQLModel) and `prefetch_related()` (Django).

## Chart & metrics

![Parent and children graph load CPU instructions and RTTs chart](../assets/art/diagrams/bench-split-load.svg)

<!-- dorm:bench split_load -->
| ORM | Instr (Client + PG) | RTTs | Peak Py | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **33.2M** (18.2M + 15.0M) | 6 | 0 B | 0.73 ms | 3.07 ms |
| **pgdorm** | **41.9M** (19.5M + 22.4M) | 1 | 693.4 KiB | 1.56 ms | 3.88 ms |
| Iceaxe | **62.0M** (48.5M + 13.5M) | 2 | 2.27 MiB | 0.82 ms | 4.86 ms |
| Oxyde | **94.2M** (80.0M + 14.2M) | 4 | 3.32 MiB | 0.72 ms | 6.86 ms |
| SQLAlchemy 2 | **136.5M** (122.0M + 14.5M) | 4 | 4.40 MiB | 1.28 ms | 11.83 ms |
| SQLModel | **156.2M** (142.0M + 14.2M) | 4 | 4.91 MiB | 0.79 ms | 13.94 ms |
| Django ORM | **181.6M** (166.4M + 15.2M) | 2 | 2.21 MiB | 0.76 ms | 13.29 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Constant SQL shape and 1 RTT via decorrelated columnar aggregation**
>
> `Select.include().into(...)` materializes the parent set once (`WITH _pgd_inc_base AS MATERIALIZED`) and `LEFT JOIN`s a single decorrelated child aggregate (`WHERE fk = ANY (ARRAY (...)) GROUP BY fk`) with native PostgreSQL binary columnar `array_agg(...)` — zero JSONB serialization/parsing, one child index probe instead of N correlated loops, one constant prepared statement whether you load 1 parent or 2,000 parents, and zero extra `BEGIN`/`ROLLBACK` or `RESET ALL` round trips.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code split_load -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.131.0` (pgdorm-wire (Rust)) · **1 RTT** · **19.5M** instr · 3.88 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
_BOOKINGS_WITH_CHARGES_STMT = (
    pgd.select(CheckoutBooking)
    .include(
        CheckoutCharge,
        alias="charges",
        order_by=(CheckoutCharge.checkout_charge_id.asc(),),
    )
    .order_by(CheckoutBooking.checkout_booking_id.asc())
)


async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    assert self._pool is not None
    rows = await self._pool.all(_BOOKINGS_WITH_CHARGES_STMT.into(_BookingWithCharges))
    return [(b.reference_code, len(b.charges)) for b in rows]
```

</details>

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **6 RTTs** · **18.2M** instr · 3.07 ms · [`scenarios/core.rs`](../../bench/rust_seaorm/src/scenarios/core.rs)

```rust title="bench/rust_seaorm/src/scenarios/core.rs"
pub async fn load_bookings_with_charges(
    db: &DatabaseConnection,
) -> Result<Vec<(String, usize)>, String> {
    let bookings = checkout_booking::Entity::find()
        .order_by_asc(checkout_booking::Column::CheckoutBookingId)
        .all(db)
        .await
        .map_err(|e| e.to_string())?;
    let charges = bookings
        .load_many(checkout_charge::Entity, db)
        .await
        .map_err(|e| e.to_string())?;
    Ok(bookings
        .into_iter()
        .zip(charges)
        .map(|(b, chs)| (b.reference_code, chs.len()))
        .collect())
}
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **4 RTTs** · **80.0M** instr · 6.86 ms · [`oxyde_adapter.py`](../../bench/adapters/oxyde_adapter.py)

```python title="bench/adapters/oxyde_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    bookings = await (
        OxCheckoutBooking.objects.prefetch("charges").order_by("checkout_booking_id").all()
    )
    return [(b.reference_code, len(b.charges)) for b in bookings]
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **2 RTTs** · **48.5M** instr · 4.86 ms · [`iceaxe_adapter.py`](../../bench/adapters/iceaxe_adapter.py)

```python title="bench/adapters/iceaxe_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    assert self._conn is not None
    bookings = await self._conn.exec(
        select(_IxBooking).order_by(_IxBooking.checkout_booking_id)
    )
    if not bookings:
        return []
    bk_ids = [int(b.checkout_booking_id or 0) for b in bookings]
    charges = await self._conn.exec(
        select(_IxCharge)
        .where(_IxCharge.checkout_booking_id.in_(bk_ids))
        .order_by(_IxCharge.checkout_charge_id)
    )
    counts: dict[int, int] = {}
    for ch in charges:
        counts[ch.checkout_booking_id] = counts.get(ch.checkout_booking_id, 0) + 1
    return [
        (b.reference_code, counts.get(int(b.checkout_booking_id or 0), 0)) for b in bookings
    ]
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **4 RTTs** · **122.0M** instr · 11.83 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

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

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **142.0M** instr · 13.94 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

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

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **2 RTTs** · **166.4M** instr · 13.29 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

```python title="bench/adapters/django_adapter.py"
async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
    assert self._Booking is not None
    bookings: Any = list(
        self._Booking.objects.prefetch_related("charges").order_by("checkout_booking_id")
    )
    return [(b.reference_code, len(list(b.charges.all()))) for b in bookings]
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 4 · Point Lookup](point-lookup.md) | [6 · Deep Stay Graph →](deep-join-graph.md) |
<!-- /dorm:nav -->
