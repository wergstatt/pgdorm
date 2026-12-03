# 14 · Check-In & Billing Workflow (`workflow_checkin`)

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
| **pgdorm (`pg.prepare()`)** | **4.9M** (1.5M + 3.4M) | 2 | 0.43 ms | 2.79 ms |
| **pgdorm (ad-hoc)** | **8.6M** (5.2M + 3.4M) | 2 | 0.32 ms | 3.07 ms |
| Tortoise ORM | **12.8M** (6.3M + 6.6M) | 10 | 0.34 ms | 5.69 ms |
| SQLDataclass | **12.9M** (5.1M + 7.7M) | 9 | 0.33 ms | 6.11 ms |
| Peewee | **14.2M** (6.1M + 8.1M) | 9 | 0.31 ms | 5.70 ms |
| SQLAlchemy 2 | **15.1M** (8.5M + 6.6M) | 9 | 0.33 ms | 6.83 ms |
| Django ORM | **15.6M** (7.2M + 8.3M) | 9 | 0.28 ms | 7.04 ms |
| SQLModel | **17.1M** (9.5M + 7.6M) | 9 | 0.34 ms | 6.77 ms |
| Piccolo ORM | **18.3M** (10.1M + 8.1M) | 10 | 0.34 ms | 6.71 ms |
<!-- /dorm:bench -->

> [!TIP]
> **🦀 Ferris' basement: Why network-dominant workflows multiply pipelining wins**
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

**pgdorm** `0.13.0` (pgdorm-wire (Rust)) · **2 RTTs** · **5.2M** instr · 3.07 ms · [`pgdorm_adapter.py`](../../bench/adapters/workflow_pgdorm.py)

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

**SQLAlchemy 2** `2.1.9` (asyncpg) · **9 RTTs** · **8.5M** instr · 6.83 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/workflow_sa.py)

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

**SQLModel** `0.0.50` (asyncpg) · **9 RTTs** · **9.5M** instr · 6.77 ms · [`sqlmodel_adapter.py`](../../bench/adapters/workflow_sqlmodel.py)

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

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (psycopg3 (sync)) · **9 RTTs** · **5.1M** instr · 6.11 ms · [`sqldataclass_adapter.py`](../../bench/adapters/workflow_sqldataclass.py)

```python title="bench/adapters/workflow_sqldataclass.py"
async def workflow_checkin(
    self, guest_id: int, assignment_id: int, ref_code: str, nights: int
) -> tuple[int, Decimal]:
    assert self._engine is not None
    g_t = SdGuest.__table__
    a_t = SdRoomAssignment.__table__
    r_t = SdRoom.__table__
    b_t = SdStayBooking.__table__
    c_t = SdStayCharge.__table__
    p_t = SdStayPayment.__table__
    with self._engine.begin() as conn:
        guest = SdGuest.load_all(conn, where=g_t.c.guest_id == guest_id)[0]
        room_row = conn.execute(
            select(r_t.c.floor, r_t.c.number)
            .select_from(a_t.join(r_t, a_t.c.room_id == r_t.c.room_id))
            .where(a_t.c.room_assignment_id == assignment_id)
        ).one()
        prior_ids = (
            conn.execute(select(b_t.c.booking_id).where(b_t.c.guest_id == guest_id).limit(10))
            .scalars()
            .all()
        )
        charges, total_eur, new_tier = compute_checkin_billing(
            floor=int(room_row[0]),
            room_number=str(room_row[1]),
            loyalty_tier_id=guest.loyalty_tier_id,
            prior_count=len(prior_ids),
            nights=nights,
        )
        bk_id = int(
            conn.execute(
                insert(b_t)
                .values(
                    guest_id=guest_id,
                    reference_code=ref_code,
                    status_id=int(BookingStatus.CHECKED_IN),
                    nights=nights,
                )
                .returning(b_t.c.booking_id)
            ).scalar_one()
        )
        conn.execute(
            insert(c_t),
            [
                {"booking_id": bk_id, "description": desc, "amount": amt}
                for desc, amt in charges
            ],
        )
        conn.execute(
            insert(p_t).values(
                booking_id=bk_id,
                payment_method_id=int(PaymentMethod.CARD),
                amount=total_eur,
            )
        )
        conn.execute(
            update(g_t).where(g_t.c.guest_id == guest_id).values(loyalty_tier_id=new_tier)
        )
        return bk_id, total_eur
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **9 RTTs** · **7.2M** instr · 7.04 ms · [`django_adapter.py`](../../bench/adapters/workflow_django.py)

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

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **10 RTTs** · **6.3M** instr · 5.69 ms · [`tortoise_adapter.py`](../../bench/adapters/workflow_tortoise.py)

```python title="bench/adapters/workflow_tortoise.py"
async def workflow_checkin(
    self, guest_id: int, assignment_id: int, ref_code: str, nights: int
) -> tuple[int, Decimal]:
    async with in_transaction():
        guest = await TGuest.get(guest_id=guest_id)
        asn = await TRoomAssignment.get(room_assignment_id=assignment_id).select_related("room")
        prior_ids = (
            await TBooking.filter(guest_id=guest_id)
            .limit(10)
            .values_list("booking_id", flat=True)
        )
        charges, total_eur, new_tier = compute_checkin_billing(
            floor=asn.room.floor,
            room_number=asn.room.number,
            loyalty_tier_id=guest.loyalty_tier_id,
            prior_count=len(prior_ids),
            nights=nights,
        )
        bk = await TBooking.create(
            guest_id=guest_id,
            reference_code=ref_code,
            status_id=int(BookingStatus.CHECKED_IN),
            nights=nights,
        )
        await TCharge.bulk_create(
            [
                TCharge(booking_id=bk.booking_id, description=desc, amount=amt)
                for desc, amt in charges
            ]
        )
        await TPayment.create(
            booking_id=bk.booking_id,
            payment_method_id=int(PaymentMethod.CARD),
            amount=total_eur,
        )
        await TGuest.filter(guest_id=guest_id).update(loyalty_tier_id=new_tier)
        return int(bk.booking_id), total_eur
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **10 RTTs** · **10.1M** instr · 6.71 ms · [`piccolo_adapter.py`](../../bench/adapters/workflow_piccolo.py)

```python title="bench/adapters/workflow_piccolo.py"
async def workflow_checkin(
    self, guest_id: int, assignment_id: int, ref_code: str, nights: int
) -> tuple[int, Decimal]:
    _, _, _, guest_t, bk_t, asn_t, ch_t, pm_t = self._stay_tables
    async with guest_t._meta.db.transaction():
        guest = await guest_t.objects().where(guest_t.guest_id == guest_id).first()
        assert guest is not None
        asn = (
            await asn_t.objects(asn_t.room)
            .where(asn_t.room_assignment_id == assignment_id)
            .first()
        )
        assert asn is not None
        prior_rows = await bk_t.select(bk_t.booking_id).where(bk_t.guest == guest_id).limit(10)
        charges, total_eur, new_tier = compute_checkin_billing(
            floor=int(asn.room.floor),
            room_number=str(asn.room.number),
            loyalty_tier_id=int(guest.loyalty_tier_id),
            prior_count=len(prior_rows),
            nights=nights,
        )
        bk_rows = await bk_t.insert(
            bk_t(
                guest=guest_id,
                reference_code=ref_code,
                status_id=int(BookingStatus.CHECKED_IN),
                nights=nights,
            )
        ).returning(bk_t.booking_id)
        bk_id = int(bk_rows[0]["booking_id"])
        await ch_t.insert(
            *[ch_t(booking=bk_id, description=desc, amount=amt) for desc, amt in charges]
        )
        await pm_t.insert(
            pm_t(booking=bk_id, payment_method_id=int(PaymentMethod.CARD), amount=total_eur)
        )
        await guest_t.update({guest_t.loyalty_tier_id: new_tier}).where(
            guest_t.guest_id == guest_id
        )
        return bk_id, total_eur
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **9 RTTs** · **6.1M** instr · 5.70 ms · [`peewee_adapter.py`](../../bench/adapters/workflow_peewee.py)

```python title="bench/adapters/workflow_peewee.py"
async def workflow_checkin(
    self, guest_id: int, assignment_id: int, ref_code: str, nights: int
) -> tuple[int, Decimal]:
    assert self._db is not None
    _, _, room_m, guest_m, bk_m, asn_m, ch_m, pm_m = self._stay_models
    with self._db.atomic():
        guest = guest_m.get_by_id(guest_id)
        asn = (
            asn_m.select(asn_m, room_m)
            .join(room_m)
            .where(asn_m.room_assignment_id == assignment_id)
            .get()
        )
        prior_ids = list(
            bk_m.select(bk_m.booking_id).where(bk_m.guest == guest_id).limit(10).tuples()
        )
        charges, total_eur, new_tier = compute_checkin_billing(
            floor=int(asn.room.floor),
            room_number=str(asn.room.number),
            loyalty_tier_id=int(guest.loyalty_tier_id),
            prior_count=len(prior_ids),
            nights=nights,
        )
        bk = bk_m.create(
            guest=guest_id,
            reference_code=ref_code,
            status_id=int(BookingStatus.CHECKED_IN),
            nights=nights,
        )
        ch_m.insert_many(
            [
                {"booking": bk.booking_id, "description": desc, "amount": amt}
                for desc, amt in charges
            ]
        ).execute()
        pm_m.create(
            booking=bk.booking_id, payment_method_id=int(PaymentMethod.CARD), amount=total_eur
        )
        guest_m.update(loyalty_tier_id=new_tier).where(guest_m.guest_id == guest_id).execute()
        return int(bk.booking_id), total_eur
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 10 · Reverse ETL DuckDB](reverse-etl-duckdb.md) | [15 · Escalation Chain →](workflow-escalation.md) |
<!-- /dorm:nav -->
