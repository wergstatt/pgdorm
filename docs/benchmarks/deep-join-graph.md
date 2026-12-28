# 7 · Deep Multi-Join Stay Graph (`deep_join_graph`)

[← All benchmarks](index.md) · **Related field note:** [Field Note 3 · Nested Hydration & Graphs](../story/field_notes_nested_hydration.md)

Hydrate **200 active Elephant Dormitory stays** across **7 linked tables** without N+1 queries or Cartesian 1:N row multiplication:

- **4-hop N:1 ancestor chain + sibling N:1**: `Booking` → `Guest`, and `Booking` ← `RoomAssignment` → `Room` → `Dormitory` → `Region` (filtered by `status_id = CONFIRMED` and target region codes).
- **2 parallel 1:N branches**: `Charge` (5 per booking = 1,000 rows) and `Payment` (1 per booking = 200 rows).

`pgdorm` combines **explicit Nested `Select.into(BookingCard)`** (1 RTT, pre-bound positional `__slots__` hydration over a 5-table `JOIN ... USING` chain) with a **1-RTT pipelined `= ANY($1)` split fetch** for `Charge` and `Payment` (**2 RTTs total**, constant SQL shapes) — compared against SQLAlchemy 2 & SQLModel (`joinedload` + `selectinload`) and Django ORM (`select_related` + `filter(booking_id__in=...)`).

## Chart & metrics

![Deep 7-table stay graph CPU instructions and RTTs chart](../assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Iceaxe | **71.3M** (51.4M + 19.8M) | 6.4 KiB | 3 | 3 | 1.21 ms | 6.38 ms |
| Oxyde | **87.1M** (65.9M + 21.2M) | 7.7 KiB | 14 | 6 | 0.78 ms | 9.25 ms |
| **pgdorm** | **88.0M** (69.0M + 19.0M) | 2.9 KiB | 2 | 3 | 1.11 ms | 7.54 ms |
| SQLDataclass | **126.9M** (105.5M + 21.5M) | 2.9 KiB | 5 | 6 | 1.11 ms | 11.47 ms |
| SQLAlchemy 2 | **140.4M** (110.2M + 30.2M) | 17.2 KiB | 5 | 6 | 1.46 ms | 14.35 ms |
| Django ORM | **144.9M** (120.3M + 24.6M) | 6.8 KiB | 3 | 6 | 1.26 ms | 12.28 ms |
| SQLModel | **158.5M** (128.0M + 30.5M) | 19.3 KiB | 5 | 6 | 1.56 ms | 15.78 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why 2 RTTs + Nested `.into()` beats both Cartesian JOINs and 5-RTT eager loaders**
>
> - **No Cartesian M×N blowup**: Joining two parallel 1:N branches (`Charge` × `Payment`) into the root `SELECT` multiplies every parent row by `|Charges| × |Payments|` and forces deduplication in Python. Keeping the 4-hop N:1 ancestor chain in **RTT 1** (`Select.into(BookingCard)`) and pipelining both 1:N child tables in **RTT 2** (`Charge` + `Payment` under a single `Sync`) eliminates both row duplication and sequential round trips.
> - **Constant SQL shapes (`= ANY($1)`)**: Both child queries bind `bk_ids` as a single typed `BIGINT[]` parameter (`WHERE booking_id = ANY($1)`). Whether a request returns 10 stays or 200 stays, PostgreSQL caches **3** prepared statements total. Peers that emit variable-length `IN ($1, ..., $N)` generate a new SQL shape for every distinct parent count.
> - **Explicit vs. implicit eager loading**: `pgdorm` keeps models pure and explicit: you declare the exact nested projection DTO at the query site with `.into(BookingCard)` instead of relying on implicit session-tracked relationship graphs.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code deep_join_graph -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.133.0` (psycopg[binary] (libpq)) · **2 RTTs** · **69.0M** instr · 7.54 ms · [`stay_pgdorm.py`](../../bench/adapters/stay_pgdorm.py)

```python title="bench/adapters/stay_pgdorm.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    assert self._pool is not None
    cards = await self._pool.all(
        pgd.select(Booking)
        .join(Guest)
        .join(RoomAssignment)
        .join(Room)
        .join(Dormitory)
        .join(Region)
        .where(
            (Booking.status_id == int(BookingStatus.CONFIRMED))
            & Region.code.in_any(list(region_codes))
        )
        .order_by(Booking.booking_id.asc())
        .into(BookingCard)
    )
    if not cards:
        return []
    bk_ids = [c.booking_id for c in cards]
    async with self._pool.pipeline() as pipe:
        ch_f = pipe.add(
            pgd.select(Charge)
            .where(Charge.booking_id.in_any(bk_ids))
            .order_by(Charge.charge_id.asc())
        )
        pm_f = pipe.add(
            pgd.select(Payment)
            .where(Payment.booking_id.in_any(bk_ids))
            .order_by(Payment.payment_id.asc())
        )
    charges_by_bk: dict[int, list[Charge]] = {}
    for ch in ch_f.all():
        charges_by_bk.setdefault(ch.booking_id, []).append(ch)
    payments_by_bk: dict[int, list[Payment]] = {}
    for pm in pm_f.all():
        payments_by_bk.setdefault(pm.booking_id, []).append(pm)
    return [
        StayGraphCard(
            booking_id=c.booking_id,
            reference_code=c.reference_code,
            status_id=c.status_id,
            nights=c.nights,
            guest=c.guest,
            room_assignment=c.room_assignment,
            charges=charges_by_bk.get(c.booking_id, []),
            payments=payments_by_bk.get(c.booking_id, []),
        )
        for c in cards
    ]
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (asyncpg) · **5 RTTs** · **105.5M** instr · 11.47 ms · [`stay_sqldataclass.py`](../../bench/adapters/stay_sqldataclass.py)

```python title="bench/adapters/stay_sqldataclass.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    assert self._engine is not None
    tc, tp = SdcCharge.__table__, SdcPayment.__table__
    async with self._engine.connect() as conn:
        chain_rows = (await conn.execute(_stay_chain_stmt(region_codes))).mappings().all()
        if not chain_rows:
            return []
        bk_ids = [int(r["booking_id"]) for r in chain_rows]
        ch_map: dict[int, list[SdcCharge]] = {}
        for r in (
            await conn.execute(
                select(tc).where(tc.c.booking_id.in_(bk_ids)).order_by(tc.c.charge_id)
            )
        ).mappings():
            ch_map.setdefault(int(r["booking_id"]), []).append(SdcCharge(**dict(r)))
        pm_map: dict[int, list[SdcPayment]] = {}
        for r in (
            await conn.execute(
                select(tp).where(tp.c.booking_id.in_(bk_ids)).order_by(tp.c.payment_id)
            )
        ).mappings():
            pm_map.setdefault(int(r["booking_id"]), []).append(SdcPayment(**dict(r)))
    out: list[_StayNode] = []
    for r in chain_rows:
        bid = int(r["booking_id"])
        rg = SdcRegion(
            region_id=int(r["region_id"]),
            code=str(r["region_code"]),
            name=str(r["region_name"]),
        )
        dm = _DormNode(
            dormitory_id=int(r["dormitory_id"]),
            region_id=int(r["region_id"]),
            name=str(r["dorm_name"]),
            region=rg,
        )
        rm = _RoomNode(
            room_id=int(r["room_id"]),
            dormitory_id=int(r["dormitory_id"]),
            number=str(r["number"]),
            floor=int(r["floor"]),
            dormitory=dm,
        )
        asn = _AssignNode(
            room_assignment_id=int(r["room_assignment_id"]),
            booking_id=bid,
            room_id=int(r["room_id"]),
            assigned_label=str(r["assigned_label"]),
            room=rm,
        )
        out.append(
            _StayNode(
                booking_id=bid,
                guest_id=int(r["guest_id"]),
                reference_code=str(r["reference_code"]),
                status_id=int(r["status_id"]),
                nights=int(r["nights"]),
                guest=SdcGuest(
                    guest_id=int(r["guest_id"]),
                    first_name=str(r["first_name"]),
                    last_name=str(r["last_name"]),
                    loyalty_tier_id=int(r["loyalty_tier_id"]),
                ),
                room_assignment=asn,
                charges=ch_map.get(bid, []),
                payments=pm_map.get(bid, []),
            )
        )
    return out
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **14 RTTs** · **65.9M** instr · 9.25 ms · [`stay_oxyde.py`](../../bench/adapters/stay_oxyde.py)

```python title="bench/adapters/stay_oxyde.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    regions = await OxRegion.objects.filter(code__in=list(region_codes)).all()
    region_map = {int(r.region_id): r for r in regions if r.region_id is not None}
    if not region_map:
        return []
    dorms = await OxDormitory.objects.filter(region_id__in=list(region_map)).all()
    dorm_map: dict[int, OxDormitory] = {}
    for dorm in dorms:
        if dorm.dormitory_id is not None:
            dorm.region = region_map[int(dorm.region_id)]
            dorm_map[int(dorm.dormitory_id)] = dorm
    if not dorm_map:
        return []
    rooms = await OxRoom.objects.filter(dormitory_id__in=list(dorm_map)).all()
    room_map: dict[int, OxRoom] = {}
    for room in rooms:
        if room.room_id is not None:
            room.dormitory = dorm_map[int(room.dormitory_id)]
            room_map[int(room.room_id)] = room
    if not room_map:
        return []
    asns = await (
        OxRoomAssignment.objects.join("booking")
        .filter(
            room_id__in=list(room_map),
            booking__status_id=int(BookingStatus.CONFIRMED),
        )
        .order_by("booking_id")
        .all()
    )
    if not asns:
        return []
    bk_ids = [int(a.booking_id) for a in asns]
    guest_ids = list({int(a.booking.guest_id) for a in asns if a.booking is not None})
    guests = {
        int(g.guest_id): g
        for g in await OxGuest.objects.filter(guest_id__in=guest_ids).all()
        if g.guest_id is not None
    }
    ch_map: dict[int, list[OxCharge]] = {}
    for ch in await OxCharge.objects.filter(booking_id__in=bk_ids).all():
        ch_map.setdefault(int(ch.booking_id), []).append(ch)
    pm_map: dict[int, list[OxPayment]] = {}
    for pm in await OxPayment.objects.filter(booking_id__in=bk_ids).all():
        pm_map.setdefault(int(pm.booking_id), []).append(pm)
    out: list[_OxStay] = []
    for asn in asns:
        bk = asn.booking
        assert bk is not None
        asn.room = room_map[int(asn.room_id)]
        bid = int(asn.booking_id)
        out.append(
            _OxStay(
                reference_code=bk.reference_code,
                guest=guests[int(bk.guest_id)],
                room_assignment=asn,
                charges=ch_map.get(bid, []),
                payments=pm_map.get(bid, []),
            )
        )
    return out
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **3 RTTs** · **51.4M** instr · 6.38 ms · [`stay_iceaxe.py`](../../bench/adapters/stay_iceaxe.py)

```python title="bench/adapters/stay_iceaxe.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    assert self._conn is not None
    rows = await self._conn.exec(
        select((IxBooking, IxGuest, IxRoomAssignment, IxRoom, IxDormitory, IxRegion))
        .join(IxGuest, IxGuest.guest_id == IxBooking.guest_id)
        .join(IxRoomAssignment, IxRoomAssignment.booking_id == IxBooking.booking_id)
        .join(IxRoom, IxRoom.room_id == IxRoomAssignment.room_id)
        .join(IxDormitory, IxDormitory.dormitory_id == IxRoom.dormitory_id)
        .join(IxRegion, IxRegion.region_id == IxDormitory.region_id)
        .where(
            IxBooking.status_id == int(BookingStatus.CONFIRMED),
            IxRegion.code.in_(list(region_codes)),
        )
        .order_by(IxBooking.booking_id)
    )
    if not rows:
        return []
    bk_ids = [int(bk.booking_id or 0) for bk, *_ in rows]
    charges = await self._conn.exec(
        select(IxStayCharge)
        .where(IxStayCharge.booking_id.in_(bk_ids))
        .order_by(IxStayCharge.charge_id)
    )
    payments = await self._conn.exec(
        select(IxPayment).where(IxPayment.booking_id.in_(bk_ids)).order_by(IxPayment.payment_id)
    )
    ch_map: dict[int, list[IxStayCharge]] = {}
    for ch in charges:
        ch_map.setdefault(ch.booking_id, []).append(ch)
    pm_map: dict[int, list[IxPayment]] = {}
    for pm in payments:
        pm_map.setdefault(pm.booking_id, []).append(pm)

    out: list[_StayBookingView] = []
    for bk, guest, asn, room, dorm, region in rows:
        bid = int(bk.booking_id or 0)
        dorm_v = _StayDormView(
            dormitory_id=dorm.dormitory_id,
            region_id=dorm.region_id,
            name=dorm.name,
            region=region,
        )
        room_v = _StayRoomView(
            room_id=room.room_id,
            dormitory_id=room.dormitory_id,
            number=room.number,
            floor=room.floor,
            dormitory=dorm_v,
        )
        asn_v = _StayAssignmentView(
            room_assignment_id=asn.room_assignment_id,
            booking_id=asn.booking_id,
            room_id=asn.room_id,
            assigned_label=asn.assigned_label,
            room=room_v,
        )
        out.append(
            _StayBookingView(
                booking_id=bk.booking_id,
                guest_id=bk.guest_id,
                reference_code=bk.reference_code,
                status_id=bk.status_id,
                nights=bk.nights,
                guest=guest,
                room_assignment=asn_v,
                charges=ch_map.get(bid, []),
                payments=pm_map.get(bid, []),
            )
        )
    return out
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **5 RTTs** · **110.2M** instr · 14.35 ms · [`stay_sa.py`](../../bench/adapters/stay_sa.py)

```python title="bench/adapters/stay_sa.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    assert self._session_factory is not None
    stmt = (
        select(SaBooking)
        .join(SaBooking.room_assignment)
        .join(SaRoomAssignment.room)
        .join(SaRoom.dormitory)
        .join(SaDormitory.region)
        .where(
            SaBooking.status_id == int(BookingStatus.CONFIRMED),
            SaRegion.code.in_(region_codes),
        )
        .options(
            joinedload(SaBooking.guest),
            joinedload(SaBooking.room_assignment)
            .joinedload(SaRoomAssignment.room)
            .joinedload(SaRoom.dormitory)
            .joinedload(SaDormitory.region),
            selectinload(SaBooking.charges),
            selectinload(SaBooking.payments),
        )
        .order_by(SaBooking.booking_id)
    )
    async with self._session_factory() as s:
        return list((await s.scalars(stmt)).unique().all())
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **5 RTTs** · **128.0M** instr · 15.78 ms · [`stay_sqlmodel.py`](../../bench/adapters/stay_sqlmodel.py)

```python title="bench/adapters/stay_sqlmodel.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    assert self._session_factory is not None
    stmt = (
        select(SmBooking)
        .join(SmRoomAssignment)
        .join(SmRoom)
        .join(SmDormitory)
        .join(SmRegion)
        .where(
            SmBooking.status_id == int(BookingStatus.CONFIRMED),
            col(SmRegion.code).in_(region_codes),
        )
        .options(
            joinedload(SmBooking.guest),  # type: ignore[arg-type]
            joinedload(SmBooking.room_assignment)  # type: ignore[arg-type]
            .joinedload(SmRoomAssignment.room)  # type: ignore[arg-type]
            .joinedload(SmRoom.dormitory)  # type: ignore[arg-type]
            .joinedload(SmDormitory.region),  # type: ignore[arg-type]
            selectinload(SmBooking.charges),  # type: ignore[arg-type]
            selectinload(SmBooking.payments),  # type: ignore[arg-type]
        )
        .order_by(col(SmBooking.booking_id))
    )
    async with self._session_factory() as s:
        return list((await s.exec(stmt)).unique().all())
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **3 RTTs** · **120.3M** instr · 12.28 ms · [`stay_django.py`](../../bench/adapters/stay_django.py)

```python title="bench/adapters/stay_django.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    _, _, _, _, _, asn_m, ch_m, pm_m = build_django_stay_models()
    asns = list(
        asn_m.objects.filter(
            booking__status_id=int(BookingStatus.CONFIRMED),
            room__dormitory__region__code__in=region_codes,
        )
        .select_related(
            "booking",
            "booking__guest",
            "room",
            "room__dormitory",
            "room__dormitory__region",
        )
        .order_by("booking_id")
    )
    if not asns:
        return []
    bk_ids = [a.booking_id for a in asns]
    ch_map: dict[int, list[Any]] = {}
    for ch in ch_m.objects.filter(booking_id__in=bk_ids):
        ch_map.setdefault(ch.booking_id, []).append(ch)
    pm_map: dict[int, list[Any]] = {}
    for pm in pm_m.objects.filter(booking_id__in=bk_ids):
        pm_map.setdefault(pm.booking_id, []).append(pm)
    out = []
    for asn in asns:
        bk = asn.booking
        bk.room_assignment = asn
        bk.charges = ch_map.get(bk.booking_id, [])
        bk.payments = pm_map.get(bk.booking_id, [])
        out.append(bk)
    return out
```

</details>
<!-- /dorm:bench-code -->
