# 8 · M:N Junction & Nested Pydantic DTO (`nested_m2m_api`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 5 · Group Bookings & Folios](../story/05_joins_and_folios.md)

Hydrate **200 confirmed bookings** across **6 relational tables** — joining the lead guest (`Guest.alias("lead")`), room assignment, room, and dormitory, while nesting **two 1:N / M:N collections** (`payments` and M:N `companions` via the `booking_companion` junction table) straight into a typed **Pydantic v2 `BaseModel` DTO**. `pgdorm` compiles `Select.include(Guest, through=BookingCompanion, ...).include(Payment, ...).into(BookingM2mDetail)` into **1 single round trip** and hydrates the full nested DTO tree directly. Peer ORMs execute 3–24 eager-load round trips and validate each nested model in Python.

## Chart & metrics

![M:N junction and nested Pydantic DTO benchmark chart](../assets/art/diagrams/bench-nested-m2m.svg)

<!-- dorm:bench nested_m2m_api -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **78.0M** (47.4M + 30.5M) | 1.11 MiB | 1.89 ms | 58 B / 151.1 KiB | 6.45 ms |
| Iceaxe | **3** | **63.4M** (42.9M + 20.4M) | 1.86 MiB | 1.20 ms | 7.2 KiB / 107.6 KiB | 6.36 ms |
| Django ORM | **3** | **229.4M** (199.1M + 30.3M) | 2.76 MiB | 1.00 ms | 5.0 KiB / 102.2 KiB | 18.35 ms |
| SQLDataclass | **5** | **152.1M** (128.8M + 23.3M) | 2.02 MiB | 1.08 ms | 8.4 KiB / 100.6 KiB | 13.54 ms |
| SQLAlchemy 2 | **5** | **199.2M** (176.7M + 22.5M) | 4.10 MiB | 0.91 ms | 8.4 KiB / 121.7 KiB | 18.42 ms |
| SQLModel | **5** | **214.9M** (189.6M + 25.2M) | 4.42 MiB | 1.32 ms | 8.4 KiB / 121.7 KiB | 19.80 ms |
| Oxyde | **10** | **137.2M** (113.4M + 23.8M) | 3.14 MiB | 1.25 ms | 10.1 KiB / 131.0 KiB | 12.10 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Decorrelated columnar `Select.include(..., through=)` + trusted Pydantic hydration in 1 RTT**
>
> Real API endpoints rarely return flat tables — they return nested response DTOs combining N:1 chains, 1:N children, and M:N junction tables (`booking_companion`). `pgdorm` compiles `.include(..., through=...)` into a materialized base CTE (`WITH _pgd_inc_base AS MATERIALIZED`) joined against decorrelated single-probe `= ANY (ARRAY (...))` child aggregates using native PostgreSQL binary columnar `array_agg(...)` — scanning each child index once with zero JSONB serialization overhead — and constructs each `BookingM2mDetail` directly via pre-bound `__slots__` setters and trusted Pydantic v2 construction in **1 RTT**.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code nested_m2m_api -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.133.0` (psycopg[binary] (libpq)) · **1 RTT** · **47.4M** instr · 6.45 ms · [`pg_native_pgdorm.py`](../../bench/adapters/pg_native_pgdorm.py)

```python title="bench/adapters/pg_native_pgdorm.py"
class BookingM2mDetail(BaseModel):
    booking: Booking
    lead: Guest
    room: Room
    dormitory: Dormitory
    companions: list[Guest]
    payments: list[Payment]


LeadGuest = Guest.alias("lead")


_NESTED_M2M_STMT = (
    pgd.select(Booking)
    .join(LeadGuest, via=Booking.guest_id)
    .join(RoomAssignment)
    .join(Room)
    .join(Dormitory)
    .include(Guest, through=BookingCompanion, alias="companions", order_by=Guest.guest_id.asc())
    .include(Payment, alias="payments", order_by=Payment.payment_id.asc())
    .where(Booking.status_id == int(BookingStatus.CONFIRMED))
    .order_by(Booking.booking_id.asc())
    .into(BookingM2mDetail)
)


async def load_nested_m2m_bookings(self) -> Sequence[Any]:
    assert self._pool is not None
    return await self._pool.all(_NESTED_M2M_STMT)
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (asyncpg) · **5 RTTs** · **128.8M** instr · 13.54 ms · [`pg_native_sqldataclass.py`](../../bench/adapters/pg_native_sqldataclass.py)

```python title="bench/adapters/pg_native_sqldataclass.py"
async def load_nested_m2m_bookings(self) -> Sequence[Any]:
    assert self._engine is not None
    tg, tp, tbc = SdcGuest.__table__, SdcPayment.__table__, SdcBookingCompanion.__table__
    async with self._engine.connect() as conn:
        chain_rows = (await conn.execute(_m2m_chain_stmt())).mappings().all()
        if not chain_rows:
            return []
        bk_ids = [int(r["booking_id"]) for r in chain_rows]
        pm_map: dict[int, list[SdcPayment]] = {}
        for r in (
            await conn.execute(
                select(tp).where(tp.c.booking_id.in_(bk_ids)).order_by(tp.c.payment_id)
            )
        ).mappings():
            pm_map.setdefault(int(r["booking_id"]), []).append(SdcPayment(**dict(r)))
        comp_map: dict[int, list[SdcGuest]] = {}
        comp_rows = (
            await conn.execute(
                select(tbc.c.booking_id, tg)
                .join(tg, tbc.c.guest_id == tg.c.guest_id)
                .where(tbc.c.booking_id.in_(bk_ids))
                .order_by(tg.c.guest_id)
            )
        ).mappings()
        for r in comp_rows:
            bid = int(r["booking_id"])
            comp_map.setdefault(bid, []).append(
                SdcGuest(
                    guest_id=r["guest_id"],
                    first_name=r["first_name"],
                    last_name=r["last_name"],
                    loyalty_tier_id=r["loyalty_tier_id"],
                )
            )
    out: list[SaBookingM2mOut] = []
    for r in chain_rows:
        bid = int(r["booking_id"])
        bk = SdcBooking(
            booking_id=bid,
            guest_id=int(r["guest_id"]),
            reference_code=str(r["reference_code"]),
            status_id=int(r["status_id"]),
            nights=int(r["nights"]),
        )
        lead = SdcGuest(
            guest_id=int(r["guest_id"]),
            first_name=str(r["first_name"]),
            last_name=str(r["last_name"]),
            loyalty_tier_id=int(r["loyalty_tier_id"]),
        )
        room = SdcRoom(
            room_id=int(r["room_id"]),
            dormitory_id=int(r["dormitory_id"]),
            number=str(r["number"]),
            floor=int(r["floor"]),
        )
        dorm = SdcDormitory(
            dormitory_id=int(r["dormitory_id"]),
            region_id=int(r["region_id"]),
            name=str(r["dorm_name"]),
        )
        out.append(
            SaBookingM2mOut(
                booking=_BookingCoreOut.model_validate(bk),
                lead=_GuestOut.model_validate(lead),
                room=_RoomOut.model_validate(room),
                dormitory=_DormOut.model_validate(dorm),
                companions=[_GuestOut.model_validate(g) for g in comp_map.get(bid, [])],
                payments=[_PaymentOut.model_validate(p) for p in pm_map.get(bid, [])],
            )
        )
    return out
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **10 RTTs** · **113.4M** instr · 12.10 ms · [`pg_native_oxyde.py`](../../bench/adapters/pg_native_oxyde.py)

```python title="bench/adapters/pg_native_oxyde.py"
async def load_nested_m2m_bookings(self) -> Sequence[Any]:
    asns = await (
        OxRoomAssignment.objects.join("booking", "room")
        .filter(booking__status_id=int(BookingStatus.CONFIRMED))
        .order_by("booking_id")
        .all()
    )
    if not asns:
        return []
    bk_ids = [int(a.booking_id) for a in asns]
    guest_ids = list({int(a.booking.guest_id) for a in asns if a.booking is not None})
    dorm_ids = list({int(a.room.dormitory_id) for a in asns if a.room is not None})
    guests = {
        int(g.guest_id): g
        for g in await OxGuest.objects.filter(guest_id__in=guest_ids).all()
        if g.guest_id is not None
    }
    dorms = {
        int(d.dormitory_id): d
        for d in await OxDormitory.objects.filter(dormitory_id__in=dorm_ids).all()
        if d.dormitory_id is not None
    }
    payments = await (
        OxPayment.objects.filter(booking_id__in=bk_ids).order_by("payment_id").all()
    )
    comp_links = await (
        OxBookingCompanion.objects.join("guest")
        .filter(booking_id__in=bk_ids)
        .order_by("guest_id")
        .all()
    )
    pm_map: dict[int, list[OxPayment]] = {}
    for pm in payments:
        pm_map.setdefault(int(pm.booking_id), []).append(pm)
    comp_map: dict[int, list[OxGuest]] = {}
    for link in comp_links:
        if link.guest is not None:
            comp_map.setdefault(int(link.booking_id), []).append(link.guest)
    out: list[SaBookingM2mOut] = []
    for asn in asns:
        assert asn.booking is not None and asn.room is not None
        bid = int(asn.booking_id)
        out.append(
            SaBookingM2mOut(
                booking=_BookingCoreOut.model_validate(asn.booking),
                lead=_GuestOut.model_validate(guests[int(asn.booking.guest_id)]),
                room=_RoomOut.model_validate(asn.room),
                dormitory=_DormOut.model_validate(dorms[int(asn.room.dormitory_id)]),
                companions=[_GuestOut.model_validate(g) for g in comp_map.get(bid, [])],
                payments=[_PaymentOut.model_validate(p) for p in pm_map.get(bid, [])],
            )
        )
    return out
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **3 RTTs** · **42.9M** instr · 6.36 ms · [`pg_native_iceaxe.py`](../../bench/adapters/pg_native_iceaxe.py)

```python title="bench/adapters/pg_native_iceaxe.py"
async def load_nested_m2m_bookings(self) -> Sequence[Any]:
    assert self._conn is not None
    rows = await self._conn.exec(
        select((IxBooking, IxGuest, IxRoom, IxDormitory))
        .join(IxGuest, IxGuest.guest_id == IxBooking.guest_id)
        .join(IxRoomAssignment, IxRoomAssignment.booking_id == IxBooking.booking_id)
        .join(IxRoom, IxRoom.room_id == IxRoomAssignment.room_id)
        .join(IxDormitory, IxDormitory.dormitory_id == IxRoom.dormitory_id)
        .where(IxBooking.status_id == int(BookingStatus.CONFIRMED))
        .order_by(IxBooking.booking_id)
    )
    if not rows:
        return []
    bk_ids = [int(bk.booking_id or 0) for bk, *_ in rows]
    payments = await self._conn.exec(
        select(IxPayment).where(IxPayment.booking_id.in_(bk_ids)).order_by(IxPayment.payment_id)
    )
    comp_rows = await self._conn.exec(
        select((IxBookingCompanion.booking_id, IxGuest))
        .join(IxGuest, IxGuest.guest_id == IxBookingCompanion.guest_id)
        .where(IxBookingCompanion.booking_id.in_(bk_ids))
        .order_by(IxGuest.guest_id)
    )
    pm_map: dict[int, list[IxPayment]] = {}
    for pm in payments:
        pm_map.setdefault(pm.booking_id, []).append(pm)
    comp_map: dict[int, list[IxGuest]] = {}
    for bid, guest in comp_rows:
        comp_map.setdefault(int(bid), []).append(guest)

    return [
        IxBookingM2mOut(
            booking=bk,
            lead=lead,
            room=room,
            dormitory=dorm,
            companions=comp_map.get(int(bk.booking_id or 0), []),
            payments=pm_map.get(int(bk.booking_id or 0), []),
        )
        for bk, lead, room, dorm in rows
    ]
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **5 RTTs** · **176.7M** instr · 18.42 ms · [`pg_native_sa.py`](../../bench/adapters/pg_native_sa.py)

```python title="bench/adapters/pg_native_sa.py"
async def load_nested_m2m_bookings(self) -> Sequence[Any]:
    assert self._session_factory is not None
    stmt = (
        select(SaBooking)
        .where(SaBooking.status_id == int(BookingStatus.CONFIRMED))
        .options(
            joinedload(SaBooking.guest),
            joinedload(SaBooking.room_assignment)
            .joinedload(SaRoomAssignment.room)
            .joinedload(SaRoom.dormitory),
            selectinload(SaBooking.payments),
            selectinload(SaBooking.companions),
        )
        .order_by(SaBooking.booking_id)
    )
    async with self._session_factory() as s:
        bookings = list((await s.scalars(stmt)).unique().all())
    return [
        SaBookingM2mOut(
            booking=_BookingCoreOut.model_validate(b),
            lead=_GuestOut.model_validate(b.guest),
            room=_RoomOut.model_validate(b.room_assignment.room),
            dormitory=_DormOut.model_validate(b.room_assignment.room.dormitory),
            companions=[_GuestOut.model_validate(g) for g in b.companions],
            payments=[_PaymentOut.model_validate(p) for p in b.payments],
        )
        for b in bookings
    ]
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **5 RTTs** · **189.6M** instr · 19.80 ms · [`pg_native_sqlmodel.py`](../../bench/adapters/pg_native_sqlmodel.py)

```python title="bench/adapters/pg_native_sqlmodel.py"
async def load_nested_m2m_bookings(self) -> Sequence[Any]:
    assert self._session_factory is not None
    stmt = (
        select(SmBooking)
        .where(col(SmBooking.status_id) == int(BookingStatus.CONFIRMED))
        .options(
            joinedload(SmBooking.guest),  # type: ignore[arg-type]
            joinedload(SmBooking.room_assignment)  # type: ignore[arg-type]
            .joinedload(SmRoomAssignment.room)  # type: ignore[arg-type]
            .joinedload(SmRoom.dormitory),  # type: ignore[arg-type]
            selectinload(SmBooking.payments),  # type: ignore[arg-type]
        )
        .order_by(col(SmBooking.booking_id))
    )
    async with self._session_factory() as s:
        bookings = list((await s.exec(stmt)).unique().all())
        bk_ids = [b.booking_id for b in bookings if b.booking_id is not None]
        comp_rows = (
            await s.execute(
                sa.select(SmBookingCompanion.booking_id, SmGuest)
                .join(SmGuest, col(SmBookingCompanion.guest_id) == col(SmGuest.guest_id))
                .where(col(SmBookingCompanion.booking_id).in_(bk_ids))
                .order_by(col(SmGuest.guest_id))
            )
        ).all()
    comp_map: dict[int, list[SmGuest]] = {}
    for bid, g in comp_rows:
        comp_map.setdefault(int(bid), []).append(g)
    return [
        SaBookingM2mOut(
            booking=_BookingCoreOut.model_validate(b),
            lead=_GuestOut.model_validate(b.guest),
            room=_RoomOut.model_validate(b.room_assignment.room),
            dormitory=_DormOut.model_validate(b.room_assignment.room.dormitory),
            companions=[
                _GuestOut.model_validate(g) for g in comp_map.get(int(b.booking_id or 0), [])
            ],
            payments=[_PaymentOut.model_validate(p) for p in b.payments],
        )
        for b in bookings
    ]
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **3 RTTs** · **199.1M** instr · 18.35 ms · [`pg_native_django.py`](../../bench/adapters/pg_native_django.py)

```python title="bench/adapters/pg_native_django.py"
async def load_nested_m2m_bookings(self) -> Sequence[Any]:
    _, _, _, _, _, asn_m, _, pm_m = build_django_stay_models()
    _, _, comp_m, _ = build_django_native_models()
    asns = list(
        asn_m.objects.filter(booking__status_id=int(BookingStatus.CONFIRMED))
        .select_related("booking", "booking__guest", "room", "room__dormitory")
        .order_by("booking_id")
    )
    bk_ids = [a.booking_id for a in asns]
    pm_map: dict[int, list[Any]] = {}
    for pm in pm_m.objects.filter(booking_id__in=bk_ids).order_by("payment_id"):
        pm_map.setdefault(pm.booking_id, []).append(pm)
    comp_map: dict[int, list[Any]] = {}
    for link in (
        comp_m.objects.filter(booking_id__in=bk_ids)
        .select_related("guest")
        .order_by("guest_id")
    ):
        comp_map.setdefault(link.booking_id, []).append(link.guest)
    return [
        SaBookingM2mOut(
            booking=_BookingCoreOut.model_validate(a.booking),
            lead=_GuestOut.model_validate(a.booking.guest),
            room=_RoomOut.model_validate(a.room),
            dormitory=_DormOut.model_validate(a.room.dormitory),
            companions=[_GuestOut.model_validate(g) for g in comp_map.get(a.booking_id, [])],
            payments=[_PaymentOut.model_validate(p) for p in pm_map.get(a.booking_id, [])],
        )
        for a in asns
    ]
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 7 · Deep Stay Graph](deep-join-graph.md) | [9 · DISTINCT ON Latest →](distinct-on-latest.md) |
<!-- /dorm:nav -->
