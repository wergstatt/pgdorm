# 12 · Check-In & Billing Workflow (`workflow_checkin`)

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
| **pgdorm** | **4.6M** (1.5M + 3.1M) | 2 | 0.30 ms | 2.17 ms |
| Django ORM | **15.0M** (7.0M + 8.0M) | 9 | 0.20 ms | 5.34 ms |
| SQLModel | **15.6M** (9.4M + 6.1M) | 9 | 0.26 ms | 5.67 ms |
| SQLAlchemy 2 | **17.9M** (9.0M + 8.8M) | 9 | 1.03 ms | 33.47 ms |
<!-- /dorm:bench -->

> [!IMPORTANT]
> **Under the hood: Why network-dominant workflows multiply pipelining wins**
>
> Flip the **Network Latency** switcher above from **Localhost (0 ms)** to **One-Zone (1 ms)** and **Remote (10 ms)**:
>
> - Every eliminated round-trip saves a full network turnaround *and* avoids holding row locks across idle TCP waits.
> - Pairing `tx.pipeline(commit=True)` with [`pg.prepare()`](../guide/prepared-queries.md) also eliminates per-call AST compilation across all 9 statements, cutting client CPU instructions by >3× on top of the 4.5×–5× RTT reduction.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code workflow_checkin -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.116.0` (pgdorm-wire (Rust)) · **2 RTTs** · **4.1M** instr · 2.58 ms · [`pgdorm_adapter.py`](../../bench/adapters/workflow_pgdorm.py)

```python title="bench/adapters/workflow_pgdorm.py"
_PREP_WF_GUEST = pg.prepare(pg.select(Guest).where(Guest.guest_id == pg.param("gid", int)))


_PREP_WF_ROOM = pg.prepare(
    pg.select(RoomAssignment)
    .join(Room)
    .columns(Room.floor, Room.number)
    .where(RoomAssignment.room_assignment_id == pg.param("aid", int))
)


_PREP_WF_PRIOR = pg.prepare(
    pg.select(Booking)
    .columns(Booking.booking_id)
    .where(Booking.guest_id == pg.param("gid", int))
    .limit(10)
)


_PREP_WF_BOOKING = pg.prepare(
    lambda gid, ref, nights: (
        pg.insert(Booking)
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


_PREP_WF_CHARGE = pg.prepare(
    lambda desc, amount: pg.insert(Charge).values(
        Charge(
            booking_id=pg.currval(Booking.booking_id),
            description=desc,
            amount=amount,
        )
    )
)


_PREP_WF_PAYMENT = pg.prepare(
    lambda amount: pg.insert(Payment).values(
        Payment(
            booking_id=pg.currval(Booking.booking_id),
            payment_method_id=int(PaymentMethod.CARD),
            amount=amount,
        )
    )
)


_PREP_WF_TIER = pg.prepare(
    pg.update(Guest)
    .set(loyalty_tier_id=pg.param("tier", int))
    .where(Guest.guest_id == pg.param("gid", int))
)


async def workflow_checkin(
    self, guest_id: int, assignment_id: int, ref_code: str, nights: int
) -> tuple[int, Decimal]:
    assert self._pool is not None
    async with self._pool.transaction() as tx:
        # Wave 1 (1 RTT): lazy BEGIN + 3 independent reads fused into one Sync.
        async with tx.pipeline() as read_pipe:
            h_guest = read_pipe.add(pg.select(Guest).where(Guest.guest_id == guest_id))
            h_room = read_pipe.add(
                pg.select(RoomAssignment)
                .join(Room)
                .columns(Room.floor, Room.number)
                .where(RoomAssignment.room_assignment_id == assignment_id)
            )
            h_prior = read_pipe.add(
                pg.select(Booking)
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
                pg.insert(Booking)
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
                    pg.insert(Charge).values(
                        Charge(
                            booking_id=pg.currval(Booking.booking_id),
                            description=desc,
                            amount=amount,
                        )
                    )
                )
            write_pipe.add(
                pg.insert(Payment).values(
                    Payment(
                        booking_id=pg.currval(Booking.booking_id),
                        payment_method_id=int(PaymentMethod.CARD),
                        amount=total_eur,
                    )
                )
            )
            write_pipe.add(
                pg.update(Guest).set(loyalty_tier_id=new_tier).where(Guest.guest_id == guest_id)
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

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **9 RTTs** · **9.0M** instr · 33.47 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/workflow_sa.py)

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

**SQLModel** `0.0.50` (asyncpg) · **9 RTTs** · **9.4M** instr · 5.67 ms · [`sqlmodel_adapter.py`](../../bench/adapters/workflow_sqlmodel.py)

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

**Django ORM** `6.1.3` (psycopg3) · **9 RTTs** · **7.0M** instr · 5.34 ms · [`django_adapter.py`](../../bench/adapters/workflow_django.py)

```python title="bench/adapters/workflow_django.py"
async def workflow_checkin(
    self, guest_id: int, assignment_id: int, ref_code: str, nights: int
) -> tuple[int, Decimal]:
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
| [← 7 · Multi-Tenant RLS](rls-tenant-query.md) | [13 · Escalation Chain →](workflow-escalation.md) |
<!-- /dorm:nav -->
