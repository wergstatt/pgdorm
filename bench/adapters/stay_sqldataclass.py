"""Workload 11 (8-table Dormitory Stay Graph) models and Core-load mixin for SQLDataclass."""

import annotationlib
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Index,
    Numeric,
    Text,
    bindparam,
    delete,
    desc,
    insert,
    select,
)
from sqldataclass import Field, SQLDataclass
from sqldataclass.model import SQLDataclassMeta
from sqldataclass.query import row_dicts

from bench.stay_graph import BookingStatus, StayGraphDataset


def load_sdc_rows[T](result: Any, cls: type[T]) -> list[T]:
    """Hydrate rows via row_dicts + Pydantic validate_python (skips RowMapping & __init__)."""
    validator_cls: Any = cls
    validate = validator_cls.__pydantic_validator__.validate_python
    return [validate(row) for row in row_dicts(result)]


def load_sdc_one[T](result: Any, cls: type[T]) -> T:
    """Hydrate a single row without constructing a SQLAlchemy RowMapping view."""
    keys = tuple(result.keys())
    validator_cls: Any = cls
    validate = validator_cls.__pydantic_validator__.validate_python
    return validate(dict(zip(keys, result.one(), strict=True)))


@asynccontextmanager
async def autocommit_conn(engine: Any) -> AsyncIterator[Any]:
    """Yield a connection in AUTOCOMMIT mode so single-statement ops avoid BEGIN/ROLLBACK."""
    async with engine.connect() as conn:
        yield await conn.execution_options(isolation_level="AUTOCOMMIT")


class _Py315SdcMeta(SQLDataclassMeta):
    """Bridge Python 3.15 PEP 649 `__annotate_func__` for sqldataclass 0.4.x."""

    def __new__(
        mcs,
        name: str,
        bases: tuple[type, ...],
        namespace: dict[str, Any],
        **kwargs: Any,
    ) -> type:
        fn = namespace.get("__annotate_func__") or namespace.get("__annotate__")
        if "__annotations__" not in namespace and callable(fn):
            namespace["__annotations__"] = fn(annotationlib.Format.VALUE)
        return super().__new__(mcs, name, bases, namespace, **kwargs)


class SdcBase(SQLDataclass, metaclass=_Py315SdcMeta):
    pass


class SdcRegion(SdcBase, table=True):
    __tablename__ = "region"

    region_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    code: str = Field(unique=True)
    name: str


class SdcDormitory(SdcBase, table=True):
    __tablename__ = "dormitory"

    dormitory_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    region_id: int = Field(foreign_key="region.region_id", index=True, sa_type=BigInteger)
    name: str


class SdcRoom(SdcBase, table=True):
    __tablename__ = "room"

    room_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    dormitory_id: int = Field(foreign_key="dormitory.dormitory_id", index=True, sa_type=BigInteger)
    number: str
    floor: int


class SdcGuest(SdcBase, table=True):
    __tablename__ = "guest"

    guest_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    first_name: str
    last_name: str
    loyalty_tier_id: int


class SdcBooking(SdcBase, table=True):
    __tablename__ = "booking"
    __table_args__ = (Index("idx_sdc_booking_guest_desc", "guest_id", desc("booking_id")),)

    booking_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    guest_id: int = Field(foreign_key="guest.guest_id", index=True, sa_type=BigInteger)
    reference_code: str = Field(unique=True)
    status_id: int
    nights: int


class SdcRoomAssignment(SdcBase, table=True):
    __tablename__ = "room_assignment"

    room_assignment_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    booking_id: int = Field(foreign_key="booking.booking_id", index=True, sa_type=BigInteger)
    room_id: int = Field(foreign_key="room.room_id", index=True, sa_type=BigInteger)
    assigned_label: str


class SdcCharge(SdcBase, table=True):
    __tablename__ = "charge"

    charge_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    booking_id: int = Field(foreign_key="booking.booking_id", index=True, sa_type=BigInteger)
    description: str
    amount: Decimal = Field(sa_type=Numeric(12, 2))


class SdcPayment(SdcBase, table=True):
    __tablename__ = "payment"

    payment_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    booking_id: int = Field(foreign_key="booking.booking_id", index=True, sa_type=BigInteger)
    payment_method_id: int
    amount: Decimal = Field(sa_type=Numeric(12, 2))


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormNode:
    dormitory_id: int | None
    region_id: int
    name: str
    region: SdcRegion


@dataclass(frozen=True, kw_only=True, slots=True)
class _RoomNode:
    room_id: int | None
    dormitory_id: int
    number: str
    floor: int
    dormitory: _DormNode


@dataclass(frozen=True, kw_only=True, slots=True)
class _AssignNode:
    room_assignment_id: int | None
    booking_id: int
    room_id: int
    assigned_label: str
    room: _RoomNode


@dataclass(frozen=True, kw_only=True, slots=True)
class _StayNode:
    booking_id: int | None
    guest_id: int
    reference_code: str
    status_id: int
    nights: int
    guest: SdcGuest
    room_assignment: _AssignNode
    charges: list[SdcCharge]
    payments: list[SdcPayment]


def _stay_chain_stmt() -> Any:
    tb, tg, ta, tr, td, treg = (
        SdcBooking.__table__,
        SdcGuest.__table__,
        SdcRoomAssignment.__table__,
        SdcRoom.__table__,
        SdcDormitory.__table__,
        SdcRegion.__table__,
    )
    return (
        select(
            tb.c.booking_id,
            tb.c.guest_id,
            tb.c.reference_code,
            tb.c.status_id,
            tb.c.nights,
            tg.c.first_name,
            tg.c.last_name,
            tg.c.loyalty_tier_id,
            ta.c.room_assignment_id,
            ta.c.room_id,
            ta.c.assigned_label,
            tr.c.dormitory_id,
            tr.c.number,
            tr.c.floor,
            td.c.region_id,
            td.c.name.label("dorm_name"),
            treg.c.code.label("region_code"),
            treg.c.name.label("region_name"),
        )
        .join(tg, tg.c.guest_id == tb.c.guest_id)
        .join(ta, ta.c.booking_id == tb.c.booking_id)
        .join(tr, tr.c.room_id == ta.c.room_id)
        .join(td, td.c.dormitory_id == tr.c.dormitory_id)
        .join(treg, treg.c.region_id == td.c.region_id)
        .where(
            treg.c.code == bindparam("region_codes", type_=ARRAY(Text)).any_(),
            tb.c.status_id == int(BookingStatus.CONFIRMED),
        )
        .order_by(tb.c.booking_id)
    )


class SdcStayMixin:
    _engine: Any

    async def clear_stay_graph(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            for cls in (
                SdcPayment,
                SdcCharge,
                SdcRoomAssignment,
                SdcBooking,
                SdcGuest,
                SdcRoom,
                SdcDormitory,
                SdcRegion,
            ):
                await conn.execute(delete(cls.__table__))

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            reg_ids = (
                await conn.scalars(
                    insert(SdcRegion.__table__).returning(SdcRegion.__table__.c.region_id),
                    [{"code": r.code, "name": r.name} for r in dataset.regions],
                )
            ).all()
            dorm_ids = (
                await conn.scalars(
                    insert(SdcDormitory.__table__).returning(SdcDormitory.__table__.c.dormitory_id),
                    [
                        {"region_id": reg_ids[d.region_idx], "name": d.name}
                        for d in dataset.dormitories
                    ],
                )
            ).all()
            room_ids = (
                await conn.scalars(
                    insert(SdcRoom.__table__).returning(SdcRoom.__table__.c.room_id),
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
            guest_ids = (
                await conn.scalars(
                    insert(SdcGuest.__table__).returning(SdcGuest.__table__.c.guest_id),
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
            bk_ids = (
                await conn.scalars(
                    insert(SdcBooking.__table__).returning(SdcBooking.__table__.c.booking_id),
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
            await conn.execute(
                insert(SdcRoomAssignment.__table__),
                [
                    {
                        "booking_id": bk_ids[a.booking_idx],
                        "room_id": room_ids[a.room_idx],
                        "assigned_label": a.assigned_label,
                    }
                    for a in dataset.assignments
                ],
            )
            if dataset.charges:
                await conn.execute(
                    insert(SdcCharge.__table__),
                    [
                        {
                            "booking_id": bk_ids[c.booking_idx],
                            "description": c.description,
                            "amount": c.amount,
                        }
                        for c in dataset.charges
                    ],
                )
            if dataset.payments:
                await conn.execute(
                    insert(SdcPayment.__table__),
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
        assert self._engine is not None
        tc, tp = SdcCharge.__table__, SdcPayment.__table__
        ids_param = bindparam("bk_ids", type_=ARRAY(BigInteger))
        async with autocommit_conn(self._engine) as conn:
            chain_rows = (
                await conn.execute(_stay_chain_stmt(), {"region_codes": list(region_codes)})
            ).all()
            if not chain_rows:
                return []
            bk_ids = [int(r[0]) for r in chain_rows]
            ch_map: dict[int, list[SdcCharge]] = {}
            ch_res = await conn.execute(
                select(tc).where(tc.c.booking_id == ids_param.any_()).order_by(tc.c.charge_id),
                {"bk_ids": bk_ids},
            )
            for ch in load_sdc_rows(ch_res, SdcCharge):
                ch_map.setdefault(ch.booking_id, []).append(ch)
            pm_map: dict[int, list[SdcPayment]] = {}
            pm_res = await conn.execute(
                select(tp).where(tp.c.booking_id == ids_param.any_()).order_by(tp.c.payment_id),
                {"bk_ids": bk_ids},
            )
            for pm in load_sdc_rows(pm_res, SdcPayment):
                pm_map.setdefault(pm.booking_id, []).append(pm)
        out: list[_StayNode] = []
        for r in chain_rows:
            bid = int(r[0])
            rg = SdcRegion(
                region_id=int(r[14]),
                code=str(r[16]),
                name=str(r[17]),
            )
            dm = _DormNode(
                dormitory_id=int(r[11]),
                region_id=int(r[14]),
                name=str(r[15]),
                region=rg,
            )
            rm = _RoomNode(
                room_id=int(r[9]),
                dormitory_id=int(r[11]),
                number=str(r[12]),
                floor=int(r[13]),
                dormitory=dm,
            )
            asn = _AssignNode(
                room_assignment_id=int(r[8]),
                booking_id=bid,
                room_id=int(r[9]),
                assigned_label=str(r[10]),
                room=rm,
            )
            out.append(
                _StayNode(
                    booking_id=bid,
                    guest_id=int(r[1]),
                    reference_code=str(r[2]),
                    status_id=int(r[3]),
                    nights=int(r[4]),
                    guest=SdcGuest(
                        guest_id=int(r[1]),
                        first_name=str(r[5]),
                        last_name=str(r[6]),
                        loyalty_tier_id=int(r[7]),
                    ),
                    room_assignment=asn,
                    charges=ch_map.get(bid, []),
                    payments=pm_map.get(bid, []),
                )
            )
        return out

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        assert self._engine is not None
        tg = SdcGuest.__table__
        async with autocommit_conn(self._engine) as conn:
            rows = (
                await conn.scalars(select(tg.c.guest_id).order_by(tg.c.guest_id).limit(limit))
            ).all()
        return [int(gid) for gid in rows]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        assert self._engine is not None
        tg = SdcGuest.__table__
        out: list[str] = []
        async with autocommit_conn(self._engine) as conn:
            for gid in ids:
                g = load_sdc_one(
                    await conn.execute(select(tg).where(tg.c.guest_id == gid)), SdcGuest
                )
                out.append(f"{g.first_name} {g.last_name}")
        return out
