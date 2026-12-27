# 7 · M:N Junction & Nested Pydantic DTO (`nested_m2m_api`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 5 · Group Bookings & Folios](../story/05_joins_and_folios.md)

Hydrate **200 confirmed bookings** across **6 relational tables** — joining the lead guest (`Guest.alias("lead")`), room assignment, room, and dormitory, while nesting **two 1:N / M:N collections** (`payments` and M:N `companions` via the `booking_companion` junction table) straight into a typed **Pydantic v2 `BaseModel` DTO**. `pgdorm` compiles `Select.include(Guest, through=BookingCompanion, ...).include(Payment, ...).into(BookingM2mDetail)` into **1 single round trip** and hydrates the full nested DTO tree directly. Peer ORMs execute 3–24 eager-load round trips and validate each nested model in Python.

## Chart & metrics

![M:N junction and nested Pydantic DTO benchmark chart](../assets/art/diagrams/bench-nested-m2m.svg)

<!-- dorm:bench nested_m2m_api -->
| ORM | RTTs | Instr (Client + PG) | Peak Py | Server ms | Sent / Recv | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **1** | **84.5M** (53.7M + 30.9M) | 1.11 MiB | 1.91 ms | 58 B / 151.1 KiB | 6.86 ms |
| Iceaxe | **3** | **63.3M** (42.9M + 20.3M) | 1.86 MiB | 1.29 ms | 7.2 KiB / 107.6 KiB | 6.27 ms |
| Django ORM | **3** | **229.6M** (199.5M + 30.1M) | 2.76 MiB | 0.99 ms | 5.0 KiB / 102.2 KiB | 18.56 ms |
| SQLAlchemy 2 | **5** | **198.6M** (176.4M + 22.2M) | 4.09 MiB | 0.90 ms | 8.4 KiB / 121.7 KiB | 19.14 ms |
| SQLModel | **5** | **218.1M** (193.2M + 24.9M) | 4.42 MiB | 1.52 ms | 8.4 KiB / 121.7 KiB | 20.70 ms |
| Oxyde | **10** | **138.9M** (114.2M + 24.6M) | 3.14 MiB | 1.04 ms | 10.1 KiB / 131.0 KiB | 12.07 ms |
| SeaORM (Rust) | **24** | **49.4M** (18.0M + 31.4M) | 0 B | 0.80 ms | 25.9 KiB / 101.7 KiB | 8.35 ms |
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

**pgdorm** `0.132.0` (psycopg[binary] (libpq)) · **1 RTT** · **53.7M** instr · 6.86 ms · [`pg_native_pgdorm.py`](../../bench/adapters/pg_native_pgdorm.py)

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

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **24 RTTs** · **18.0M** instr · 8.35 ms · [`scenarios/pg_native.rs`](../../bench/rust_seaorm/src/scenarios/pg_native.rs)

```rust title="bench/rust_seaorm/src/scenarios/pg_native.rs"
pub async fn load_nested_m2m_bookings(
    db: &DatabaseConnection,
) -> Result<Vec<NestedM2mRow>, String> {
    let bookings = booking::Entity::find()
        .filter(booking::Column::StatusId.eq(STATUS_CONFIRMED))
        .order_by_asc(booking::Column::BookingId)
        .all(db)
        .await
        .map_err(|e| e.to_string())?;
    if bookings.is_empty() {
        return Ok(Vec::new());
    }
    let bk_ids: Vec<i64> = bookings.iter().map(|b| b.booking_id).collect();
    let guests = bookings.load_one(guest::Entity, db).await.map_err(|e| e.to_string())?;
    let assignments = bookings
        .load_one(room_assignment::Entity, db)
        .await
        .map_err(|e| e.to_string())?;
    let room_ids: Vec<i64> =
        assignments.iter().filter_map(|a| a.as_ref().map(|x| x.room_id)).collect();
    let rooms: HashMap<i64, room::Model> = room::Entity::find()
        .filter(room::Column::RoomId.is_in(room_ids))
        .all(db)
        .await
        .map_err(|e| e.to_string())?
        .into_iter()
        .map(|r| (r.room_id, r))
        .collect();
    let dorm_ids: Vec<i64> = rooms.values().map(|r| r.dormitory_id).collect();
    let dorms: HashMap<i64, dormitory::Model> = dormitory::Entity::find()
        .filter(dormitory::Column::DormitoryId.is_in(dorm_ids))
        .all(db)
        .await
        .map_err(|e| e.to_string())?
        .into_iter()
        .map(|d| (d.dormitory_id, d))
        .collect();
    let payments_by_bk =
        bookings.load_many(payment::Entity, db).await.map_err(|e| e.to_string())?;
    let links = booking_companion::Entity::find()
        .filter(booking_companion::Column::BookingId.is_in(bk_ids))
        .order_by_asc(booking_companion::Column::GuestId)
        .all(db)
        .await
        .map_err(|e| e.to_string())?;
    let comp_gids: Vec<i64> = links.iter().map(|l| l.guest_id).collect();
    let comp_guests: HashMap<i64, guest::Model> = guest::Entity::find()
        .filter(guest::Column::GuestId.is_in(comp_gids))
        .all(db)
        .await
        .map_err(|e| e.to_string())?
        .into_iter()
        .map(|g| (g.guest_id, g))
        .collect();
    let mut comp_by_bk: HashMap<i64, Vec<guest::Model>> = HashMap::new();
    for l in links {
        if let Some(g) = comp_guests.get(&l.guest_id) {
            comp_by_bk.entry(l.booking_id).or_default().push(g.clone());
        }
    }

    let mut out = Vec::with_capacity(bookings.len());
    for (((bk, g_opt), a_opt), pms) in
        bookings.into_iter().zip(guests).zip(assignments).zip(payments_by_bk)
    {
        let lead = g_opt.ok_or_else(|| "missing lead guest".to_string())?;
        let asn = a_opt.ok_or_else(|| "missing assignment".to_string())?;
        let rm = rooms.get(&asn.room_id).cloned().ok_or_else(|| "missing room".to_string())?;
        let dorm = dorms.get(&rm.dormitory_id).cloned().ok_or_else(|| "missing dorm".to_string())?;
        let companions = comp_by_bk.remove(&bk.booking_id).unwrap_or_default();
        out.push(NestedM2mRow { booking: bk, lead, room: rm, dormitory: dorm, companions, payments: pms });
    }
    Ok(out)
}
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **10 RTTs** · **114.2M** instr · 12.07 ms · [`pg_native_oxyde.py`](../../bench/adapters/pg_native_oxyde.py)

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

**Iceaxe** `0.18.0` (asyncpg + Cython) · **3 RTTs** · **42.9M** instr · 6.27 ms · [`pg_native_iceaxe.py`](../../bench/adapters/pg_native_iceaxe.py)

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

**SQLAlchemy 2** `2.1.10` (asyncpg) · **5 RTTs** · **176.4M** instr · 19.14 ms · [`pg_native_sa.py`](../../bench/adapters/pg_native_sa.py)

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

**SQLModel** `0.0.50` (asyncpg) · **5 RTTs** · **193.2M** instr · 20.70 ms · [`pg_native_sqlmodel.py`](../../bench/adapters/pg_native_sqlmodel.py)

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

**Django ORM** `6.1.4` (psycopg3) · **3 RTTs** · **199.5M** instr · 18.56 ms · [`pg_native_django.py`](../../bench/adapters/pg_native_django.py)

```python title="bench/adapters/pg_native_django.py"
async def load_nested_m2m_bookings(self) -> Sequence[Any]:
    _, _, _, _, _, asn_m, _, pm_m = build_django_stay_models()
    _, _, comp_m = build_django_native_models()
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
| [← 6 · Deep Stay Graph](deep-join-graph.md) | [8 · DISTINCT ON Latest →](distinct-on-latest.md) |
<!-- /dorm:nav -->
