"""Workload 11 (8-table Dormitory Stay Graph) models and nested objects() loader for Piccolo ORM."""

from collections.abc import Sequence
from typing import Any

from piccolo.columns import ForeignKey, Integer, Numeric, Serial, Text
from piccolo.engine.postgres import PostgresEngine
from piccolo.table import Table

from bench.adapters.workflow_piccolo import PiccoloWorkflowMixin
from bench.stay_graph import BookingStatus, StayGraphDataset


def build_piccolo_stay_tables(engine: PostgresEngine) -> tuple[Any, ...]:
    class Region(Table, db=engine, tablename="region", schema="public"):
        region_id = Serial(primary_key=True)
        code = Text(unique=True)
        name = Text()

    class Dormitory(Table, db=engine, tablename="dormitory", schema="public"):
        dormitory_id = Serial(primary_key=True)
        region = ForeignKey(references=Region, db_column_name="region_id", index=True)
        name = Text()

    class Room(Table, db=engine, tablename="room", schema="public"):
        room_id = Serial(primary_key=True)
        dormitory = ForeignKey(references=Dormitory, db_column_name="dormitory_id", index=True)
        number = Text()
        floor = Integer()

    class Guest(Table, db=engine, tablename="guest", schema="public"):
        guest_id = Serial(primary_key=True)
        first_name = Text()
        last_name = Text()
        loyalty_tier_id = Integer()

    class Booking(Table, db=engine, tablename="booking", schema="public"):
        booking_id = Serial(primary_key=True)
        guest = ForeignKey(references=Guest, db_column_name="guest_id", index=True)
        reference_code = Text(unique=True)
        status_id = Integer()
        nights = Integer()

    class RoomAssignment(Table, db=engine, tablename="room_assignment", schema="public"):
        room_assignment_id = Serial(primary_key=True)
        booking = ForeignKey(references=Booking, db_column_name="booking_id", index=True)
        room = ForeignKey(references=Room, db_column_name="room_id", index=True)
        assigned_label = Text()

    class Charge(Table, db=engine, tablename="charge", schema="public"):
        charge_id = Serial(primary_key=True)
        booking = ForeignKey(references=Booking, db_column_name="booking_id", index=True)
        description = Text()
        amount = Numeric(digits=(12, 2))

    class Payment(Table, db=engine, tablename="payment", schema="public"):
        payment_id = Serial(primary_key=True)
        booking = ForeignKey(references=Booking, db_column_name="booking_id", index=True)
        payment_method_id = Integer()
        amount = Numeric(digits=(12, 2))

    return (
        Region,
        Dormitory,
        Room,
        Guest,
        Booking,
        RoomAssignment,
        Charge,
        Payment,
    )


class PiccoloStayMixin(PiccoloWorkflowMixin):
    _stay_tables: tuple[Any, ...]

    async def clear_stay_graph(self) -> None:
        for tbl in reversed(self._stay_tables):
            await tbl.delete(force=True)

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        reg_t, dorm_t, room_t, guest_t, bk_t, asn_t, ch_t, pm_t = self._stay_tables
        reg_rows = await reg_t.insert(
            *[reg_t(code=r.code, name=r.name) for r in dataset.regions]
        ).returning(reg_t.region_id)
        reg_ids = [r["region_id"] for r in reg_rows]

        dorm_rows = await dorm_t.insert(
            *[dorm_t(region=reg_ids[d.region_idx], name=d.name) for d in dataset.dormitories]
        ).returning(dorm_t.dormitory_id)
        dorm_ids = [r["dormitory_id"] for r in dorm_rows]

        room_rows = await room_t.insert(
            *[
                room_t(
                    dormitory=dorm_ids[r.dormitory_idx],
                    number=r.number,
                    floor=r.floor,
                )
                for r in dataset.rooms
            ]
        ).returning(room_t.room_id)
        room_ids = [r["room_id"] for r in room_rows]

        guest_rows = await guest_t.insert(
            *[
                guest_t(
                    first_name=g.first_name,
                    last_name=g.last_name,
                    loyalty_tier_id=g.loyalty_tier_id,
                )
                for g in dataset.guests
            ]
        ).returning(guest_t.guest_id)
        guest_ids = [r["guest_id"] for r in guest_rows]

        bk_rows = await bk_t.insert(
            *[
                bk_t(
                    guest=guest_ids[b.guest_idx],
                    reference_code=b.reference_code,
                    status_id=b.status_id,
                    nights=b.nights,
                )
                for b in dataset.bookings
            ]
        ).returning(bk_t.booking_id)
        bk_ids = [r["booking_id"] for r in bk_rows]

        await asn_t.insert(
            *[
                asn_t(
                    booking=bk_ids[a.booking_idx],
                    room=room_ids[a.room_idx],
                    assigned_label=a.assigned_label,
                )
                for a in dataset.assignments
            ]
        )

        await ch_t.insert(
            *[
                ch_t(
                    booking=bk_ids[c.booking_idx],
                    description=c.description,
                    amount=c.amount,
                )
                for c in dataset.charges
            ]
        )
        await pm_t.insert(
            *[
                pm_t(
                    booking=bk_ids[p.booking_idx],
                    payment_method_id=p.payment_method_id,
                    amount=p.amount,
                )
                for p in dataset.payments
            ]
        )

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

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        _, _, _, guest_t, _, _, _, _ = self._stay_tables
        rows = await guest_t.select(guest_t.guest_id).order_by(guest_t.guest_id).limit(limit)
        return [int(r["guest_id"]) for r in rows]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        _, _, _, guest_t, _, _, _, _ = self._stay_tables
        out: list[str] = []
        for gid in ids:
            row = await guest_t.objects().where(guest_t.guest_id == gid).first()
            assert row is not None
            out.append(f"{row.first_name} {row.last_name}")
        return out

    async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
        _, _, _, guest_t, _, _, _, _ = self._stay_tables
        out: list[str] = []
        async with guest_t._meta.db.transaction():
            for _layer in range(3):
                for gid in ids:
                    row = await guest_t.objects().where(guest_t.guest_id == gid).first()
                    assert row is not None
                    out.append(f"{row.first_name} {row.last_name}")
        return out
