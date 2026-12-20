# 9 · Deep Multi-Join Stay Graph (`deep_join_graph`)

[← All benchmarks](index.md) · **Related field note:** [Field Note 3 · Nested Hydration & Graphs](../story/field_notes_nested_hydration.md)

Hydrate **200 active Elephant Dormitory stays** across **7 linked tables** without N+1 queries or Cartesian 1:N row multiplication:

- **4-hop N:1 ancestor chain + sibling N:1**: `Booking` → `Guest`, and `Booking` ← `RoomAssignment` → `Room` → `Dormitory` → `Region` (filtered by `status_id = CONFIRMED` and target region codes).
- **2 parallel 1:N branches**: `Charge` (5 per booking = 1,000 rows) and `Payment` (1 per booking = 200 rows).

`pgdorm` combines **explicit Nested `Select.into(BookingCard)`** (1 RTT, Rust-side positional slot hydration over a 5-table `JOIN ... USING` chain) with a **1-RTT pipelined `= ANY($1)` split fetch** for `Charge` and `Payment` (**2 RTTs total**, constant SQL shapes) — compared against SQLAlchemy 2 & SQLModel (`joinedload` + `selectinload`) and Django ORM (`select_related` + `filter(booking_id__in=...)`).

## Chart & metrics

![Deep 7-table stay graph CPU instructions and RTTs chart](../assets/art/diagrams/bench-deep-join-graph.svg)

<!-- dorm:bench deep_join_graph -->
| ORM | Instr (Client + PG) | Retained/stay | RTTs | SQL shapes | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **48.0M** (18.4M + 29.6M) | 0 B | 24 | 8 | 1.13 ms | 7.22 ms |
| **pgdorm** | **51.4M** (32.6M + 18.7M) | 2.6 KiB | 2 | 3 | 1.13 ms | 4.99 ms |
| SQLAlchemy 2 | **140.3M** (109.5M + 30.8M) | 17.2 KiB | 5 | 6 | 1.53 ms | 14.56 ms |
| Django ORM | **145.2M** (120.4M + 24.8M) | 6.8 KiB | 3 | 6 | 1.11 ms | 12.48 ms |
| SQLModel | **159.1M** (127.9M + 31.2M) | 19.4 KiB | 5 | 6 | 1.82 ms | 15.91 ms |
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

**pgdorm** `0.125.0` (pgdorm-wire (Rust)) · **2 RTTs** · **32.6M** instr · 4.99 ms · [`pgdorm_adapter.py`](../../bench/adapters/stay_pgdorm.py)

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

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **24 RTTs** · **18.4M** instr · 7.22 ms · [`scenarios/stay.rs`](../../bench/rust_seaorm/src/scenarios/stay.rs)

```rust title="bench/rust_seaorm/src/scenarios/stay.rs"
pub async fn load_deep_stay_graph(
    db: &DatabaseConnection,
    region_codes: &[String],
) -> Result<Vec<StayGraphRow>, String> {
    let bookings = booking::Entity::find()
        .join(JoinType::InnerJoin, booking::Relation::RoomAssignment.def())
        .join(JoinType::InnerJoin, room_assignment::Relation::Room.def())
        .join(JoinType::InnerJoin, room::Relation::Dormitory.def())
        .join(JoinType::InnerJoin, dormitory::Relation::Region.def())
        .filter(booking::Column::StatusId.eq(STATUS_CONFIRMED))
        .filter(region::Column::Code.is_in(region_codes.iter().cloned()))
        .order_by_asc(booking::Column::BookingId)
        .all(db)
        .await
        .map_err(|e| e.to_string())?;
    if bookings.is_empty() {
        return Ok(Vec::new());
    }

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
    let reg_ids: Vec<i64> = dorms.values().map(|d| d.region_id).collect();
    let regions: HashMap<i64, region::Model> = region::Entity::find()
        .filter(region::Column::RegionId.is_in(reg_ids))
        .all(db)
        .await
        .map_err(|e| e.to_string())?
        .into_iter()
        .map(|r| (r.region_id, r))
        .collect();
    let charges_by_bk = bookings.load_many(charge::Entity, db).await.map_err(|e| e.to_string())?;
    let payments_by_bk =
        bookings.load_many(payment::Entity, db).await.map_err(|e| e.to_string())?;

    let mut out = Vec::with_capacity(bookings.len());
    for ((((bk, g_opt), a_opt), chs), pms) in bookings
        .into_iter()
        .zip(guests)
        .zip(assignments)
        .zip(charges_by_bk)
        .zip(payments_by_bk)
    {
        let guest = g_opt.ok_or_else(|| format!("missing guest for booking {}", bk.booking_id))?;
        let asn = a_opt.ok_or_else(|| format!("missing assignment for booking {}", bk.booking_id))?;
        let room = rooms.get(&asn.room_id).cloned().ok_or_else(|| "missing room".to_string())?;
        let dorm =
            dorms.get(&room.dormitory_id).cloned().ok_or_else(|| "missing dorm".to_string())?;
        let region =
            regions.get(&dorm.region_id).cloned().ok_or_else(|| "missing region".to_string())?;
        out.push(StayGraphRow { booking: bk, guest, room, dorm, region, charges: chs, payments: pms });
    }
    Ok(out)
}
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **5 RTTs** · **109.5M** instr · 14.56 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/stay_sa.py)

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

**SQLModel** `0.0.50` (asyncpg) · **5 RTTs** · **127.9M** instr · 15.91 ms · [`sqlmodel_adapter.py`](../../bench/adapters/stay_sqlmodel.py)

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

**Django ORM** `6.1.3` (psycopg3) · **3 RTTs** · **120.4M** instr · 12.48 ms · [`django_adapter.py`](../../bench/adapters/stay_django.py)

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
