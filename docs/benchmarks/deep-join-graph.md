# 11 · Deep Multi-Join Stay Graph (`deep_join_graph`)

[← All benchmarks](index.md) · **Related field note:** [Field Note 3 · Nested Hydration & Graphs](../story/field_notes_nested_hydration.md)

Hydrate **200 active Elephant Dormitory stays** across **7 linked tables** without N+1 queries or Cartesian 1:N row multiplication:

- **4-hop N:1 ancestor chain + sibling N:1**: `Booking` → `Guest`, and `Booking` ← `RoomAssignment` → `Room` → `Dormitory` → `Region` (filtered by `status_id = CONFIRMED` and target region codes).
- **2 parallel 1:N branches**: `Charge` (5 per booking = 1,000 rows) and `Payment` (1 per booking = 200 rows).

`pgdorm` combines `v0.7.0`'s **explicit Nested `Select.into(BookingCard)`** (1 RTT, Rust-side positional slot hydration over a 5-table `JOIN ... USING` chain) with a **1-RTT pipelined `= ANY($1)` split fetch** for `Charge` and `Payment` (**2 RTTs total**, constant SQL shapes) — compared against `SQLDataclass` (prefixed-label auto-JOIN + variable-length `IN (...)` 1:N loaders), SQLAlchemy 2 & SQLModel (`joinedload` + `selectinload`), Django & Tortoise (`select_related` + `prefetch_related`), Piccolo (`objects()` + `is_in()`), and Peewee (`join` + `prefetch`).

## Chart & metrics

![Deep 7-table stay graph CPU instructions and RTTs chart](../assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **pgdorm** | **51.4M** (31.1M + 20.3M) | 2.7 KiB | 2 | 0 | 1.38 ms | 5.42 ms |
| SQLAlchemy 2 | **152.5M** (120.0M + 32.4M) | 17.1 KiB | 5 | 0 | 2.25 ms | 16.25 ms |
| Peewee | **156.8M** (118.6M + 38.2M) | 9.8 KiB | 3 | 6 | 2.34 ms | 14.14 ms |
| SQLDataclass | **164.3M** (117.4M + 46.9M) | 2.6 KiB | 8 | 12 | 1.29 ms | 16.69 ms |
| Django ORM | **169.6M** (144.3M + 25.3M) | 7.8 KiB | 3 | 6 | 1.37 ms | 14.62 ms |
| Tortoise ORM | **170.5M** (142.6M + 27.9M) | 5.9 KiB | 6 | 0 | 1.61 ms | 13.97 ms |
| SQLModel | **170.9M** (138.2M + 32.7M) | 19.4 KiB | 5 | 0 | 1.81 ms | 18.40 ms |
| Piccolo ORM | **235.7M** (211.5M + 24.2M) | 4.1 KiB | 8 | 0 | 1.31 ms | 20.76 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why 2 RTTs + Nested `.into()` beats both Cartesian JOINs and 5–8 RTT eager loaders**
>
> - **No Cartesian M×N blowup**: Joining two parallel 1:N branches (`Charge` × `Payment`) into the root `SELECT` multiplies every parent row by `|Charges| × |Payments|` and forces deduplication in Python. Keeping the 4-hop N:1 ancestor chain in **RTT 1** (`Select.into(BookingCard)`) and pipelining both 1:N child tables in **RTT 2** (`Charge` + `Payment` under a single `Sync`) eliminates both row duplication and sequential round trips.
> - **Constant SQL shapes (`= ANY($1)`)**: Both child queries bind `bk_ids` as a single typed `BIGINT[]` parameter (`WHERE booking_id = ANY($1)`). Whether a request returns 10 stays or 200 stays, PostgreSQL caches **3** prepared statements total. Peers that emit variable-length `IN ($1, ..., $N)` (`SQLDataclass`, SQLAlchemy, Django, Peewee) generate a new SQL shape for every distinct parent count.
> - **Explicit vs. implicit eager loading**: `SQLDataclass` delivers fast positional Pydantic dataclass hydration over SQLAlchemy Core, but is sync-only, relies on global `SQLDataclass.bind(engine)` state, auto-JOINs every declared `Relationship()` on `load_all()`, and emits variable-length `IN (...)` for 1:N collections. `pgdorm` keeps models pure and explicit: you declare the exact nested projection DTO at the query site with `.into(BookingCard)`.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code deep_join_graph -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.10.0` (pgdorm-wire (Rust)) · **2 RTTs** · **31.1M** instr · 5.42 ms · [`pgdorm_adapter.py`](../../bench/adapters/stay_pgdorm.py)

```python title="bench/adapters/stay_pgdorm.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    assert self._pool is not None
    cards = await self._pool.all(
        pg.select(Booking)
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
            pg.select(Charge)
            .where(Charge.booking_id.in_any(bk_ids))
            .order_by(Charge.charge_id.asc())
        )
        pm_f = pipe.add(
            pg.select(Payment)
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

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **5 RTTs** · **120.0M** instr · 16.25 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/stay_sa.py)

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

**SQLModel** `0.0.50` (asyncpg) · **5 RTTs** · **138.2M** instr · 18.40 ms · [`sqlmodel_adapter.py`](../../bench/adapters/stay_sqlmodel.py)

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

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (psycopg3 (sync)) · **8 RTTs** · **117.4M** instr · 16.69 ms · [`sqldataclass_adapter.py`](../../bench/adapters/stay_sqldataclass.py)

```python title="bench/adapters/stay_sqldataclass.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    assert self._engine is not None
    bk = SdStayBooking.__table__
    asn = SdRoomAssignment.__table__
    rm = SdRoom.__table__
    dm = SdDormitory.__table__
    rg = SdRegion.__table__
    subq = (
        select(bk.c.booking_id)
        .join(asn, asn.c.booking_id == bk.c.booking_id)
        .join(rm, asn.c.room_id == rm.c.room_id)
        .join(dm, rm.c.dormitory_id == dm.c.dormitory_id)
        .join(rg, dm.c.region_id == rg.c.region_id)
        .where(
            bk.c.status_id == int(BookingStatus.CONFIRMED),
            rg.c.code.in_(region_codes),
        )
    )
    with self._engine.connect() as conn:
        bookings = SdStayBooking.load_all(
            conn,
            where=bk.c.booking_id.in_(subq),
            order_by=bk.c.booking_id,
        )
        asns = SdRoomAssignment.load_all(
            conn,
            where=asn.c.booking_id.in_(subq),
            order_by=asn.c.booking_id,
        )
    asn_by_bk = {a.booking_id: a for a in asns}
    return [
        _SdStayCard(
            reference_code=b.reference_code,
            guest=b.guest,
            room_assignment=asn_by_bk[b.booking_id],
            charges=b.charges,
            payments=b.payments,
        )
        for b in bookings
    ]
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **3 RTTs** · **144.3M** instr · 14.62 ms · [`django_adapter.py`](../../bench/adapters/stay_django.py)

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

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **6 RTTs** · **142.6M** instr · 13.97 ms · [`tortoise_adapter.py`](../../bench/adapters/stay_tortoise.py)

```python title="bench/adapters/stay_tortoise.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    return await (
        TBooking.filter(
            status_id=int(BookingStatus.CONFIRMED),
            room_assignment__room__dormitory__region__code__in=list(region_codes),
        )
        .select_related(
            "guest",
            "room_assignment__room__dormitory__region",
        )
        .prefetch_related("charges", "payments")
        .order_by("booking_id")
    )
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **8 RTTs** · **211.5M** instr · 20.76 ms · [`piccolo_adapter.py`](../../bench/adapters/stay_piccolo.py)

```python title="bench/adapters/stay_piccolo.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    _, _, room_t, _, _, asn_t, ch_t, pm_t = self._stay_tables
    rooms = await room_t.objects(room_t.dormitory, room_t.dormitory.region).where(
        room_t.dormitory.region.code.is_in(list(region_codes))
    )
    room_map = {r.room_id: r for r in rooms}
    if not room_map:
        return []
    asns = (
        await asn_t.objects(asn_t.booking, asn_t.booking.guest)
        .where(
            (asn_t.booking.status_id == int(BookingStatus.CONFIRMED))
            & (asn_t.room.is_in(list(room_map)))
        )
        .order_by(asn_t.booking.booking_id)
    )
    if not asns:
        return []
    bookings = [a.booking for a in asns]
    bk_ids = [b.booking_id for b in bookings]
    charges = await ch_t.objects().where(ch_t.booking.is_in(bk_ids)).order_by(ch_t.charge_id)
    payments = await pm_t.objects().where(pm_t.booking.is_in(bk_ids)).order_by(pm_t.payment_id)
    ch_map: dict[int, list[Any]] = {}
    for ch in charges:
        ch_map.setdefault(ch.booking, []).append(ch)
    pm_map: dict[int, list[Any]] = {}
    for pm in payments:
        pm_map.setdefault(pm.booking, []).append(pm)
    for asn in asns:
        asn.room = room_map[asn.room]
        bk = asn.booking
        bk.room_assignment = asn
        bk.charges = ch_map.get(bk.booking_id, [])
        bk.payments = pm_map.get(bk.booking_id, [])
    return bookings
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **3 RTTs** · **118.6M** instr · 14.14 ms · [`peewee_adapter.py`](../../bench/adapters/stay_peewee.py)

```python title="bench/adapters/stay_peewee.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    reg_m, dorm_m, room_m, guest_m, bk_m, asn_m, ch_m, pm_m = self._stay_models
    query = (
        bk_m.select(bk_m, guest_m, asn_m, room_m, dorm_m, reg_m)
        .join(guest_m)
        .switch(bk_m)
        .join(asn_m, attr="room_assignment")
        .join(room_m)
        .join(dorm_m)
        .join(reg_m)
        .where(
            (bk_m.status_id == int(BookingStatus.CONFIRMED))
            & (reg_m.code.in_(list(region_codes)))
        )
        .order_by(bk_m.booking_id)
    )
    return list(pw.prefetch(query, ch_m, pm_m))
```

</details>
<!-- /dorm:bench-code -->
