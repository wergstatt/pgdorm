"""Workload 11 (8-table Dormitory Stay Graph) models and eager-load mixin for SQLModel."""

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, Column, ForeignKey, Numeric, delete, insert
from sqlalchemy.orm import joinedload, selectinload
from sqlmodel import Field, Relationship, SQLModel, col, select

from bench.stay_graph import BookingStatus, StayGraphDataset


class StaySmBase(SQLModel):
    pass


class SmRegion(StaySmBase, table=True):
    __tablename__ = "region"

    region_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    code: str = Field(unique=True)
    name: str


class SmDormitory(StaySmBase, table=True):
    __tablename__ = "dormitory"

    dormitory_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    region_id: int = Field(
        sa_column=Column(BigInteger, ForeignKey("region.region_id"), index=True, nullable=False)
    )
    name: str
    region: SmRegion = Relationship()


class SmRoom(StaySmBase, table=True):
    __tablename__ = "room"

    room_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    dormitory_id: int = Field(
        sa_column=Column(
            BigInteger, ForeignKey("dormitory.dormitory_id"), index=True, nullable=False
        )
    )
    number: str
    floor: int
    dormitory: SmDormitory = Relationship()


class SmGuest(StaySmBase, table=True):
    __tablename__ = "guest"

    guest_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    first_name: str
    last_name: str
    loyalty_tier_id: int


class SmRoomAssignment(StaySmBase, table=True):
    __tablename__ = "room_assignment"

    room_assignment_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    booking_id: int = Field(
        sa_column=Column(BigInteger, ForeignKey("booking.booking_id"), index=True, nullable=False)
    )
    room_id: int = Field(
        sa_column=Column(BigInteger, ForeignKey("room.room_id"), index=True, nullable=False)
    )
    assigned_label: str
    room: SmRoom = Relationship()


class SmCharge(StaySmBase, table=True):
    __tablename__ = "charge"

    charge_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    booking_id: int = Field(
        sa_column=Column(BigInteger, ForeignKey("booking.booking_id"), index=True, nullable=False)
    )
    description: str
    amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))


class SmPayment(StaySmBase, table=True):
    __tablename__ = "payment"

    payment_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    booking_id: int = Field(
        sa_column=Column(BigInteger, ForeignKey("booking.booking_id"), index=True, nullable=False)
    )
    payment_method_id: int
    amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))


class SmBooking(StaySmBase, table=True):
    __tablename__ = "booking"

    booking_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    guest_id: int = Field(
        sa_column=Column(BigInteger, ForeignKey("guest.guest_id"), index=True, nullable=False)
    )
    reference_code: str = Field(unique=True)
    status_id: int
    nights: int
    guest: SmGuest = Relationship()
    room_assignment: SmRoomAssignment = Relationship(sa_relationship_kwargs={"uselist": False})
    charges: list[SmCharge] = Relationship()
    payments: list[SmPayment] = Relationship()


class SmStayMixin:
    _session_factory: Any

    async def clear_stay_graph(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            for cls in (
                SmPayment,
                SmCharge,
                SmRoomAssignment,
                SmBooking,
                SmGuest,
                SmRoom,
                SmDormitory,
                SmRegion,
            ):
                await s.execute(delete(cls))

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            reg_ids = list(
                (
                    await s.scalars(
                        insert(SmRegion).returning(col(SmRegion.region_id)),
                        [{"code": r.code, "name": r.name} for r in dataset.regions],
                    )
                ).all()
            )
            dorm_ids = list(
                (
                    await s.scalars(
                        insert(SmDormitory).returning(col(SmDormitory.dormitory_id)),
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
                        insert(SmRoom).returning(col(SmRoom.room_id)),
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
                        insert(SmGuest).returning(col(SmGuest.guest_id)),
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
                        insert(SmBooking).returning(col(SmBooking.booking_id)),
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
                insert(SmRoomAssignment),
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
                insert(SmCharge),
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
                insert(SmPayment),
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
        assert self._session_factory is not None
        stmt = (
            select(SmBooking)
            .join(SmRoomAssignment)
            .join(SmRoom)
            .join(SmDormitory)
            .join(SmRegion)
            .where(
                SmBooking.status_id == int(BookingStatus.CONFIRMED),
                col(SmRegion.code).in_(region_codes),
            )
            .options(
                joinedload(SmBooking.guest),  # type: ignore[arg-type]
                joinedload(SmBooking.room_assignment)  # type: ignore[arg-type]
                .joinedload(SmRoomAssignment.room)  # type: ignore[arg-type]
                .joinedload(SmRoom.dormitory)  # type: ignore[arg-type]
                .joinedload(SmDormitory.region),  # type: ignore[arg-type]
                selectinload(SmBooking.charges),  # type: ignore[arg-type]
                selectinload(SmBooking.payments),  # type: ignore[arg-type]
            )
            .order_by(col(SmBooking.booking_id))
        )
        async with self._session_factory() as s:
            return list((await s.exec(stmt)).unique().all())

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        assert self._session_factory is not None
        stmt = select(SmGuest.guest_id).order_by(col(SmGuest.guest_id)).limit(limit)
        async with self._session_factory() as s:
            return [int(v) for v in (await s.exec(stmt)).all() if v is not None]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        assert self._session_factory is not None
        out: list[str] = []
        async with self._session_factory() as s:
            for gid in ids:
                row = await s.get(SmGuest, gid)
                assert row is not None
                out.append(f"{row.first_name} {row.last_name}")
        return out

    async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
        assert self._session_factory is not None
        out: list[str] = []
        kept: list[SmGuest] = []
        async with self._session_factory() as s:
            for _layer in range(3):
                for gid in ids:
                    row = await s.get(SmGuest, gid)
                    assert row is not None
                    kept.append(row)
                    out.append(f"{row.first_name} {row.last_name}")
        return out
