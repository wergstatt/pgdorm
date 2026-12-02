# 11 · Deep Multi-Join Stay Graph (`deep_join_graph`)

[← All benchmarks](index.md) · **Related field note:** [Field Note 3 · Nested Hydration & Graphs](../story/field_notes_nested_hydration.md)

Hydrate **200 active Elephant Dormitory stays** across **7 linked tables** without N+1 queries or Cartesian 1:N row multiplication:

- **4-hop N:1 ancestor chain + sibling N:1**: `StayBooking` → `StayGuest`, and `StayBooking` → `StayRoomAssignment` → `StayRoom` → `StayDormitory` → `StayRegion` (filtered by `status = 'active'` and target region codes).
- **2 parallel 1:N branches**: `StayCharge` (5 per booking = 1,000 rows) and `StayPayment` (1 per booking = 200 rows).

`pgdorm` combines `v0.7.0`'s **explicit Nested `Select.into(StayBookingCard)`** (1 RTT, Rust-side positional slot hydration over a 5-table `JOIN ... USING` chain) with a **1-RTT pipelined `= ANY($1)` split fetch** for `StayCharge` and `StayPayment` (**2 RTTs total**, constant SQL shapes) — compared against `SQLDataclass` (prefixed-label auto-JOIN + variable-length `IN (...)` 1:N loaders), SQLAlchemy 2 & SQLModel (`joinedload` + `selectinload`), Django & Tortoise (`select_related` + `prefetch_related`), Piccolo (`objects()` + `is_in()`), and Peewee (`join` + `prefetch`).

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
> - **No Cartesian M×N blowup**: Joining two parallel 1:N branches (`Charge` × `Payment`) into the root `SELECT` multiplies every parent row by `|Charges| × |Payments|` and forces deduplication in Python. Keeping the 4-hop N:1 ancestor chain in **RTT 1** (`Select.into(StayBookingCard)`) and pipelining both 1:N child tables in **RTT 2** (`StayCharge` + `StayPayment` under a single `Sync`) eliminates both row duplication and sequential round trips.
> - **Constant SQL shapes (`= ANY($1)`)**: Both child queries bind `bk_ids` as a single typed `BIGINT[]` parameter (`WHERE stay_booking_id = ANY($1)`). Whether a request returns 10 stays or 200 stays, PostgreSQL caches **3** prepared statements total. Peers that emit variable-length `IN ($1, ..., $N)` (`SQLDataclass`, SQLAlchemy, Django, Peewee) generate a new SQL shape for every distinct parent count.
> - **Explicit vs. implicit eager loading**: `SQLDataclass` delivers fast positional Pydantic dataclass hydration over SQLAlchemy Core, but is sync-only, relies on global `SQLDataclass.bind(engine)` state, auto-JOINs every declared `Relationship()` on `load_all()`, and emits variable-length `IN (...)` for 1:N collections. `pgdorm` keeps models pure and explicit: you declare the exact nested projection DTO at the query site with `.into(StayBookingCard)`.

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
        pg.select(StayBooking)
        .join(StayGuest)
        .join(StayRoomAssignment)
        .join(StayRoom)
        .join(StayDormitory)
        .join(StayRegion)
        .where((StayBooking.status == "active") & StayRegion.code.in_any(list(region_codes)))
        .order_by(StayBooking.stay_booking_id.asc())
        .into(StayBookingCard)
    )
    if not cards:
        return []
    bk_ids = [c.stay_booking_id for c in cards]
    async with self._pool.pipeline() as pipe:
        ch_f = pipe.add(
            pg.select(StayCharge)
            .where(StayCharge.stay_booking_id.in_any(bk_ids))
            .order_by(StayCharge.stay_charge_id.asc())
        )
        pm_f = pipe.add(
            pg.select(StayPayment)
            .where(StayPayment.stay_booking_id.in_any(bk_ids))
            .order_by(StayPayment.stay_payment_id.asc())
        )
    charges_by_bk: dict[int, list[StayCharge]] = {}
    for ch in ch_f.all():
        charges_by_bk.setdefault(ch.stay_booking_id, []).append(ch)
    payments_by_bk: dict[int, list[StayPayment]] = {}
    for pm in pm_f.all():
        payments_by_bk.setdefault(pm.stay_booking_id, []).append(pm)
    return [
        StayGraphCard(
            stay_booking_id=c.stay_booking_id,
            reference_code=c.reference_code,
            status=c.status,
            nights=c.nights,
            guest=c.guest,
            room_assignment=c.room_assignment,
            charges=charges_by_bk.get(c.stay_booking_id, []),
            payments=payments_by_bk.get(c.stay_booking_id, []),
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
        select(SaStayBooking)
        .join(SaStayBooking.room_assignment)
        .join(SaStayRoomAssignment.room)
        .join(SaStayRoom.dormitory)
        .join(SaStayDormitory.region)
        .where(SaStayBooking.status == "active", SaStayRegion.code.in_(region_codes))
        .options(
            joinedload(SaStayBooking.guest),
            joinedload(SaStayBooking.room_assignment)
            .joinedload(SaStayRoomAssignment.room)
            .joinedload(SaStayRoom.dormitory)
            .joinedload(SaStayDormitory.region),
            selectinload(SaStayBooking.charges),
            selectinload(SaStayBooking.payments),
        )
        .order_by(SaStayBooking.stay_booking_id)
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
        select(SmStayBooking)
        .join(SmStayRoomAssignment)
        .join(SmStayRoom)
        .join(SmStayDormitory)
        .join(SmStayRegion)
        .where(SmStayBooking.status == "active", col(SmStayRegion.code).in_(region_codes))
        .options(
            joinedload(SmStayBooking.guest),  # type: ignore[arg-type]
            joinedload(SmStayBooking.room_assignment)  # type: ignore[arg-type]
            .joinedload(SmStayRoomAssignment.room)  # type: ignore[arg-type]
            .joinedload(SmStayRoom.dormitory)  # type: ignore[arg-type]
            .joinedload(SmStayDormitory.region),  # type: ignore[arg-type]
            selectinload(SmStayBooking.charges),  # type: ignore[arg-type]
            selectinload(SmStayBooking.payments),  # type: ignore[arg-type]
        )
        .order_by(col(SmStayBooking.stay_booking_id))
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
    asn = SdStayRoomAssignment.__table__
    rm = SdStayRoom.__table__
    dm = SdStayDormitory.__table__
    rg = SdStayRegion.__table__
    subq = (
        select(bk.c.stay_booking_id)
        .join(asn, bk.c.stay_room_assignment_id == asn.c.stay_room_assignment_id)
        .join(rm, asn.c.stay_room_id == rm.c.stay_room_id)
        .join(dm, rm.c.stay_dormitory_id == dm.c.stay_dormitory_id)
        .join(rg, dm.c.stay_region_id == rg.c.stay_region_id)
        .where(bk.c.status == "active", rg.c.code.in_(region_codes))
    )
    with self._engine.connect() as conn:
        return SdStayBooking.load_all(
            conn,
            where=bk.c.stay_booking_id.in_(subq),
            order_by=bk.c.stay_booking_id,
        )
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **3 RTTs** · **144.3M** instr · 14.62 ms · [`django_adapter.py`](../../bench/adapters/stay_django.py)

```python title="bench/adapters/stay_django.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    _, _, _, _, _, bk_m, ch_m, pm_m = build_django_stay_models()
    return list(
        bk_m.objects.filter(
            status="active",
            room_assignment__room__dormitory__region__code__in=region_codes,
        )
        .select_related(
            "guest",
            "room_assignment",
            "room_assignment__room",
            "room_assignment__room__dormitory",
            "room_assignment__room__dormitory__region",
        )
        .prefetch_related(
            Prefetch("charge_rows", queryset=ch_m.objects.all(), to_attr="charges"),
            Prefetch("payment_rows", queryset=pm_m.objects.all(), to_attr="payments"),
        )
        .order_by("stay_booking_id")
    )
```

</details>

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **6 RTTs** · **142.6M** instr · 13.97 ms · [`tortoise_adapter.py`](../../bench/adapters/stay_tortoise.py)

```python title="bench/adapters/stay_tortoise.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    return await (
        TStayBooking.filter(
            status="active",
            room_assignment__room__dormitory__region__code__in=list(region_codes),
        )
        .select_related(
            "guest",
            "room_assignment__room__dormitory__region",
        )
        .prefetch_related("charges", "payments")
        .order_by("stay_booking_id")
    )
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **8 RTTs** · **211.5M** instr · 20.76 ms · [`piccolo_adapter.py`](../../bench/adapters/stay_piccolo.py)

```python title="bench/adapters/stay_piccolo.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    _, _, room_t, _, _, bk_t, ch_t, pm_t = self._stay_tables
    rooms = await room_t.objects(room_t.dormitory, room_t.dormitory.region).where(
        room_t.dormitory.region.code.is_in(list(region_codes))
    )
    room_map = {r.stay_room_id: r for r in rooms}
    if not room_map:
        return []
    bookings = (
        await bk_t.objects(bk_t.guest, bk_t.room_assignment)
        .where((bk_t.status == "active") & (bk_t.room_assignment.room.is_in(list(room_map))))
        .order_by(bk_t.stay_booking_id)
    )
    if not bookings:
        return []
    bk_ids = [b.stay_booking_id for b in bookings]
    charges = (
        await ch_t.objects().where(ch_t.booking.is_in(bk_ids)).order_by(ch_t.stay_charge_id)
    )
    payments = (
        await pm_t.objects().where(pm_t.booking.is_in(bk_ids)).order_by(pm_t.stay_payment_id)
    )
    ch_map: dict[int, list[Any]] = {}
    for ch in charges:
        ch_map.setdefault(ch.booking, []).append(ch)
    pm_map: dict[int, list[Any]] = {}
    for pm in payments:
        pm_map.setdefault(pm.booking, []).append(pm)
    for bk in bookings:
        bk.room_assignment.room = room_map[bk.room_assignment.room]
        bk.charges = ch_map.get(bk.stay_booking_id, [])
        bk.payments = pm_map.get(bk.stay_booking_id, [])
    return bookings
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **3 RTTs** · **118.6M** instr · 14.14 ms · [`peewee_adapter.py`](../../bench/adapters/stay_peewee.py)

```python title="bench/adapters/stay_peewee.py"
async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
    reg_m, dorm_m, room_m, asn_m, guest_m, bk_m, ch_m, pm_m = self._stay_models
    query = (
        bk_m.select(bk_m, guest_m, asn_m, room_m, dorm_m, reg_m)
        .join(guest_m)
        .switch(bk_m)
        .join(asn_m)
        .join(room_m)
        .join(dorm_m)
        .join(reg_m)
        .where((bk_m.status == "active") & (reg_m.code.in_(list(region_codes))))
        .order_by(bk_m.stay_booking_id)
    )
    return list(pw.prefetch(query, ch_m, pm_m))
```

</details>
<!-- /dorm:bench-code -->
