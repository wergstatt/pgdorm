# 15 · Sequential Chain Escalation (`workflow_escalation`)

[← All benchmarks](index.md) · **Related chapter:** [Field Note 3 · Nested Hydration & Graphs](../story/field_notes_nested_hydration.md)

The flip side of [Workload 14](workflow-checkin.md): a **strictly data-dependent 6-hop approval & escalation chain** inside one transaction, where every read depends on the foreign key returned by the previous query:

1. `Booking` → reads `nights`
2. `RoomAssignment` → looks up by `booking_id` and reads `room_id`
3. `Room` → reads `floor` and `dormitory_id`
4. `Dormitory` → reads `region_id`
5. `Region` → reads `code` → Python policy rule computes escalation surcharge & new status
6. **Final write wave** → inserts an escalation `Charge`, updates `Booking.status_id`, and commits.

Because hops 1–5 are strictly serial, **no ORM can pipeline them away**. `pgdorm` still saves 2–4 round-trips by fusing lazy `BEGIN` into Hop 1 and fusing the final `INSERT` + `UPDATE` + `COMMIT` into Hop 6 (**6 RTTs** vs **8–10 RTTs** in peers), while openly showing the **60 ms network floor** at Remote (10 ms/RTT) latency.

## Chart & metrics

![Sequential Chain Escalation benchmark chart](../assets/art/diagrams/bench-workflow-escalation.svg)

<!-- dorm:bench workflow_escalation -->
| ORM | Instr (Client + PG) | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: |
| **pgdorm** | **10.2M** (5.6M + 4.7M) | 6 | 0.20 ms | 4.87 ms |
| SQLDataclass | **10.9M** (4.3M + 6.6M) | 9 | 0.20 ms | 5.90 ms |
| SQLModel | **12.5M** (6.7M + 5.8M) | 8 | 0.17 ms | 5.44 ms |
| Tortoise ORM | **12.6M** (5.8M + 6.7M) | 10 | 0.16 ms | 4.29 ms |
| Django ORM | **13.0M** (6.1M + 6.9M) | 9 | 0.15 ms | 4.49 ms |
| Peewee | **13.2M** (5.9M + 7.4M) | 9 | 0.20 ms | 6.11 ms |
| SQLAlchemy 2 | **16.6M** (6.4M + 10.1M) | 8 | 0.16 ms | 5.20 ms |
| Piccolo ORM | **18.8M** (6.6M + 12.2M) | 10 | 0.20 ms | 5.24 ms |
<!-- /dorm:bench -->

> [!NOTE]
> **The architectural lesson behind the "network-dominant" malaise**
>
> Flip the **Network Latency** switcher to **Remote (10 ms)**: every ORM spends 60–100 ms waiting on TCP sockets even though PostgreSQL executes all 7 queries in under 1 ms of server CPU. Pipelining fixes independent waves ([Workload 14](workflow-checkin.md)); for strictly serial metadata chains, the only true cure is collapsing hops 1–5 into a single typed `JOIN` (like [Workload 11](deep-join-graph.md)) so the whole workflow drops from 6 RTTs back to **2 RTTs**.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code workflow_escalation -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.14.0` (pgdorm-wire (Rust)) · **6 RTTs** · **5.6M** instr · 4.87 ms · [`pgdorm_adapter.py`](../../bench/adapters/workflow_pgdorm.py)

```python title="bench/adapters/workflow_pgdorm.py"
async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
    assert self._pool is not None
    async with self._pool.transaction() as tx:
        # 5 strictly data-dependent hops — each query needs the FK from the previous row.
        bk = await tx.one(pg.select(Booking).where(Booking.booking_id == booking_id))
        asn = await tx.one(
            pg.select(RoomAssignment).where(RoomAssignment.booking_id == bk.booking_id)
        )
        room = await tx.one(pg.select(Room).where(Room.room_id == asn.room_id))
        dorm = await tx.one(
            pg.select(Dormitory).where(Dormitory.dormitory_id == room.dormitory_id)
        )
        region = await tx.one(pg.select(Region).where(Region.region_id == dorm.region_id))
        surcharge, new_status = compute_escalation_decision(
            region_code=region.code, floor=room.floor, nights=bk.nights
        )
        # Final write wave: INSERT escalation charge + UPDATE booking status + COMMIT (1 RTT).
        async with tx.pipeline(commit=True) as pipe:
            h_ch = pipe.add(
                pg.insert(Charge)
                .values(
                    Charge(
                        booking_id=booking_id,
                        description=f"escalation:{region.code}",
                        amount=surcharge,
                    )
                )
                .returning(Charge.charge_id)
            )
            pipe.add(
                pg.update(Booking)
                .set(status_id=new_status)
                .where(Booking.booking_id == booking_id)
            )
    return h_ch.one()[0], surcharge, new_status
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.9` (asyncpg) · **8 RTTs** · **6.4M** instr · 5.20 ms · [`sqlalchemy_adapter.py`](../../bench/adapters/workflow_sa.py)

```python title="bench/adapters/workflow_sa.py"
async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
    assert self._session_factory is not None
    async with self._session_factory() as s, s.begin():
        bk = await s.get(SaBooking, booking_id)
        assert bk is not None
        asn = await s.scalar(
            select(SaRoomAssignment).where(SaRoomAssignment.booking_id == bk.booking_id)
        )
        assert asn is not None
        room = await s.get(SaRoom, asn.room_id)
        assert room is not None
        dorm = await s.get(SaDormitory, room.dormitory_id)
        assert dorm is not None
        region = await s.get(SaRegion, dorm.region_id)
        assert region is not None
        surcharge, new_status = compute_escalation_decision(
            region_code=region.code, floor=room.floor, nights=bk.nights
        )
        ch = SaCharge(
            booking_id=booking_id,
            description=f"escalation:{region.code}",
            amount=surcharge,
        )
        s.add(ch)
        bk.status_id = new_status
        await s.flush()
        return int(ch.charge_id), surcharge, new_status
```

</details>

<details class="contender" data-label="SQLModel" markdown="1">
<summary>SQLModel</summary>

**SQLModel** `0.0.50` (asyncpg) · **8 RTTs** · **6.7M** instr · 5.44 ms · [`sqlmodel_adapter.py`](../../bench/adapters/workflow_sqlmodel.py)

```python title="bench/adapters/workflow_sqlmodel.py"
async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
    assert self._session_factory is not None
    async with self._session_factory() as s, s.begin():
        bk = await s.get(SmBooking, booking_id)
        assert bk is not None
        asn = await s.scalar(
            select(SmRoomAssignment).where(col(SmRoomAssignment.booking_id) == bk.booking_id)
        )
        assert asn is not None
        room = await s.get(SmRoom, asn.room_id)
        assert room is not None
        dorm = await s.get(SmDormitory, room.dormitory_id)
        assert dorm is not None
        region = await s.get(SmRegion, dorm.region_id)
        assert region is not None
        surcharge, new_status = compute_escalation_decision(
            region_code=region.code, floor=room.floor, nights=bk.nights
        )
        ch = SmCharge(
            booking_id=booking_id,
            description=f"escalation:{region.code}",
            amount=surcharge,
        )
        s.add(ch)
        bk.status_id = new_status
        await s.flush()
        assert ch.charge_id is not None
        return int(ch.charge_id), surcharge, new_status
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (psycopg3 (sync)) · **9 RTTs** · **4.3M** instr · 5.90 ms · [`sqldataclass_adapter.py`](../../bench/adapters/workflow_sqldataclass.py)

```python title="bench/adapters/workflow_sqldataclass.py"
async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
    assert self._engine is not None
    b_t = SdStayBooking.__table__
    a_t = SdRoomAssignment.__table__
    r_t = SdRoom.__table__
    d_t = SdDormitory.__table__
    reg_t = SdRegion.__table__
    c_t = SdStayCharge.__table__
    with self._engine.begin() as conn:
        nights = int(
            conn.execute(
                select(b_t.c.nights).where(b_t.c.booking_id == booking_id)
            ).scalar_one()
        )
        room_id = conn.execute(
            select(a_t.c.room_id).where(a_t.c.booking_id == booking_id)
        ).scalar_one()
        room = conn.execute(
            select(r_t.c.dormitory_id, r_t.c.floor).where(r_t.c.room_id == room_id)
        ).one()
        reg_id = conn.execute(
            select(d_t.c.region_id).where(d_t.c.dormitory_id == room[0])
        ).scalar_one()
        region_code = str(
            conn.execute(select(reg_t.c.code).where(reg_t.c.region_id == reg_id)).scalar_one()
        )
        surcharge, new_status = compute_escalation_decision(
            region_code=region_code, floor=int(room[1]), nights=nights
        )
        ch_id = int(
            conn.execute(
                insert(c_t)
                .values(
                    booking_id=booking_id,
                    description=f"escalation:{region_code}",
                    amount=surcharge,
                )
                .returning(c_t.c.charge_id)
            ).scalar_one()
        )
        conn.execute(
            update(b_t).where(b_t.c.booking_id == booking_id).values(status_id=new_status)
        )
        return ch_id, surcharge, new_status
```

</details>

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.3` (psycopg3) · **9 RTTs** · **6.1M** instr · 4.49 ms · [`django_adapter.py`](../../bench/adapters/workflow_django.py)

```python title="bench/adapters/workflow_django.py"
async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
    reg_m, dorm_m, room_m, _, bk_m, asn_m, ch_m, _ = build_django_stay_models()
    with transaction.atomic():
        bk = bk_m.objects.get(pk=booking_id)
        asn = asn_m.objects.get(booking_id=bk.booking_id)
        room = room_m.objects.get(pk=asn.room_id)
        dorm = dorm_m.objects.get(pk=room.dormitory_id)
        region = reg_m.objects.get(pk=dorm.region_id)
        surcharge, new_status = compute_escalation_decision(
            region_code=region.code, floor=room.floor, nights=bk.nights
        )
        ch = ch_m.objects.create(
            booking_id=booking_id,
            description=f"escalation:{region.code}",
            amount=surcharge,
        )
        bk_m.objects.filter(pk=booking_id).update(status_id=new_status)
        return int(ch.charge_id), surcharge, new_status
```

</details>

<details class="contender" data-label="Tortoise ORM" markdown="1">
<summary>Tortoise ORM</summary>

**Tortoise ORM** `1.1.9` (asyncpg) · **10 RTTs** · **5.8M** instr · 4.29 ms · [`tortoise_adapter.py`](../../bench/adapters/workflow_tortoise.py)

```python title="bench/adapters/workflow_tortoise.py"
async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
    async with in_transaction():
        bk = await TBooking.get(booking_id=booking_id)
        asn = await TRoomAssignment.get(booking_id=bk.booking_id)
        room = await TRoom.get(room_id=asn.room_id)
        dorm = await TDormitory.get(dormitory_id=room.dormitory_id)
        region = await TRegion.get(region_id=dorm.region_id)
        surcharge, new_status = compute_escalation_decision(
            region_code=region.code, floor=room.floor, nights=bk.nights
        )
        ch = await TCharge.create(
            booking_id=booking_id,
            description=f"escalation:{region.code}",
            amount=surcharge,
        )
        await TBooking.filter(booking_id=booking_id).update(status_id=new_status)
        return int(ch.charge_id), surcharge, new_status
```

</details>

<details class="contender" data-label="Piccolo ORM" markdown="1">
<summary>Piccolo ORM</summary>

**Piccolo ORM** `1.39.0` (asyncpg) · **10 RTTs** · **6.6M** instr · 5.24 ms · [`piccolo_adapter.py`](../../bench/adapters/workflow_piccolo.py)

```python title="bench/adapters/workflow_piccolo.py"
async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
    reg_t, dorm_t, room_t, _, bk_t, asn_t, ch_t, _ = self._stay_tables
    async with bk_t._meta.db.transaction():
        bk = await bk_t.objects().where(bk_t.booking_id == booking_id).first()
        assert bk is not None
        asn = await asn_t.objects().where(asn_t.booking == bk.booking_id).first()
        assert asn is not None
        room = await room_t.objects().where(room_t.room_id == asn.room).first()
        assert room is not None
        dorm = await dorm_t.objects().where(dorm_t.dormitory_id == room.dormitory).first()
        assert dorm is not None
        region = await reg_t.objects().where(reg_t.region_id == dorm.region).first()
        assert region is not None
        surcharge, new_status = compute_escalation_decision(
            region_code=str(region.code), floor=int(room.floor), nights=int(bk.nights)
        )
        ch_rows = await ch_t.insert(
            ch_t(
                booking=booking_id,
                description=f"escalation:{region.code}",
                amount=surcharge,
            )
        ).returning(ch_t.charge_id)
        await bk_t.update({bk_t.status_id: new_status}).where(bk_t.booking_id == booking_id)
        return int(ch_rows[0]["charge_id"]), surcharge, new_status
```

</details>

<details class="contender" data-label="Peewee" markdown="1">
<summary>Peewee</summary>

**Peewee** `4.5.3` (psycopg3) · **9 RTTs** · **5.9M** instr · 6.11 ms · [`peewee_adapter.py`](../../bench/adapters/workflow_peewee.py)

```python title="bench/adapters/workflow_peewee.py"
async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
    assert self._db is not None
    reg_m, dorm_m, room_m, _, bk_m, asn_m, ch_m, _ = self._stay_models
    with self._db.atomic():
        bk = bk_m.get_by_id(booking_id)
        asn = asn_m.get(asn_m.booking == bk.booking_id)
        room = room_m.get_by_id(asn.room_id)
        dorm = dorm_m.get_by_id(room.dormitory_id)
        region = reg_m.get_by_id(dorm.region_id)
        surcharge, new_status = compute_escalation_decision(
            region_code=str(region.code), floor=int(room.floor), nights=int(bk.nights)
        )
        ch = ch_m.create(
            booking=booking_id,
            description=f"escalation:{region.code}",
            amount=surcharge,
        )
        bk_m.update(status_id=new_status).where(bk_m.booking_id == booking_id).execute()
        return int(ch.charge_id), surcharge, new_status
```

</details>
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 14 · Check-In Workflow](workflow-checkin.md) | [12 · Single-Row Lookup →](point-lookup.md) |
<!-- /dorm:nav -->
