# 16 · Check-In & Billing Workflow (`workflow_checkin`)

[← All benchmarks](index.md) · **Related chapter:** [Chapter 10 · Harbour Wi-Fi](../story/10_pipelining_prepared_stream.md)

A real-world, **network-dominant** check-in workflow inside a single PostgreSQL transaction:

1. **Wave 1 — 3 independent reads** (guest profile, assigned room + floor, and the guest's prior stay count).
2. **Python business rules** (compute floor-adjusted nightly rate, loyalty-tier discount, city tax, repeat-guest service fee, and loyalty tier promotion).
3. **Wave 2 — 6 writes + `COMMIT`** (insert `booking`, 3 itemized `charge` rows, 1 `payment`, update `guest.loyalty_tier_id`, and commit).

Because Wave 2 genuinely depends on Python business logic computed from Wave 1, **2 network round-trips** is the physical lower bound. Conventional ORMs execute each statement sequentially (`BEGIN`, 3 `SELECT`s, `INSERT booking`, `INSERT charges`, `INSERT payment`, `UPDATE guest`, `COMMIT`), burning **9–10 RTTs** per request — nearly **100 ms of pure wire waiting** at 10 ms/RTT. `pgdorm` fuses Wave 1 (`BEGIN` + 3 reads) into **RTT 1** and Wave 2 (`INSERT booking` + 3× `currval()` charges + payment + `UPDATE guest` + `COMMIT`) into **RTT 2**.

## Chart & metrics

![Check-In & Billing Workflow benchmark chart](../assets/art/diagrams/bench-workflow-checkin.svg)

<!-- dorm:bench workflow_checkin -->
| ORM | Instr (Client + PG) | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: |
| SeaORM (Rust) | **8.9M** (1.3M + 7.6M) | 11 | 0.25 ms | 3.72 ms |
| Iceaxe | **11.8M** (4.8M + 7.0M) | 9 | 0.27 ms | 5.18 ms |
| Oxyde | **13.1M** (5.3M + 7.8M) | 12 | 0.26 ms | 5.90 ms |
| **pgdorm** | **13.9M** (10.0M + 3.9M) | 2 | 0.64 ms | 4.46 ms |
| Django ORM | **14.8M** (7.0M + 7.8M) | 9 | 0.18 ms | 5.86 ms |
| SQLAlchemy 2 | **16.0M** (8.7M + 7.2M) | 9 | 0.29 ms | 6.93 ms |
| SQLModel | **17.1M** (9.5M + 7.6M) | 9 | 0.30 ms | 6.90 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why network-dominant workflows multiply pipelining wins**
>
> Flip the **Network Latency** switcher above from **Localhost (0 ms)** to **One-Zone (1 ms)** and **Remote (10 ms)**:
>
> - Every eliminated round-trip saves a full network turnaround *and* avoids holding row locks across idle TCP waits.
> - Pairing `tx.pipeline(commit=True)` with [`pgd.prepare()`](../guide/prepared-queries.md) eliminates per-call AST compilation across all 9 statements on top of the **4.5×–6× RTT reduction** (`2` RTTs vs `9–12` RTTs across peers), beating every contender including compiled Rust `SeaORM` even on `0 ms` localhost (`3.17 ms` ad-hoc vs `3.72 ms` `SeaORM` and `5.18–6.93 ms` Python peers).

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code workflow_checkin -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.132.0` (psycopg[binary] (libpq)) · **2 RTTs** · **10.2M** instr · 3.17 ms · [`workflow_pgdorm.py`](../../bench/adapters/workflow_pgdorm.py)

```python title="bench/adapters/workflow_pgdorm.py"
_PREP_WF_GUEST = pgd.prepare(pgd.select(Guest).where(Guest.guest_id == pgd.param("gid", int)))


_PREP_WF_ROOM = pgd.prepare(
    pgd.select(RoomAssignment)
    .join(Room)
    .columns(Room.floor, Room.number)
    .where(RoomAssignment.room_assignment_id == pgd.param("aid", int))
)


_PREP_WF_PRIOR = pgd.prepare(
    pgd.select(Booking)
    .columns(Booking.booking_id)
    .where(Booking.guest_id == pgd.param("gid", int))
    .limit(10)
)


_PREP_WF_BOOKING = pgd.prepare(
    lambda gid, ref, nights: (
        pgd.insert(Booking)
        .values(
            Booking(
                guest_id=gid,
                reference_code=ref,
                status_id=int(BookingStatus.CHECKED_IN),
                nights=nights,
            )
        )
        .returning(Booking.booking_id)
    )
)


_PREP_WF_CHARGE = pgd.prepare(
    lambda desc, amount: pgd.insert(Charge).values(
        Charge(
            booking_id=pgd.currval(Booking.booking_id),
            description=desc,
            amount=amount,
        )
    )
)


_PREP_WF_PAYMENT = pgd.prepare(
    lambda amount: pgd.insert(Payment).values(
        Payment(
            booking_id=pgd.currval(Booking.booking_id),
            payment_method_id=int(PaymentMethod.CARD),
            amount=amount,
        )
    )
)


_PREP_WF_TIER = pgd.prepare(
    pgd.update(Guest)
    .set(loyalty_tier_id=pgd.param("tier", int))
    .where(Guest.guest_id == pgd.param("gid", int))
)


async def workflow_checkin(
    self, guest_id: int, assignment_id: int, ref_code: str, nights: int
) -> tuple[int, Decimal]:
    assert self._pool is not None
    async with self._pool.transaction() as tx:
        # Wave 1 (1 RTT): lazy BEGIN + 3 independent reads fused into one Sync.
        async with tx.pipeline() as read_pipe:
            h_guest = read_pipe.add(pgd.select(Guest).where(Guest.guest_id == guest_id))
            h_room = read_pipe.add(
                pgd.select(RoomAssignment)
                .join(Room)
                .columns(Room.floor, Room.number)
                .where(RoomAssignment.room_assignment_id == assignment_id)
            )
            h_prior = read_pipe.add(
                pgd.select(Booking)
                .columns(Booking.booking_id)
                .where(Booking.guest_id == guest_id)
                .limit(10)
            )
        guest = h_guest.one()
        floor, room_number = h_room.one()
        charges, total_eur, new_tier = compute_checkin_billing(
            floor=floor,
            room_number=room_number,
            loyalty_tier_id=guest.loyalty_tier_id,
            prior_count=len(h_prior.all()),
            nights=nights,
        )

        # Wave 2 (1 RTT): INSERT booking + 3 charges + payment + UPDATE guest + COMMIT.
        async with tx.pipeline(commit=True) as write_pipe:
            h_bk = write_pipe.add(
                pgd.insert(Booking)
                .values(
                    Booking(
                        guest_id=guest_id,
                        reference_code=ref_code,
                        status_id=int(BookingStatus.CHECKED_IN),
                        nights=nights,
                    )
                )
                .returning(Booking.booking_id)
            )
            for desc, amount in charges:
                write_pipe.add(
                    pgd.insert(Charge).values(
                        Charge(
                            booking_id=pgd.currval(Booking.booking_id),
                            description=desc,
                            amount=amount,
                        )
                    )
                )
            write_pipe.add(
                pgd.insert(Payment).values(
                    Payment(
                        booking_id=pgd.currval(Booking.booking_id),
                        payment_method_id=int(PaymentMethod.CARD),
                        amount=total_eur,
                    )
                )
            )
            write_pipe.add(
                pgd.update(Guest)
                .set(loyalty_tier_id=new_tier)
                .where(Guest.guest_id == guest_id)
            )
    return h_bk.one()[0], total_eur


async def workflow_checkin_prepared(
    self, guest_id: int, assignment_id: int, ref_code: str, nights: int
) -> tuple[int, Decimal]:
    assert self._pool is not None
    async with self._pool.transaction() as tx:
        async with tx.pipeline() as read_pipe:
            h_guest = read_pipe.add(_PREP_WF_GUEST.bind(gid=guest_id))
            h_room = read_pipe.add(_PREP_WF_ROOM.bind(aid=assignment_id))
            h_prior = read_pipe.add(_PREP_WF_PRIOR.bind(gid=guest_id))
        guest = h_guest.one()
        floor, room_number = h_room.one()
        charges, total_eur, new_tier = compute_checkin_billing(
            floor=floor,
            room_number=room_number,
            loyalty_tier_id=guest.loyalty_tier_id,
            prior_count=len(h_prior.all()),
            nights=nights,
        )
        async with tx.pipeline(commit=True) as write_pipe:
            h_bk = write_pipe.add(
                _PREP_WF_BOOKING.bind(gid=guest_id, ref=ref_code, nights=nights)
            )
            for desc, amount in charges:
                write_pipe.add(_PREP_WF_CHARGE.bind(desc=desc, amount=amount))
            write_pipe.add(_PREP_WF_PAYMENT.bind(amount=total_eur))
            write_pipe.add(_PREP_WF_TIER.bind(tier=new_tier, gid=guest_id))
    return h_bk.one()[0], total_eur
```

</details>

<details class="contender" data-label="SeaORM (Rust)" markdown="1">
<summary>SeaORM (Rust)</summary>

**SeaORM (Rust)** `1.1.20` (sqlx-postgres) · **11 RTTs** · **1.3M** instr · 3.72 ms · [`scenarios/workflow.rs`](../../bench/rust_seaorm/src/scenarios/workflow.rs)

```rust title="bench/rust_seaorm/src/scenarios/workflow.rs"
pub async fn workflow_checkin(
    db: &DatabaseConnection,
    guest_id: i64,
    assignment_id: i64,
    ref_code: &str,
    nights: i32,
) -> Result<(i64, Decimal), String> {
    let txn = db.begin().await.map_err(|e| e.to_string())?;
    let g = guest::Entity::find_by_id(guest_id)
        .one(&txn)
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| format!("guest {guest_id} not found"))?;
    let (floor, room_number): (i32, String) = room::Entity::find()
        .select_only()
        .column(room::Column::Floor)
        .column(room::Column::Number)
        .join(JoinType::InnerJoin, room::Relation::Assignments.def())
        .filter(room_assignment::Column::RoomAssignmentId.eq(assignment_id))
        .into_tuple()
        .one(&txn)
        .await
        .map_err(|e| e.to_string())?
        .ok_or_else(|| format!("assignment {assignment_id} not found"))?;
    let prior_ids: Vec<i64> = booking::Entity::find()
        .select_only()
        .column(booking::Column::BookingId)
        .filter(booking::Column::GuestId.eq(guest_id))
        .limit(10)
        .into_tuple()
        .all(&txn)
        .await
        .map_err(|e| e.to_string())?;
    let (charges, total_eur, new_tier) =
        compute_checkin_billing(floor, &room_number, g.loyalty_tier_id, prior_ids.len(), nights);

    let created = booking::Entity::insert(booking::ActiveModel {
        guest_id: Set(guest_id),
        reference_code: Set(ref_code.to_string()),
        status_id: Set(STATUS_CHECKED_IN),
        nights: Set(nights),
        ..Default::default()
    })
    .exec_with_returning(&txn)
    .await
    .map_err(|e| e.to_string())?;
    let charge_models: Vec<charge::ActiveModel> = charges
        .into_iter()
        .map(|(desc, amount)| charge::ActiveModel {
            booking_id: Set(created.booking_id),
            description: Set(desc),
            amount: Set(amount),
            ..Default::default()
        })
        .collect();
    charge::Entity::insert_many(charge_models)
        .exec(&txn)
        .await
        .map_err(|e| e.to_string())?;
    payment::Entity::insert(payment::ActiveModel {
        booking_id: Set(created.booking_id),
        payment_method_id: Set(PAYMENT_CARD),
        amount: Set(total_eur),
        ..Default::default()
    })
    .exec(&txn)
    .await
    .map_err(|e| e.to_string())?;
    guest::Entity::update_many()
        .col_expr(guest::Column::LoyaltyTierId, sea_orm::sea_query::Expr::value(new_tier))
        .filter(guest::Column::GuestId.eq(guest_id))
        .exec(&txn)
        .await
        .map_err(|e| e.to_string())?;
    txn.commit().await.map_err(|e| e.to_string())?;
    Ok((created.booking_id, total_eur))
}
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **12 RTTs** · **5.3M** instr · 5.90 ms · [`workflow_oxyde.py`](../../bench/adapters/workflow_oxyde.py)

```python title="bench/adapters/workflow_oxyde.py"
async def workflow_checkin(
    self, guest_id: int, assignment_id: int, ref_code: str, nights: int
) -> tuple[int, Decimal]:
    async with atomic():
        guest = await OxGuest.objects.get(guest_id=guest_id)
        asn = await (
            OxRoomAssignment.objects.join("room").filter(room_assignment_id=assignment_id).get()
        )
        assert asn.room is not None
        prior_ids = await (
            OxBooking.objects.filter(guest_id=guest_id)
            .limit(10)
            .values_list("booking_id", flat=True)
            .all()
        )
        charges, total_eur, new_tier = compute_checkin_billing(
            floor=int(asn.room.floor),
            room_number=str(asn.room.number),
            loyalty_tier_id=int(guest.loyalty_tier_id),
            prior_count=len(prior_ids),
            nights=nights,
        )
        bk = await OxBooking.objects.create(
            guest_id=guest_id,
            reference_code=ref_code,
            status_id=int(BookingStatus.CHECKED_IN),
            nights=nights,
        )
        assert bk.booking_id is not None
        await OxCharge.objects.bulk_create(
            [
                {"booking_id": bk.booking_id, "description": desc, "amount": amount}
                for desc, amount in charges
            ]
        )
        await OxPayment.objects.create(
            booking_id=bk.booking_id,
            payment_method_id=int(PaymentMethod.CARD),
            amount=total_eur,
        )
        await OxGuest.objects.filter(guest_id=guest_id).update(loyalty_tier_id=new_tier)
        return int(bk.booking_id), total_eur
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **9 RTTs** · **4.8M** instr · 5.18 ms · [`workflow_iceaxe.py`](../../bench/adapters/workflow_iceaxe.py)

```python title="bench/adapters/workflow_iceaxe.py"
async def workflow_checkin(
    self, guest_id: int, assignment_id: int, ref_code: str, nights: int
) -> tuple[int, Decimal]:
    assert self._conn is not None
    async with self._conn.transaction():
        guest = await self._conn.get(IxGuest, guest_id)
        assert guest is not None
        room_rows = await self._conn.exec(
            select((IxRoom.floor, IxRoom.number))
            .join(IxRoomAssignment, IxRoomAssignment.room_id == IxRoom.room_id)
            .where(IxRoomAssignment.room_assignment_id == assignment_id)
        )
        floor, room_number = room_rows[0]
        prior_ids = await self._conn.exec(
            select(IxBooking.booking_id).where(IxBooking.guest_id == guest_id).limit(10)
        )
        charges, total_eur, new_tier = compute_checkin_billing(
            floor=int(floor),
            room_number=str(room_number),
            loyalty_tier_id=guest.loyalty_tier_id,
            prior_count=len(prior_ids),
            nights=nights,
        )
        bk = IxBooking(
            guest_id=guest_id,
            reference_code=ref_code,
            status_id=int(BookingStatus.CHECKED_IN),
            nights=nights,
        )
        await self._conn.insert([bk])
        assert bk.booking_id is not None
        await self._conn.insert(
            [
                IxStayCharge(booking_id=bk.booking_id, description=desc, amount=amount)
                for desc, amount in charges
            ]
        )
        await self._conn.insert(
            [
                IxPayment(
                    booking_id=bk.booking_id,
                    payment_method_id=int(PaymentMethod.CARD),
                    amount=total_eur,
                )
            ]
        )
        await self._conn.exec(
            update(IxGuest)
            .set(IxGuest.loyalty_tier_id, new_tier)
            .where(IxGuest.guest_id == guest_id)
        )
        return int(bk.booking_id), total_eur
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **9 RTTs** · **8.7M** instr · 6.93 ms · [`workflow_sa.py`](../../bench/adapters/workflow_sa.py)

```python title="bench/adapters/workflow_sa.py"
async def workflow_checkin(
    self, guest_id: int, assignment_id: int, ref_code: str, nights: int
) -> tuple[int, Decimal]:
    assert self._session_factory is not None
    async with self._session_factory() as s, s.begin():
        guest = await s.get(SaGuest, guest_id)
        assert guest is not None
        room_row = (
            await s.execute(
                select(SaRoom.floor, SaRoom.number)
                .join(SaRoomAssignment, SaRoomAssignment.room_id == SaRoom.room_id)
                .where(SaRoomAssignment.room_assignment_id == assignment_id)
            )
        ).one()
        prior_ids = (
            await s.scalars(
                select(SaBooking.booking_id).where(SaBooking.guest_id == guest_id).limit(10)
            )
        ).all()
        charges, total_eur, new_tier = compute_checkin_billing(
            floor=int(room_row[0]),
            room_number=str(room_row[1]),
            loyalty_tier_id=guest.loyalty_tier_id,
            prior_count=len(prior_ids),
            nights=nights,
        )
        bk = SaBooking(
            guest_id=guest_id,
            reference_code=ref_code,
            status_id=int(BookingStatus.CHECKED_IN),
            nights=nights,
        )
        s.add(bk)
        await s.flush()
        for desc, amount in charges:
            s.add(SaCharge(booking_id=bk.booking_id, description=desc, amount=amount))
        s.add(
            SaPayment(
                booking_id=bk.booking_id,
                payment_method_id=int(PaymentMethod.CARD),
                amount=total_eur,
            )
        )
        await s.execute(
            update(SaGuest).where(SaGuest.guest_id == guest_id).values(loyalty_tier_id=new_tier)
        )
        return int(bk.booking_id), total_eur
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **9 RTTs** · **9.5M** instr · 6.90 ms · [`workflow_sqlmodel.py`](../../bench/adapters/workflow_sqlmodel.py)

```python title="bench/adapters/workflow_sqlmodel.py"
async def workflow_checkin(
    self, guest_id: int, assignment_id: int, ref_code: str, nights: int
) -> tuple[int, Decimal]:
    assert self._session_factory is not None
    async with self._session_factory() as s, s.begin():
        guest = await s.get(SmGuest, guest_id)
        assert guest is not None
        room_row = (
            await s.execute(
                select(col(SmRoom.floor), col(SmRoom.number))
                .join(SmRoomAssignment, col(SmRoomAssignment.room_id) == col(SmRoom.room_id))
                .where(col(SmRoomAssignment.room_assignment_id) == assignment_id)
            )
        ).one()
        prior_ids = (
            await s.scalars(
                select(col(SmBooking.booking_id))
                .where(col(SmBooking.guest_id) == guest_id)
                .limit(10)
            )
        ).all()
        charges, total_eur, new_tier = compute_checkin_billing(
            floor=int(room_row[0]),
            room_number=str(room_row[1]),
            loyalty_tier_id=guest.loyalty_tier_id,
            prior_count=len(prior_ids),
            nights=nights,
        )
        bk = SmBooking(
            guest_id=guest_id,
            reference_code=ref_code,
            status_id=int(BookingStatus.CHECKED_IN),
            nights=nights,
        )
        s.add(bk)
        await s.flush()
        assert bk.booking_id is not None
        for desc, amount in charges:
            s.add(SmCharge(booking_id=bk.booking_id, description=desc, amount=amount))
        s.add(
            SmPayment(
                booking_id=bk.booking_id,
                payment_method_id=int(PaymentMethod.CARD),
                amount=total_eur,
            )
        )
        await s.execute(
            update(SmGuest)
            .where(col(SmGuest.guest_id) == guest_id)
            .values(loyalty_tier_id=new_tier)
        )
        return int(bk.booking_id), total_eur
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **9 RTTs** · **7.0M** instr · 5.86 ms · [`workflow_django.py`](../../bench/adapters/workflow_django.py)

```python title="bench/adapters/workflow_django.py"
async def workflow_checkin(
    self, guest_id: int, assignment_id: int, ref_code: str, nights: int
) -> tuple[int, Decimal]:
    from bench.adapters.stay_django import build_django_stay_models

    _, _, _, guest_m, bk_m, asn_m, ch_m, pm_m = build_django_stay_models()
    with transaction.atomic():
        guest = guest_m.objects.get(pk=guest_id)
        asn = asn_m.objects.select_related("room").get(pk=assignment_id)
        prior_ids = list(
            bk_m.objects.filter(guest_id=guest_id).values_list("booking_id", flat=True)[:10]
        )
        charges, total_eur, new_tier = compute_checkin_billing(
            floor=asn.room.floor,
            room_number=asn.room.number,
            loyalty_tier_id=guest.loyalty_tier_id,
            prior_count=len(prior_ids),
            nights=nights,
        )
        bk = bk_m.objects.create(
            guest_id=guest_id,
            reference_code=ref_code,
            status_id=int(BookingStatus.CHECKED_IN),
            nights=nights,
        )
        ch_m.objects.bulk_create(
            [ch_m(booking=bk, description=desc, amount=amt) for desc, amt in charges]
        )
        pm_m.objects.create(
            booking=bk, payment_method_id=int(PaymentMethod.CARD), amount=total_eur
        )
        guest_m.objects.filter(pk=guest_id).update(loyalty_tier_id=new_tier)
        return int(bk.booking_id), total_eur
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 15 · Job Queue Claim](work-queue-claim.md) | [17 · Escalation Chain →](workflow-escalation.md) |
<!-- /dorm:nav -->
