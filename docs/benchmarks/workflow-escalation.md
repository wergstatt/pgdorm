# 18 · Sequential Chain Escalation (`workflow_escalation`)

[← All benchmarks](index.md) · **Related chapter:** [Field Note 3 · Nested Hydration & Graphs](../story/field_notes_nested_hydration.md)

The flip side of [Workload 17](workflow-checkin.md): a **strictly data-dependent 6-hop approval & escalation chain** inside one transaction, where every read depends on the foreign key returned by the previous query:

1. `Booking` → reads `nights`
2. `RoomAssignment` → looks up by `booking_id` and reads `room_id`
3. `Room` → reads `floor` and `dormitory_id`
4. `Dormitory` → reads `region_id`
5. `Region` → reads `code` → Python policy rule computes escalation surcharge & new status
6. **Final write wave** → inserts an escalation `Charge`, updates `Booking.status_id`, and commits.

Because hops 1–5 are strictly serial, **no ORM can pipeline them away**. `pgdorm` still saves 2–5 round-trips by fusing lazy `BEGIN` into Hop 1 and fusing the final `INSERT` + `UPDATE` + `COMMIT` into Hop 6 (**6 RTTs** vs **8–11 RTTs** in peers), while openly showing the **60 ms network floor** at Remote (10 ms/RTT) latency.

## Chart & metrics

![Sequential Chain Escalation benchmark chart](../assets/art/diagrams/bench-workflow-escalation.svg)

<!-- dorm:bench workflow_escalation -->
| ORM | Instr (Client + PG) | RTTs | Server ms | ms (med) |
| :--- | ---: | ---: | ---: | ---: |
| Iceaxe | **10.4M** (4.1M + 6.3M) | 9 | 0.17 ms | 4.45 ms |
| Oxyde | **11.5M** (4.9M + 6.7M) | 10 | 0.17 ms | 4.61 ms |
| SQLDataclass | **11.8M** (5.5M + 6.3M) | 9 | 0.16 ms | 4.84 ms |
| SQLModel | **12.5M** (6.7M + 5.8M) | 8 | 0.14 ms | 5.48 ms |
| SQLAlchemy 2 | **14.3M** (6.5M + 7.8M) | 8 | 0.14 ms | 5.06 ms |
| **pgdorm** | **15.2M** (10.2M + 5.0M) | 6 | 0.16 ms | 4.25 ms |
| Django ORM | **24.3M** (6.2M + 18.0M) | 9 | 0.14 ms | 5.52 ms |
<!-- /dorm:bench -->

> [!NOTE]
> **The architectural lesson behind the "network-dominant" malaise**
>
> Flip the **Network Latency** switcher to **Remote (10 ms)**: every ORM spends 60–110 ms waiting on TCP sockets even though PostgreSQL executes all 7 queries in under 1 ms of server CPU. Pipelining fixes independent waves ([Workload 17](workflow-checkin.md)); for strictly serial metadata chains, the only true cure is collapsing hops 1–5 into a single typed `JOIN` (like [Workload 7](deep-join-graph.md)) so the whole workflow drops from 6 RTTs back to **2 RTTs**.

## Contender implementations

Every tab below is AST-extracted directly from [`bench/adapters/`](../../bench/adapters/__init__.py) — zero hand-copied snippets.

<!-- dorm:bench-code workflow_escalation -->
<details class="contender" data-label="pgdorm" markdown="1">
<summary>pgdorm</summary>

**pgdorm** `0.133.0` (psycopg[binary] (libpq)) · **6 RTTs** · **10.2M** instr · 4.25 ms · [`workflow_pgdorm.py`](../../bench/adapters/workflow_pgdorm.py)

```python title="bench/adapters/workflow_pgdorm.py"
async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
    assert self._pool is not None
    async with self._pool.transaction() as tx:
        # 5 strictly data-dependent hops — each query needs the FK from the previous row.
        bk = await tx.one(pgd.select(Booking).where(Booking.booking_id == booking_id))
        asn = await tx.one(
            pgd.select(RoomAssignment).where(RoomAssignment.booking_id == bk.booking_id)
        )
        room = await tx.one(pgd.select(Room).where(Room.room_id == asn.room_id))
        dorm = await tx.one(
            pgd.select(Dormitory).where(Dormitory.dormitory_id == room.dormitory_id)
        )
        region = await tx.one(pgd.select(Region).where(Region.region_id == dorm.region_id))
        surcharge, new_status = compute_escalation_decision(
            region_code=region.code, floor=room.floor, nights=bk.nights
        )
        # Final write wave: INSERT escalation charge + UPDATE booking status + COMMIT (1 RTT).
        async with tx.pipeline(commit=True) as pipe:
            h_ch = pipe.add(
                pgd.insert(Charge)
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
                pgd.update(Booking)
                .set(status_id=new_status)
                .where(Booking.booking_id == booking_id)
            )
    return h_ch.one()[0], surcharge, new_status
```

</details>

<details class="contender" data-label="SQLDataclass" markdown="1">
<summary>SQLDataclass</summary>

**SQLDataclass** `0.4.3` (asyncpg) · **9 RTTs** · **5.5M** instr · 4.84 ms · [`workflow_sqldataclass.py`](../../bench/adapters/workflow_sqldataclass.py)

```python title="bench/adapters/workflow_sqldataclass.py"
async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
    assert self._engine is not None
    tb, ta, tr, td, treg, tc = (
        SdcBooking.__table__,
        SdcRoomAssignment.__table__,
        SdcRoom.__table__,
        SdcDormitory.__table__,
        SdcRegion.__table__,
        SdcCharge.__table__,
    )
    async with self._engine.begin() as conn:
        bk_m = (
            (await conn.execute(select(tb).where(tb.c.booking_id == booking_id)))
            .mappings()
            .one()
        )
        bk = SdcBooking(**dict(bk_m))
        asn_m = (
            (await conn.execute(select(ta).where(ta.c.booking_id == bk.booking_id)))
            .mappings()
            .one()
        )
        asn = SdcRoomAssignment(**dict(asn_m))
        rm_m = (
            (await conn.execute(select(tr).where(tr.c.room_id == asn.room_id))).mappings().one()
        )
        room = SdcRoom(**dict(rm_m))
        dm_m = (
            (await conn.execute(select(td).where(td.c.dormitory_id == room.dormitory_id)))
            .mappings()
            .one()
        )
        dorm = SdcDormitory(**dict(dm_m))
        rg_m = (
            (await conn.execute(select(treg).where(treg.c.region_id == dorm.region_id)))
            .mappings()
            .one()
        )
        region = SdcRegion(**dict(rg_m))
        surcharge, new_status = compute_escalation_decision(
            region_code=region.code, floor=room.floor, nights=bk.nights
        )
        ch_id = await conn.scalar(
            insert(tc)
            .values(
                booking_id=booking_id,
                description=f"escalation:{region.code}",
                amount=surcharge,
            )
            .returning(tc.c.charge_id)
        )
        await conn.execute(
            update(tb).where(tb.c.booking_id == booking_id).values(status_id=new_status)
        )
        assert ch_id is not None
        return int(ch_id), surcharge, new_status
```

</details>

<details class="contender" data-label="Oxyde" markdown="1">
<summary>Oxyde</summary>

**Oxyde** `0.9.0` (oxyde-core (sqlx)) · **10 RTTs** · **4.9M** instr · 4.61 ms · [`workflow_oxyde.py`](../../bench/adapters/workflow_oxyde.py)

```python title="bench/adapters/workflow_oxyde.py"
async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
    async with atomic():
        bk = await OxBooking.objects.get(booking_id=booking_id)
        asn = await OxRoomAssignment.objects.filter(booking_id=bk.booking_id).first()
        assert asn is not None
        room = await OxRoom.objects.get(room_id=asn.room_id)
        dorm = await OxDormitory.objects.get(dormitory_id=room.dormitory_id)
        region = await OxRegion.objects.get(region_id=dorm.region_id)
        surcharge, new_status = compute_escalation_decision(
            region_code=region.code, floor=int(room.floor), nights=int(bk.nights)
        )
        ch = await OxCharge.objects.create(
            booking_id=booking_id,
            description=f"escalation:{region.code}",
            amount=surcharge,
        )
        await OxBooking.objects.filter(booking_id=booking_id).update(status_id=new_status)
        assert ch.charge_id is not None
        return int(ch.charge_id), surcharge, new_status
```

</details>

<details class="contender" data-label="Iceaxe" markdown="1">
<summary>Iceaxe</summary>

**Iceaxe** `0.18.0` (asyncpg + Cython) · **9 RTTs** · **4.1M** instr · 4.45 ms · [`workflow_iceaxe.py`](../../bench/adapters/workflow_iceaxe.py)

```python title="bench/adapters/workflow_iceaxe.py"
async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
    assert self._conn is not None
    async with self._conn.transaction():
        bk = await self._conn.get(IxBooking, booking_id)
        assert bk is not None
        asn = await self._conn.exec(
            select(IxRoomAssignment).where(IxRoomAssignment.booking_id == booking_id).one()
        )
        room = await self._conn.get(IxRoom, asn.room_id)
        assert room is not None
        dorm = await self._conn.get(IxDormitory, room.dormitory_id)
        assert dorm is not None
        region = await self._conn.get(IxRegion, dorm.region_id)
        assert region is not None
        surcharge, new_status = compute_escalation_decision(
            region_code=region.code, floor=room.floor, nights=bk.nights
        )
        ch = IxStayCharge(
            booking_id=booking_id,
            description=f"escalation:{region.code}",
            amount=surcharge,
        )
        await self._conn.insert([ch])
        bk.status_id = new_status
        await self._conn.update([bk])
        assert ch.charge_id is not None
        return int(ch.charge_id), surcharge, new_status
```

</details>

<details class="contender" data-label="SQLAlchemy 2" markdown="1">
<summary>SQLAlchemy 2</summary>

**SQLAlchemy 2** `2.1.10` (asyncpg) · **8 RTTs** · **6.5M** instr · 5.06 ms · [`workflow_sa.py`](../../bench/adapters/workflow_sa.py)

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

**SQLModel** `0.0.50` (asyncpg) · **8 RTTs** · **6.7M** instr · 5.48 ms · [`workflow_sqlmodel.py`](../../bench/adapters/workflow_sqlmodel.py)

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

<details class="contender" data-label="Django ORM" markdown="1">
<summary>Django ORM</summary>

**Django ORM** `6.1.4` (psycopg3) · **9 RTTs** · **6.2M** instr · 5.52 ms · [`workflow_django.py`](../../bench/adapters/workflow_django.py)

```python title="bench/adapters/workflow_django.py"
async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
    from bench.adapters.stay_django import build_django_stay_models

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
<!-- /dorm:bench-code -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← 17 · Check-In Workflow](workflow-checkin.md) | [Trade-Offs & Design Choices →](trade-offs.md) |
<!-- /dorm:nav -->
