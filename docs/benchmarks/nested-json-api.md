# 10 · Nested Parent + Children JSON API (`nested_json_api`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 9 · The Endless Guest List](../story/09_keyset_pagination_plans.md)

Fetch **200 bookings + 2,000 nested charges** and return a verified UTF-8 JSON API response (`[{"reference_code": …, "charges": […]}, …]`). `pgdorm` compiles declarative `Select.include().into()` directly into a decorrelated CTE JSON aggregation (`JsonMode.SERVER` default) via `pool.json()` in **<!-- dorm:benchval nested_json_api.pgdorm.rtts -->1<!-- /dorm:benchval --> RTT** with zero Python model hydration (`JsonMode.CLIENT` available as explicit opt-in) — retiring **<!-- dorm:benchval nested_json_api.ratio_range -->2×–4×<!-- /dorm:benchval --> fewer total CPU instructions** (client + PostgreSQL combined) than peer Python ORMs.

## Chart & metrics

![Nested parent and children JSON API CPU instructions chart](../assets/art/diagrams/bench-nested-json.svg)

<!-- dorm:bench nested_json_api -->
| ORM | Instr (Client + PG) | Peak Py | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **49.5M** (3.5M + 46.0M) | 270.5 KiB | **1** | 3.08 ms | 4.37 ms |
| Iceaxe | **80.3M** (67.1M + 13.2M) | 2.80 MiB | **2** | 0.79 ms | 6.10 ms |
| Oxyde | **109.7M** (95.2M + 14.4M) | 3.32 MiB | **4** | 0.80 ms | 7.85 ms |
| SQLAlchemy 2 | **150.2M** (135.6M + 14.6M) | 4.42 MiB | **4** | 0.76 ms | 13.17 ms |
| SQLModel | **171.5M** (157.2M + 14.3M) | 4.92 MiB | **4** | 0.70 ms | 14.76 ms |
| SQLDataclass | **198.1M** (183.2M + 14.9M) | 2.12 MiB | **4** | 1.70 ms | 17.08 ms |
| Django ORM | **209.6M** (194.0M + 15.6M) | 3.09 MiB | **2** | 0.76 ms | 15.04 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Best practice: Decorrelated CTE `Select.include().into()` + `pool.json()` (`JsonMode.SERVER` default)**
>
> Passing declarative `Select.include(...).into(Dto)` directly to `pool.json()` defaults to **`JsonMode.SERVER`**, compiling a decorrelated materialized CTE (`WITH _p AS MATERIALIZED (...), _c0 AS (SELECT fk, json_agg(json_build_object(...) ORDER BY ...) ...) SELECT coalesce(json_agg(json_build_object(...)), '[]'::json) FROM _p LEFT JOIN _c0 ...`) that keeps **1 RTT** and minimal Python heap (`<!-- dorm:benchval nested_json_api.pgdorm.peak_py -->270.5 KiB<!-- /dorm:benchval -->`) without N+1 queries or Cartesian blowup. Pass `mode=pgd.enums.JsonMode.CLIENT` explicitly whenever you want client-side serialization from binary wire arrays.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code nested_json_api -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.133.0` (psycopg[binary] (libpq)) · **1 RTT** · **3.5M** instr · 4.37 ms · [`pgdorm_adapter.py`](../../bench/adapters/pgdorm_adapter.py)

```python title="bench/adapters/pgdorm_adapter.py"
@dataclass(frozen=True, kw_only=True, slots=True)
class _ChargeJsonOut:
    checkout_charge_id: int
    description: str
    quantity: int
    unit_price: Decimal


@dataclass(frozen=True, kw_only=True, slots=True)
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

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (asyncpg) · **4 RTTs** · **183.2M** instr · 17.08 ms · [`sqldataclass_adapter.py`](../../bench/adapters/sqldataclass_adapter.py)

```python title="bench/adapters/sqldataclass_adapter.py"
async def nested_json_bookings(self) -> bytes:
    assert self._engine is not None
    tb, tc = _SDCBooking.__table__, _SDCCharge.__table__
    async with self._engine.connect() as conn:
        bookings = [
            _SDCBooking(**dict(r))
            for r in (
                await conn.execute(select(tb).order_by(tb.c.checkout_booking_id))
            ).mappings()
        ]
        bk_ids = [b.checkout_booking_id for b in bookings if b.checkout_booking_id is not None]
        ch_map: dict[int, list[_SDCCharge]] = {}
        for r in (
            await conn.execute(
                select(tc)
                .where(tc.c.checkout_booking_id.in_(bk_ids))
                .order_by(tc.c.checkout_charge_id)
            )
        ).mappings():
            ch = _SDCCharge(**dict(r))
            ch_map.setdefault(ch.checkout_booking_id, []).append(ch)
    payload = [
        BookingNestedOut(
            checkout_booking_id=int(b.checkout_booking_id or 0),
            reference_code=b.reference_code,
            guest_name=b.guest_name,
            nights=b.nights,
            total_eur=b.total_eur,
            charges=[
                ChargeOut.model_validate(c)
                for c in ch_map.get(int(b.checkout_booking_id or 0), [])
            ],
        )
        for b in bookings
    ]
    return TA_BOOKINGS_NESTED.dump_json(payload)
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **4 RTTs** · **95.2M** instr · 7.85 ms · [`oxyde_adapter.py`](../../bench/adapters/oxyde_adapter.py)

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

**Iceaxe** `0.18.0` (asyncpg + Cython) · **2 RTTs** · **67.1M** instr · 6.10 ms · [`iceaxe_adapter.py`](../../bench/adapters/iceaxe_adapter.py)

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

**SQLAlchemy 2** `2.1.10` (asyncpg) · **4 RTTs** · **135.6M** instr · 13.17 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/sqlalchemy_adapter.py)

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

**SQLModel** `0.0.50` (asyncpg) · **4 RTTs** · **157.2M** instr · 14.76 ms · [`sqlmodel_adapter.py`](../../bench/adapters/sqlmodel_adapter.py)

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

**Django ORM** `6.1.4` (psycopg3) · **2 RTTs** · **194.0M** instr · 15.04 ms · [`django_adapter.py`](../../bench/adapters/django_adapter.py)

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
| [← 9 · DISTINCT ON Latest](distinct-on-latest.md) | [11 · Binary COPY →](copy-ingest.md) |
<!-- /dorm:nav -->
