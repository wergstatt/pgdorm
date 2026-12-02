"""Workload 11 (7-table Stay Graph) models and joinedload/selectinload mixin for SQLModel."""

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, Column, ForeignKey, Numeric, delete, insert
from sqlalchemy.orm import joinedload, selectinload
from sqlmodel import Field, Relationship, SQLModel, col, select

from bench.stay_graph import StayGraphDataset


class StaySmBase(SQLModel):
    pass


class SmStayRegion(StaySmBase, table=True):
    __tablename__ = "stay_region"

    stay_region_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    code: str = Field(unique=True)
    name: str


class SmStayDormitory(StaySmBase, table=True):
    __tablename__ = "stay_dormitory"

    stay_dormitory_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    stay_region_id: int = Field(
        sa_column=Column(
            BigInteger, ForeignKey("stay_region.stay_region_id"), index=True, nullable=False
        )
    )
    name: str
    region: SmStayRegion = Relationship()


class SmStayRoom(StaySmBase, table=True):
    __tablename__ = "stay_room"

    stay_room_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    stay_dormitory_id: int = Field(
        sa_column=Column(
            BigInteger, ForeignKey("stay_dormitory.stay_dormitory_id"), index=True, nullable=False
        )
    )
    room_number: str
    floor: int
    dormitory: SmStayDormitory = Relationship()


class SmStayRoomAssignment(StaySmBase, table=True):
    __tablename__ = "stay_room_assignment"

    stay_room_assignment_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    stay_room_id: int = Field(
        sa_column=Column(
            BigInteger, ForeignKey("stay_room.stay_room_id"), index=True, nullable=False
        )
    )
    assigned_label: str
    room: SmStayRoom = Relationship()


class SmStayGuest(StaySmBase, table=True):
    __tablename__ = "stay_guest"

    stay_guest_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    name: str
    tier: str


class SmStayCharge(StaySmBase, table=True):
    __tablename__ = "stay_charge"

    stay_charge_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    stay_booking_id: int = Field(
        sa_column=Column(
            BigInteger, ForeignKey("stay_booking.stay_booking_id"), index=True, nullable=False
        )
    )
    description: str
    amount_eur: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))


class SmStayPayment(StaySmBase, table=True):
    __tablename__ = "stay_payment"

    stay_payment_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    stay_booking_id: int = Field(
        sa_column=Column(
            BigInteger, ForeignKey("stay_booking.stay_booking_id"), index=True, nullable=False
        )
    )
    method: str
    paid_eur: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))


class SmStayBooking(StaySmBase, table=True):
    __tablename__ = "stay_booking"

    stay_booking_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    stay_guest_id: int = Field(
        sa_column=Column(
            BigInteger, ForeignKey("stay_guest.stay_guest_id"), index=True, nullable=False
        )
    )
    stay_room_assignment_id: int = Field(
        sa_column=Column(
            BigInteger,
            ForeignKey("stay_room_assignment.stay_room_assignment_id"),
            index=True,
            nullable=False,
        )
    )
    reference_code: str = Field(unique=True)
    status: str
    nights: int
    guest: SmStayGuest = Relationship()
    room_assignment: SmStayRoomAssignment = Relationship()
    charges: list[SmStayCharge] = Relationship()
    payments: list[SmStayPayment] = Relationship()


class SmStayMixin:
    _session_factory: Any

    async def clear_stay_graph(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            for cls in (
                SmStayPayment,
                SmStayCharge,
                SmStayBooking,
                SmStayRoomAssignment,
                SmStayGuest,
                SmStayRoom,
                SmStayDormitory,
                SmStayRegion,
            ):
                await s.execute(delete(cls))

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            reg_ids = list(
                (
                    await s.scalars(
                        insert(SmStayRegion).returning(col(SmStayRegion.stay_region_id)),
                        [{"code": r.code, "name": r.name} for r in dataset.regions],
                    )
                ).all()
            )
            dorm_ids = list(
                (
                    await s.scalars(
                        insert(SmStayDormitory).returning(col(SmStayDormitory.stay_dormitory_id)),
                        [
                            {"stay_region_id": reg_ids[d.region_idx], "name": d.name}
                            for d in dataset.dormitories
                        ],
                    )
                ).all()
            )
            room_ids = list(
                (
                    await s.scalars(
                        insert(SmStayRoom).returning(col(SmStayRoom.stay_room_id)),
                        [
                            {
                                "stay_dormitory_id": dorm_ids[r.dormitory_idx],
                                "room_number": r.room_number,
                                "floor": r.floor,
                            }
                            for r in dataset.rooms
                        ],
                    )
                ).all()
            )
            guest_ids = list(
                (
                    await s.scalars(
                        insert(SmStayGuest).returning(col(SmStayGuest.stay_guest_id)),
                        [{"name": g.name, "tier": g.tier} for g in dataset.guests],
                    )
                ).all()
            )
            asn_ids = list(
                (
                    await s.scalars(
                        insert(SmStayRoomAssignment).returning(
                            col(SmStayRoomAssignment.stay_room_assignment_id)
                        ),
                        [
                            {
                                "stay_room_id": room_ids[a.room_idx],
                                "assigned_label": a.assigned_label,
                            }
                            for a in dataset.assignments
                        ],
                    )
                ).all()
            )
            bk_ids = list(
                (
                    await s.scalars(
                        insert(SmStayBooking).returning(col(SmStayBooking.stay_booking_id)),
                        [
                            {
                                "stay_guest_id": guest_ids[b.guest_idx],
                                "stay_room_assignment_id": asn_ids[b.assignment_idx],
                                "reference_code": b.reference_code,
                                "status": b.status,
                                "nights": b.nights,
                            }
                            for b in dataset.bookings
                        ],
                    )
                ).all()
            )
            await s.execute(
                insert(SmStayCharge),
                [
                    {
                        "stay_booking_id": bk_ids[c.booking_idx],
                        "description": c.description,
                        "amount_eur": c.amount_eur,
                    }
                    for c in dataset.charges
                ],
            )
            await s.execute(
                insert(SmStayPayment),
                [
                    {
                        "stay_booking_id": bk_ids[p.booking_idx],
                        "method": p.method,
                        "paid_eur": p.paid_eur,
                    }
                    for p in dataset.payments
                ],
            )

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

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        assert self._session_factory is not None
        stmt = (
            select(SmStayGuest.stay_guest_id).order_by(col(SmStayGuest.stay_guest_id)).limit(limit)
        )
        async with self._session_factory() as s:
            return [int(v) for v in (await s.exec(stmt)).all() if v is not None]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        assert self._session_factory is not None
        out: list[str] = []
        async with self._session_factory() as s:
            for gid in ids:
                row = await s.get(SmStayGuest, gid)
                assert row is not None
                out.append(row.name)
        return out

    async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
        assert self._session_factory is not None
        out: list[str] = []
        kept: list[SmStayGuest] = []
        async with self._session_factory() as s:
            for _layer in range(3):
                for gid in ids:
                    row = await s.get(SmStayGuest, gid)
                    assert row is not None
                    kept.append(row)
                    out.append(row.name)
        return out
