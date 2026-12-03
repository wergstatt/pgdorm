"""Workload 11 (8-table Dormitory Stay Graph) seeding and loader mixin for SQLDataclass."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, delete, insert, select
from sqldataclass import insert_many

from bench.adapters.sqldataclass_models import (
    SdDormitory,
    SdGuest,
    SdRegion,
    SdRoom,
    SdRoomAssignment,
    SdStayBooking,
    SdStayCharge,
    SdStayPayment,
)
from bench.stay_graph import BookingStatus, StayGraphDataset


@dataclass(frozen=True, kw_only=True, slots=True)
class _SdStayCard:
    reference_code: str
    guest: Any
    room_assignment: Any
    charges: list[Any]
    payments: list[Any]


class SdStayMixin:
    _engine: Engine | None

    async def clear_stay_graph(self) -> None:
        assert self._engine is not None
        with self._engine.begin() as conn:
            for tbl in (
                SdStayPayment.__table__,
                SdStayCharge.__table__,
                SdRoomAssignment.__table__,
                SdStayBooking.__table__,
                SdGuest.__table__,
                SdRoom.__table__,
                SdDormitory.__table__,
                SdRegion.__table__,
            ):
                conn.execute(delete(tbl))

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        assert self._engine is not None
        with self._engine.begin() as conn:
            reg_ids = list(
                conn.execute(
                    insert(SdRegion.__table__).returning(SdRegion.__table__.c.region_id),
                    [{"code": r.code, "name": r.name} for r in dataset.regions],
                ).scalars()
            )
            dorm_ids = list(
                conn.execute(
                    insert(SdDormitory.__table__).returning(SdDormitory.__table__.c.dormitory_id),
                    [
                        {"region_id": reg_ids[d.region_idx], "name": d.name}
                        for d in dataset.dormitories
                    ],
                ).scalars()
            )
            room_ids = list(
                conn.execute(
                    insert(SdRoom.__table__).returning(SdRoom.__table__.c.room_id),
                    [
                        {
                            "dormitory_id": dorm_ids[r.dormitory_idx],
                            "number": r.number,
                            "floor": r.floor,
                        }
                        for r in dataset.rooms
                    ],
                ).scalars()
            )
            guest_ids = list(
                conn.execute(
                    insert(SdGuest.__table__).returning(SdGuest.__table__.c.guest_id),
                    [
                        {
                            "first_name": g.first_name,
                            "last_name": g.last_name,
                            "loyalty_tier_id": g.loyalty_tier_id,
                        }
                        for g in dataset.guests
                    ],
                ).scalars()
            )
            bk_ids = list(
                conn.execute(
                    insert(SdStayBooking.__table__).returning(SdStayBooking.__table__.c.booking_id),
                    [
                        {
                            "guest_id": guest_ids[b.guest_idx],
                            "reference_code": b.reference_code,
                            "status_id": b.status_id,
                            "nights": b.nights,
                        }
                        for b in dataset.bookings
                    ],
                ).scalars()
            )
            insert_many(
                conn,
                SdRoomAssignment,
                [
                    {
                        "booking_id": bk_ids[a.booking_idx],
                        "room_id": room_ids[a.room_idx],
                        "assigned_label": a.assigned_label,
                    }
                    for a in dataset.assignments
                ],
            )
            insert_many(
                conn,
                SdStayCharge,
                [
                    {
                        "booking_id": bk_ids[c.booking_idx],
                        "description": c.description,
                        "amount": c.amount,
                    }
                    for c in dataset.charges
                ],
            )
            insert_many(
                conn,
                SdStayPayment,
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
        bk = SdStayBooking.__table__
        asn = SdRoomAssignment.__table__
        rm = SdRoom.__table__
        dm = SdDormitory.__table__
        rg = SdRegion.__table__
        subq = (
            select(bk.c.booking_id)
            .join(asn, asn.c.booking_id == bk.c.booking_id)
            .join(rm, asn.c.room_id == rm.c.room_id)
            .join(dm, rm.c.dormitory_id == dm.c.dormitory_id)
            .join(rg, dm.c.region_id == rg.c.region_id)
            .where(
                bk.c.status_id == int(BookingStatus.CONFIRMED),
                rg.c.code.in_(region_codes),
            )
        )
        with self._engine.connect() as conn:
            bookings = SdStayBooking.load_all(
                conn,
                where=bk.c.booking_id.in_(subq),
                order_by=bk.c.booking_id,
            )
            asns = SdRoomAssignment.load_all(
                conn,
                where=asn.c.booking_id.in_(subq),
                order_by=asn.c.booking_id,
            )
        asn_by_bk = {a.booking_id: a for a in asns}
        return [
            _SdStayCard(
                reference_code=b.reference_code,
                guest=b.guest,
                room_assignment=asn_by_bk[b.booking_id],
                charges=b.charges,
                payments=b.payments,
            )
            for b in bookings
        ]

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        assert self._engine is not None
        tbl = SdGuest.__table__
        stmt = select(tbl.c.guest_id).order_by(tbl.c.guest_id).limit(limit)
        with self._engine.connect() as conn:
            return [int(r[0]) for r in conn.execute(stmt).all()]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        assert self._engine is not None
        tbl = SdGuest.__table__
        out: list[str] = []
        with self._engine.connect() as conn:
            for gid in ids:
                rows = SdGuest.load_all(conn, where=tbl.c.guest_id == gid)
                out.append(f"{rows[0].first_name} {rows[0].last_name}")
        return out

    async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
        assert self._engine is not None
        tbl = SdGuest.__table__
        out: list[str] = []
        with self._engine.connect() as conn:
            for _layer in range(3):
                for gid in ids:
                    rows = SdGuest.load_all(conn, where=tbl.c.guest_id == gid)
                    out.append(f"{rows[0].first_name} {rows[0].last_name}")
        return out
