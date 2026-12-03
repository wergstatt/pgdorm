"""Workload 11 (7-table Stay Graph) models and nested objects() loader for Piccolo ORM."""

from collections.abc import Sequence
from typing import Any

from piccolo.columns import ForeignKey, Integer, Numeric, Serial, Text
from piccolo.engine.postgres import PostgresEngine
from piccolo.table import Table

from bench.adapters.workflow_piccolo import PiccoloWorkflowMixin
from bench.stay_graph import StayGraphDataset


def build_piccolo_stay_tables(engine: PostgresEngine) -> tuple[Any, ...]:
    class StayRegion(Table, db=engine, tablename="stay_region"):
        stay_region_id = Serial(primary_key=True)
        code = Text(unique=True)
        name = Text()

    class StayDormitory(Table, db=engine, tablename="stay_dormitory"):
        stay_dormitory_id = Serial(primary_key=True)
        region = ForeignKey(references=StayRegion, db_column_name="stay_region_id", index=True)
        name = Text()

    class StayRoom(Table, db=engine, tablename="stay_room"):
        stay_room_id = Serial(primary_key=True)
        dormitory = ForeignKey(
            references=StayDormitory, db_column_name="stay_dormitory_id", index=True
        )
        room_number = Text()
        floor = Integer()

    class StayRoomAssignment(Table, db=engine, tablename="stay_room_assignment"):
        stay_room_assignment_id = Serial(primary_key=True)
        room = ForeignKey(references=StayRoom, db_column_name="stay_room_id", index=True)
        assigned_label = Text()

    class StayGuest(Table, db=engine, tablename="stay_guest"):
        stay_guest_id = Serial(primary_key=True)
        name = Text()
        tier = Text()

    class StayBooking(Table, db=engine, tablename="stay_booking"):
        stay_booking_id = Serial(primary_key=True)
        guest = ForeignKey(references=StayGuest, db_column_name="stay_guest_id", index=True)
        room_assignment = ForeignKey(
            references=StayRoomAssignment,
            db_column_name="stay_room_assignment_id",
            index=True,
        )
        reference_code = Text(unique=True)
        status = Text()
        nights = Integer()

    class StayCharge(Table, db=engine, tablename="stay_charge"):
        stay_charge_id = Serial(primary_key=True)
        booking = ForeignKey(references=StayBooking, db_column_name="stay_booking_id", index=True)
        description = Text()
        amount_eur = Numeric(digits=(12, 2))

    class StayPayment(Table, db=engine, tablename="stay_payment"):
        stay_payment_id = Serial(primary_key=True)
        booking = ForeignKey(references=StayBooking, db_column_name="stay_booking_id", index=True)
        method = Text()
        paid_eur = Numeric(digits=(12, 2))

    return (
        StayRegion,
        StayDormitory,
        StayRoom,
        StayRoomAssignment,
        StayGuest,
        StayBooking,
        StayCharge,
        StayPayment,
    )


class PiccoloStayMixin(PiccoloWorkflowMixin):
    _stay_tables: tuple[Any, ...]

    async def clear_stay_graph(self) -> None:
        for tbl in reversed(self._stay_tables):
            await tbl.delete(force=True)

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        reg_t, dorm_t, room_t, asn_t, guest_t, bk_t, ch_t, pm_t = self._stay_tables
        reg_rows = await reg_t.insert(
            *[reg_t(code=r.code, name=r.name) for r in dataset.regions]
        ).returning(reg_t.stay_region_id)
        reg_ids = [r["stay_region_id"] for r in reg_rows]

        dorm_rows = await dorm_t.insert(
            *[dorm_t(region=reg_ids[d.region_idx], name=d.name) for d in dataset.dormitories]
        ).returning(dorm_t.stay_dormitory_id)
        dorm_ids = [r["stay_dormitory_id"] for r in dorm_rows]

        room_rows = await room_t.insert(
            *[
                room_t(
                    dormitory=dorm_ids[r.dormitory_idx],
                    room_number=r.room_number,
                    floor=r.floor,
                )
                for r in dataset.rooms
            ]
        ).returning(room_t.stay_room_id)
        room_ids = [r["stay_room_id"] for r in room_rows]

        guest_rows = await guest_t.insert(
            *[guest_t(name=g.name, tier=g.tier) for g in dataset.guests]
        ).returning(guest_t.stay_guest_id)
        guest_ids = [r["stay_guest_id"] for r in guest_rows]

        asn_rows = await asn_t.insert(
            *[
                asn_t(room=room_ids[a.room_idx], assigned_label=a.assigned_label)
                for a in dataset.assignments
            ]
        ).returning(asn_t.stay_room_assignment_id)
        asn_ids = [r["stay_room_assignment_id"] for r in asn_rows]

        bk_rows = await bk_t.insert(
            *[
                bk_t(
                    guest=guest_ids[b.guest_idx],
                    room_assignment=asn_ids[b.assignment_idx],
                    reference_code=b.reference_code,
                    status=b.status,
                    nights=b.nights,
                )
                for b in dataset.bookings
            ]
        ).returning(bk_t.stay_booking_id)
        bk_ids = [r["stay_booking_id"] for r in bk_rows]

        await ch_t.insert(
            *[
                ch_t(
                    booking=bk_ids[c.booking_idx],
                    description=c.description,
                    amount_eur=c.amount_eur,
                )
                for c in dataset.charges
            ]
        )
        await pm_t.insert(
            *[
                pm_t(
                    booking=bk_ids[p.booking_idx],
                    method=p.method,
                    paid_eur=p.paid_eur,
                )
                for p in dataset.payments
            ]
        )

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

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        _, _, _, _, guest_t, _, _, _ = self._stay_tables
        rows = (
            await guest_t.select(guest_t.stay_guest_id).order_by(guest_t.stay_guest_id).limit(limit)
        )
        return [int(r["stay_guest_id"]) for r in rows]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        _, _, _, _, guest_t, _, _, _ = self._stay_tables
        out: list[str] = []
        for gid in ids:
            row = await guest_t.objects().where(guest_t.stay_guest_id == gid).first()
            assert row is not None
            out.append(str(row.name))
        return out

    async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
        _, _, _, _, guest_t, _, _, _ = self._stay_tables
        out: list[str] = []
        async with guest_t._meta.db.transaction():
            for _layer in range(3):
                for gid in ids:
                    row = await guest_t.objects().where(guest_t.stay_guest_id == gid).first()
                    assert row is not None
                    out.append(str(row.name))
        return out
