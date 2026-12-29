"""Workload 11 (8-table Dormitory Stay Graph) models and eager-load mixin for SQLAlchemy 2."""

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    any_,
    bindparam,
    desc,
    insert,
    select,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    joinedload,
    mapped_column,
    relationship,
    selectinload,
)

from bench.stay_graph import BookingStatus, StayGraphDataset


class StaySaBase(DeclarativeBase):
    pass


class SaRegion(StaySaBase):
    __tablename__ = "region"

    region_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)


class SaDormitory(StaySaBase):
    __tablename__ = "dormitory"

    dormitory_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    region_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("region.region_id"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    region: Mapped[SaRegion] = relationship()


class SaRoom(StaySaBase):
    __tablename__ = "room"

    room_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    dormitory_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("dormitory.dormitory_id"), index=True, nullable=False
    )
    number: Mapped[str] = mapped_column(Text, nullable=False)
    floor: Mapped[int] = mapped_column(Integer, nullable=False)
    dormitory: Mapped[SaDormitory] = relationship()


class SaGuest(StaySaBase):
    __tablename__ = "guest"

    guest_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    first_name: Mapped[str] = mapped_column(Text, nullable=False)
    last_name: Mapped[str] = mapped_column(Text, nullable=False)
    loyalty_tier_id: Mapped[int] = mapped_column(Integer, nullable=False)
    bookings: Mapped[list[SaBooking]] = relationship(back_populates="guest")


class SaRoomAssignment(StaySaBase):
    __tablename__ = "room_assignment"

    room_assignment_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    booking_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("booking.booking_id"), index=True, nullable=False
    )
    room_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("room.room_id"), index=True, nullable=False
    )
    assigned_label: Mapped[str] = mapped_column(Text, nullable=False)
    room: Mapped[SaRoom] = relationship()


class SaCharge(StaySaBase):
    __tablename__ = "charge"

    charge_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    booking_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("booking.booking_id"), index=True, nullable=False
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)


class SaPayment(StaySaBase):
    __tablename__ = "payment"

    payment_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    booking_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("booking.booking_id"), index=True, nullable=False
    )
    payment_method_id: Mapped[int] = mapped_column(Integer, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)


class SaBooking(StaySaBase):
    __tablename__ = "booking"
    __table_args__ = (Index("idx_sa_booking_guest_desc", "guest_id", desc("booking_id")),)

    booking_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    guest_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("guest.guest_id"), index=True, nullable=False
    )
    reference_code: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    status_id: Mapped[int] = mapped_column(Integer, nullable=False)
    nights: Mapped[int] = mapped_column(Integer, nullable=False)
    guest: Mapped[SaGuest] = relationship(back_populates="bookings")
    room_assignment: Mapped[SaRoomAssignment] = relationship(uselist=False)
    charges: Mapped[list[SaCharge]] = relationship()
    payments: Mapped[list[SaPayment]] = relationship()
    companions: Mapped[list[SaGuest]] = relationship(secondary="booking_companion")


class SaStayMixin:
    _session_factory: Any
    _autocommit_session_factory: Any
    _stay_guest_cls = SaGuest
    _stay_clear_order = (
        SaPayment,
        SaCharge,
        SaRoomAssignment,
        SaBooking,
        SaGuest,
        SaRoom,
        SaDormitory,
        SaRegion,
    )

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            reg_ids = list(
                (
                    await s.scalars(
                        insert(SaRegion).returning(SaRegion.region_id),
                        [{"code": r.code, "name": r.name} for r in dataset.regions],
                    )
                ).all()
            )
            dorm_ids = list(
                (
                    await s.scalars(
                        insert(SaDormitory).returning(SaDormitory.dormitory_id),
                        [
                            {"region_id": reg_ids[d.region_idx], "name": d.name}
                            for d in dataset.dormitories
                        ],
                    )
                ).all()
            )
            room_ids = list(
                (
                    await s.scalars(
                        insert(SaRoom).returning(SaRoom.room_id),
                        [
                            {
                                "dormitory_id": dorm_ids[r.dormitory_idx],
                                "number": r.number,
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
                        insert(SaGuest).returning(SaGuest.guest_id),
                        [
                            {
                                "first_name": g.first_name,
                                "last_name": g.last_name,
                                "loyalty_tier_id": g.loyalty_tier_id,
                            }
                            for g in dataset.guests
                        ],
                    )
                ).all()
            )
            bk_ids = list(
                (
                    await s.scalars(
                        insert(SaBooking).returning(SaBooking.booking_id),
                        [
                            {
                                "guest_id": guest_ids[b.guest_idx],
                                "reference_code": b.reference_code,
                                "status_id": b.status_id,
                                "nights": b.nights,
                            }
                            for b in dataset.bookings
                        ],
                    )
                ).all()
            )
            await s.execute(
                insert(SaRoomAssignment),
                [
                    {
                        "booking_id": bk_ids[a.booking_idx],
                        "room_id": room_ids[a.room_idx],
                        "assigned_label": a.assigned_label,
                    }
                    for a in dataset.assignments
                ],
            )
            await s.execute(
                insert(SaCharge),
                [
                    {
                        "booking_id": bk_ids[c.booking_idx],
                        "description": c.description,
                        "amount": c.amount,
                    }
                    for c in dataset.charges
                ],
            )
            await s.execute(
                insert(SaPayment),
                [
                    {
                        "booking_id": bk_ids[p.booking_idx],
                        "payment_method_id": p.payment_method_id,
                        "amount": p.amount,
                    }
                    for p in dataset.payments
                ],
            )

    async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
        assert self._autocommit_session_factory is not None
        stmt = (
            select(SaBooking)
            .join(SaBooking.room_assignment)
            .join(SaRoomAssignment.room)
            .join(SaRoom.dormitory)
            .join(SaDormitory.region)
            .where(
                SaBooking.status_id == int(BookingStatus.CONFIRMED),
                SaRegion.code == any_(bindparam("region_codes", type_=ARRAY(Text))),
            )
            .options(
                joinedload(SaBooking.guest),
                joinedload(SaBooking.room_assignment)
                .joinedload(SaRoomAssignment.room)
                .joinedload(SaRoom.dormitory)
                .joinedload(SaDormitory.region),
                selectinload(SaBooking.charges),
                selectinload(SaBooking.payments),
            )
            .order_by(SaBooking.booking_id)
        )
        async with self._autocommit_session_factory() as s:
            return list(
                (await s.scalars(stmt, {"region_codes": list(region_codes)})).unique().all()
            )

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        assert self._autocommit_session_factory is not None
        stmt = select(SaGuest.guest_id).order_by(SaGuest.guest_id).limit(limit)
        async with self._autocommit_session_factory() as s:
            return list((await s.scalars(stmt)).all())
