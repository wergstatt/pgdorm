"""Workload 11 (8-table Dormitory Stay Graph) models and eager-load mixin for Iceaxe."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from iceaxe import DBConnection, Field, TableBase, delete, select
from iceaxe.sql_types import ColumnType

from bench.stay_graph import BookingStatus, StayGraphDataset

STAY_SCHEMA_DDL: tuple[str, ...] = (
    "CREATE TABLE region (region_id BIGSERIAL PRIMARY KEY, code TEXT NOT NULL UNIQUE, "
    "name TEXT NOT NULL)",
    "CREATE TABLE dormitory (dormitory_id BIGSERIAL PRIMARY KEY, "
    "region_id BIGINT NOT NULL REFERENCES region(region_id), name TEXT NOT NULL)",
    "CREATE INDEX idx_dormitory_region_id ON dormitory (region_id)",
    "CREATE TABLE room (room_id BIGSERIAL PRIMARY KEY, "
    "dormitory_id BIGINT NOT NULL REFERENCES dormitory(dormitory_id), "
    "number TEXT NOT NULL, floor INTEGER NOT NULL)",
    "CREATE INDEX idx_room_dormitory_id ON room (dormitory_id)",
    "CREATE TABLE guest (guest_id BIGSERIAL PRIMARY KEY, first_name TEXT NOT NULL, "
    "last_name TEXT NOT NULL, loyalty_tier_id INTEGER NOT NULL)",
    "CREATE TABLE booking (booking_id BIGSERIAL PRIMARY KEY, "
    "guest_id BIGINT NOT NULL REFERENCES guest(guest_id), "
    "reference_code TEXT NOT NULL UNIQUE, status_id INTEGER NOT NULL, nights INTEGER NOT NULL)",
    "CREATE INDEX idx_booking_guest_id ON booking (guest_id)",
    "CREATE INDEX idx_booking_guest_desc ON booking (guest_id, booking_id DESC)",
    "CREATE TABLE room_assignment (room_assignment_id BIGSERIAL PRIMARY KEY, "
    "booking_id BIGINT NOT NULL REFERENCES booking(booking_id), "
    "room_id BIGINT NOT NULL REFERENCES room(room_id), assigned_label TEXT NOT NULL)",
    "CREATE INDEX idx_room_assignment_booking_id ON room_assignment (booking_id)",
    "CREATE INDEX idx_room_assignment_room_id ON room_assignment (room_id)",
    "CREATE TABLE charge (charge_id BIGSERIAL PRIMARY KEY, "
    "booking_id BIGINT NOT NULL REFERENCES booking(booking_id), "
    "description TEXT NOT NULL, amount NUMERIC(12, 2) NOT NULL)",
    "CREATE INDEX idx_charge_booking_id ON charge (booking_id)",
    "CREATE TABLE payment (payment_id BIGSERIAL PRIMARY KEY, "
    "booking_id BIGINT NOT NULL REFERENCES booking(booking_id), "
    "payment_method_id INTEGER NOT NULL, amount NUMERIC(12, 2) NOT NULL)",
    "CREATE INDEX idx_payment_booking_id ON payment (booking_id)",
)


class IxRegion(TableBase, autodetect=False):
    table_name = "region"

    region_id: int | None = Field(default=None, primary_key=True)
    code: str = Field(unique=True)
    name: str


class IxDormitory(TableBase, autodetect=False):
    table_name = "dormitory"

    dormitory_id: int | None = Field(default=None, primary_key=True)
    region_id: int = Field(foreign_key="region.region_id", index=True)
    name: str


class IxRoom(TableBase, autodetect=False):
    table_name = "room"

    room_id: int | None = Field(default=None, primary_key=True)
    dormitory_id: int = Field(foreign_key="dormitory.dormitory_id", index=True)
    number: str
    floor: int


class IxGuest(TableBase, autodetect=False):
    table_name = "guest"

    guest_id: int | None = Field(default=None, primary_key=True)
    first_name: str
    last_name: str
    loyalty_tier_id: int


class IxBooking(TableBase, autodetect=False):
    table_name = "booking"

    booking_id: int | None = Field(default=None, primary_key=True)
    guest_id: int = Field(foreign_key="guest.guest_id", index=True)
    reference_code: str = Field(unique=True)
    status_id: int
    nights: int


class IxRoomAssignment(TableBase, autodetect=False):
    table_name = "room_assignment"

    room_assignment_id: int | None = Field(default=None, primary_key=True)
    booking_id: int = Field(foreign_key="booking.booking_id", index=True)
    room_id: int = Field(foreign_key="room.room_id", index=True)
    assigned_label: str


class IxStayCharge(TableBase, autodetect=False):
    table_name = "charge"

    charge_id: int | None = Field(default=None, primary_key=True)
    booking_id: int = Field(foreign_key="booking.booking_id", index=True)
    description: str
    amount: Decimal = Field(explicit_type=ColumnType.NUMERIC)


class IxPayment(TableBase, autodetect=False):
    table_name = "payment"

    payment_id: int | None = Field(default=None, primary_key=True)
    booking_id: int = Field(foreign_key="booking.booking_id", index=True)
    payment_method_id: int
    amount: Decimal = Field(explicit_type=ColumnType.NUMERIC)


@dataclass(frozen=True, kw_only=True, slots=True)
class _StayDormView:
    dormitory_id: int | None
    region_id: int
    name: str
    region: IxRegion


@dataclass(frozen=True, kw_only=True, slots=True)
class _StayRoomView:
    room_id: int | None
    dormitory_id: int
    number: str
    floor: int
    dormitory: _StayDormView


@dataclass(frozen=True, kw_only=True, slots=True)
class _StayAssignmentView:
    room_assignment_id: int | None
    booking_id: int
    room_id: int
    assigned_label: str
    room: _StayRoomView


@dataclass(frozen=True, kw_only=True, slots=True)
class _StayBookingView:
    booking_id: int | None
    guest_id: int
    reference_code: str
    status_id: int
    nights: int
    guest: IxGuest
    room_assignment: _StayAssignmentView
    charges: list[IxStayCharge]
    payments: list[IxPayment]


class IxStayMixin:
    _conn: DBConnection | None

    async def clear_stay_graph(self) -> None:
        assert self._conn is not None
        async with self._conn.transaction():
            for cls in (
                IxPayment,
                IxStayCharge,
                IxRoomAssignment,
                IxBooking,
                IxGuest,
                IxRoom,
                IxDormitory,
                IxRegion,
            ):
                await self._conn.exec(delete(cls))

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        assert self._conn is not None
        async with self._conn.transaction():
            regions = [IxRegion(code=r.code, name=r.name) for r in dataset.regions]
            await self._conn.insert(regions)
            reg_ids = [int(r.region_id or 0) for r in regions]

            dorms = [
                IxDormitory(region_id=reg_ids[d.region_idx], name=d.name)
                for d in dataset.dormitories
            ]
            await self._conn.insert(dorms)
            dorm_ids = [int(d.dormitory_id or 0) for d in dorms]

            rooms = [
                IxRoom(dormitory_id=dorm_ids[r.dormitory_idx], number=r.number, floor=r.floor)
                for r in dataset.rooms
            ]
            await self._conn.insert(rooms)
            room_ids = [int(r.room_id or 0) for r in rooms]

            guests = [
                IxGuest(
                    first_name=g.first_name,
                    last_name=g.last_name,
                    loyalty_tier_id=g.loyalty_tier_id,
                )
                for g in dataset.guests
            ]
            await self._conn.insert(guests)
            guest_ids = [int(g.guest_id or 0) for g in guests]

            bookings = [
                IxBooking(
                    guest_id=guest_ids[b.guest_idx],
                    reference_code=b.reference_code,
                    status_id=b.status_id,
                    nights=b.nights,
                )
                for b in dataset.bookings
            ]
            await self._conn.insert(bookings)
            bk_ids = [int(b.booking_id or 0) for b in bookings]

            await self._conn.insert(
                [
                    IxRoomAssignment(
                        booking_id=bk_ids[a.booking_idx],
                        room_id=room_ids[a.room_idx],
                        assigned_label=a.assigned_label,
                    )
                    for a in dataset.assignments
                ]
            )
            await self._conn.insert(
                [
                    IxStayCharge(
                        booking_id=bk_ids[c.booking_idx],
                        description=c.description,
                        amount=c.amount,
                    )
                    for c in dataset.charges
                ]
            )
            await self._conn.insert(
                [
                    IxPayment(
                        booking_id=bk_ids[p.booking_idx],
                        payment_method_id=p.payment_method_id,
                        amount=p.amount,
                    )
                    for p in dataset.payments
                ]
            )

    async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
        assert self._conn is not None
        rows = await self._conn.exec(
            select((IxBooking, IxGuest, IxRoomAssignment, IxRoom, IxDormitory, IxRegion))
            .join(IxGuest, IxGuest.guest_id == IxBooking.guest_id)
            .join(IxRoomAssignment, IxRoomAssignment.booking_id == IxBooking.booking_id)
            .join(IxRoom, IxRoom.room_id == IxRoomAssignment.room_id)
            .join(IxDormitory, IxDormitory.dormitory_id == IxRoom.dormitory_id)
            .join(IxRegion, IxRegion.region_id == IxDormitory.region_id)
            .where(
                IxBooking.status_id == int(BookingStatus.CONFIRMED),
                IxRegion.code.in_(list(region_codes)),
            )
            .order_by(IxBooking.booking_id)
        )
        if not rows:
            return []
        bk_ids = [int(bk.booking_id or 0) for bk, *_ in rows]
        charges = await self._conn.exec(
            select(IxStayCharge)
            .where(IxStayCharge.booking_id.in_(bk_ids))
            .order_by(IxStayCharge.charge_id)
        )
        payments = await self._conn.exec(
            select(IxPayment).where(IxPayment.booking_id.in_(bk_ids)).order_by(IxPayment.payment_id)
        )
        ch_map: dict[int, list[IxStayCharge]] = {}
        for ch in charges:
            ch_map.setdefault(ch.booking_id, []).append(ch)
        pm_map: dict[int, list[IxPayment]] = {}
        for pm in payments:
            pm_map.setdefault(pm.booking_id, []).append(pm)

        out: list[_StayBookingView] = []
        for bk, guest, asn, room, dorm, region in rows:
            bid = int(bk.booking_id or 0)
            dorm_v = _StayDormView(
                dormitory_id=dorm.dormitory_id,
                region_id=dorm.region_id,
                name=dorm.name,
                region=region,
            )
            room_v = _StayRoomView(
                room_id=room.room_id,
                dormitory_id=room.dormitory_id,
                number=room.number,
                floor=room.floor,
                dormitory=dorm_v,
            )
            asn_v = _StayAssignmentView(
                room_assignment_id=asn.room_assignment_id,
                booking_id=asn.booking_id,
                room_id=asn.room_id,
                assigned_label=asn.assigned_label,
                room=room_v,
            )
            out.append(
                _StayBookingView(
                    booking_id=bk.booking_id,
                    guest_id=bk.guest_id,
                    reference_code=bk.reference_code,
                    status_id=bk.status_id,
                    nights=bk.nights,
                    guest=guest,
                    room_assignment=asn_v,
                    charges=ch_map.get(bid, []),
                    payments=pm_map.get(bid, []),
                )
            )
        return out

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        assert self._conn is not None
        rows = await self._conn.exec(
            select(IxGuest.guest_id).order_by(IxGuest.guest_id).limit(limit)
        )
        return [int(v) for v in rows if v is not None]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        assert self._conn is not None
        out: list[str] = []
        for gid in ids:
            row = await self._conn.get(IxGuest, gid)
            assert row is not None
            out.append(f"{row.first_name} {row.last_name}")
        return out
