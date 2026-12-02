"""Workload 11 (7-table Stay Graph) models and joinedload/selectinload mixin for SQLAlchemy 2."""

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, Integer, Numeric, Text, delete, insert, select
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    joinedload,
    mapped_column,
    relationship,
    selectinload,
)

from bench.stay_graph import StayGraphDataset


class StaySaBase(DeclarativeBase):
    pass


class SaStayRegion(StaySaBase):
    __tablename__ = "stay_region"

    stay_region_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)


class SaStayDormitory(StaySaBase):
    __tablename__ = "stay_dormitory"

    stay_dormitory_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    stay_region_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("stay_region.stay_region_id"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    region: Mapped[SaStayRegion] = relationship()


class SaStayRoom(StaySaBase):
    __tablename__ = "stay_room"

    stay_room_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    stay_dormitory_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("stay_dormitory.stay_dormitory_id"), index=True, nullable=False
    )
    room_number: Mapped[str] = mapped_column(Text, nullable=False)
    floor: Mapped[int] = mapped_column(Integer, nullable=False)
    dormitory: Mapped[SaStayDormitory] = relationship()


class SaStayRoomAssignment(StaySaBase):
    __tablename__ = "stay_room_assignment"

    stay_room_assignment_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    stay_room_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("stay_room.stay_room_id"), index=True, nullable=False
    )
    assigned_label: Mapped[str] = mapped_column(Text, nullable=False)
    room: Mapped[SaStayRoom] = relationship()


class SaStayGuest(StaySaBase):
    __tablename__ = "stay_guest"

    stay_guest_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    tier: Mapped[str] = mapped_column(Text, nullable=False)


class SaStayCharge(StaySaBase):
    __tablename__ = "stay_charge"

    stay_charge_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    stay_booking_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("stay_booking.stay_booking_id"), index=True, nullable=False
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    amount_eur: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)


class SaStayPayment(StaySaBase):
    __tablename__ = "stay_payment"

    stay_payment_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    stay_booking_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("stay_booking.stay_booking_id"), index=True, nullable=False
    )
    method: Mapped[str] = mapped_column(Text, nullable=False)
    paid_eur: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)


class SaStayBooking(StaySaBase):
    __tablename__ = "stay_booking"

    stay_booking_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    stay_guest_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("stay_guest.stay_guest_id"), index=True, nullable=False
    )
    stay_room_assignment_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("stay_room_assignment.stay_room_assignment_id"),
        index=True,
        nullable=False,
    )
    reference_code: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    nights: Mapped[int] = mapped_column(Integer, nullable=False)
    guest: Mapped[SaStayGuest] = relationship()
    room_assignment: Mapped[SaStayRoomAssignment] = relationship()
    charges: Mapped[list[SaStayCharge]] = relationship()
    payments: Mapped[list[SaStayPayment]] = relationship()


class SaStayMixin:
    _session_factory: Any

    async def clear_stay_graph(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            for cls in (
                SaStayPayment,
                SaStayCharge,
                SaStayBooking,
                SaStayRoomAssignment,
                SaStayGuest,
                SaStayRoom,
                SaStayDormitory,
                SaStayRegion,
            ):
                await s.execute(delete(cls))

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            reg_ids = list(
                (
                    await s.scalars(
                        insert(SaStayRegion).returning(SaStayRegion.stay_region_id),
                        [{"code": r.code, "name": r.name} for r in dataset.regions],
                    )
                ).all()
            )
            dorm_ids = list(
                (
                    await s.scalars(
                        insert(SaStayDormitory).returning(SaStayDormitory.stay_dormitory_id),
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
                        insert(SaStayRoom).returning(SaStayRoom.stay_room_id),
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
                        insert(SaStayGuest).returning(SaStayGuest.stay_guest_id),
                        [{"name": g.name, "tier": g.tier} for g in dataset.guests],
                    )
                ).all()
            )
            asn_ids = list(
                (
                    await s.scalars(
                        insert(SaStayRoomAssignment).returning(
                            SaStayRoomAssignment.stay_room_assignment_id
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
                        insert(SaStayBooking).returning(SaStayBooking.stay_booking_id),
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
                insert(SaStayCharge),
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
                insert(SaStayPayment),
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
            select(SaStayBooking)
            .join(SaStayBooking.room_assignment)
            .join(SaStayRoomAssignment.room)
            .join(SaStayRoom.dormitory)
            .join(SaStayDormitory.region)
            .where(SaStayBooking.status == "active", SaStayRegion.code.in_(region_codes))
            .options(
                joinedload(SaStayBooking.guest),
                joinedload(SaStayBooking.room_assignment)
                .joinedload(SaStayRoomAssignment.room)
                .joinedload(SaStayRoom.dormitory)
                .joinedload(SaStayDormitory.region),
                selectinload(SaStayBooking.charges),
                selectinload(SaStayBooking.payments),
            )
            .order_by(SaStayBooking.stay_booking_id)
        )
        async with self._session_factory() as s:
            return list((await s.scalars(stmt)).unique().all())

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        assert self._session_factory is not None
        stmt = select(SaStayGuest.stay_guest_id).order_by(SaStayGuest.stay_guest_id).limit(limit)
        async with self._session_factory() as s:
            return list((await s.scalars(stmt)).all())

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        assert self._session_factory is not None
        out: list[str] = []
        async with self._session_factory() as s:
            for gid in ids:
                row = await s.get(SaStayGuest, gid)
                assert row is not None
                out.append(row.name)
        return out

    async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
        assert self._session_factory is not None
        out: list[str] = []
        kept: list[SaStayGuest] = []
        async with self._session_factory() as s:
            for _layer in range(3):
                for gid in ids:
                    row = await s.get(SaStayGuest, gid)
                    assert row is not None
                    kept.append(row)
                    out.append(row.name)
        return out
